# Error Playbooks

Read only the section for the exception code at hand. A playbook gives a starting hypothesis and the evidence that confirms or kills it. **When the evidence points elsewhere, the evidence wins.** Field notes are anonymized patterns from real incidents.

Your own org's notes go in `<data folder>/playbook-notes.md` (see SKILL.md Step 8), not here: this file is replaced when the skill updates.

Run every query in this file with `--target-org <alias>`: the same org as the Step 3 evidence. The `sf` default org is often a sandbox.

**Flow / DML codes:** [UNABLE_TO_LOCK_ROW](#unable_to_lock_row) · [INACTIVE_OWNER_OR_USER](#inactive_owner_or_user) · [FIELD_CUSTOM_VALIDATION_EXCEPTION](#field_custom_validation_exception) · [FIELD_INTEGRITY_EXCEPTION](#field_integrity_exception) · [REQUIRED_FIELD_MISSING](#required_field_missing) · [INVALID_CROSS_REFERENCE_KEY / ENTITY_IS_DELETED](#invalid_cross_reference_key--entity_is_deleted) · [INSUFFICIENT_ACCESS_* / INVALID_FIELD_FOR_INSERT_UPDATE](#insufficient_access_--invalid_field_for_insert_update) · [DUPLICATE_VALUE / DUPLICATES_DETECTED](#duplicate_value--duplicates_detected) · [ENTITY_IS_LOCKED](#entity_is_locked) · [CANNOT_INSERT_UPDATE_ACTIVATE_ENTITY](#cannot_insert_update_activate_entity) · [MIXED_DML_OPERATION](#mixed_dml_operation) · [STRING_TOO_LONG / NUMBER_OUTSIDE_VALID_RANGE](#string_too_long--number_outside_valid_range) · [FLOW_NULL_REFERENCE](#flow_null_reference) · [LIMIT_*](#limit_) · [Masked errors](#masked-errors-lead-conversion-and-friends) · [UNCLASSIFIED / FLOW_UNHANDLED_FAULT](#unclassified--flow_unhandled_fault)

**Apex:** [System.NullPointerException](#systemnullpointerexception) · [System.QueryException](#systemqueryexception) · [System.DmlException](#systemdmlexception) · [System.LimitException](#systemlimitexception) · [System.CalloutException](#systemcalloutexception) · [Managed-package wrappers](#managed-package-wrappers)

---

## UNABLE_TO_LOCK_ROW
**Meaning:** A transaction waited about 10 seconds for a row lock that another transaction held, then gave up. The Id in the message is the **locked** row. It is often a parent (Campaign, Account), not the record being written.

**Evidence:**
- Find the locked record's object from its key prefix (`701` Campaign, `001` Account, `006` Opportunity). `records_named_in_error` does this.
- Count its children. More than 10,000 is data skew, and lock contention is expected under concurrency.
- Find concurrent writers: `activity_in_window.*.max_same_second` ≥ 2, and an integration login (`logins.apps`) just before the error.
- Look for roll-up side effects on the parent. A CampaignMember insert updates Campaign counts. A Contact insert touches its Account. Roll-up summary fields lock the master.

**Usual fixes (ranked):**
1. Add a fault connector on the DML element, so a lock failure doesn't roll back the user's save.
2. Move the DML to a **Run Asynchronously** path. The entry condition must use the `Is Changed` operator, not an `ISCHANGED()` formula, or the async path can't be activated.
   **Avoid** calling 1 + 2 a lock fix. They protect the user's save only. Each record still gets its own async transaction, and those still compete for the parent. Contention comes from the **insert rate**, not only the child count. To stop the lock, batch the DML (a scheduled path), or add a repair sweep for the failures.
3. Reduce the skew, for example by rotating catch-all parents yearly or spreading defaults across several parents. This needs business sign-off.
4. Ask the integration owner to lower parallelism or batch size. This is an integration point: name it, don't design it.

**Field notes:**
- A data-enrichment tool exported Contacts in parallel (several per second). An after-save flow inserted a CampaignMember into a catch-all Campaign with tens of thousands of members, with no fault path. Every lock failure lost the Contact. `FlowInterview` showed 2 weeks of failures. A mailbox search showed months: the first error came within hours of a new flow version going live.
- The same flow after the "fault path + async" fix: no more lost Contacts. But a sizeable share of async inserts still failed in bursts, on a campaign of only a few dozen members. Insert rate, not size.
- A recurring-series Event edit, written by calendar sync, contended on an after-save self-update of every occurrence. The fix was the same as FIELD_INTEGRITY_EXCEPTION below: move the update to before-save.

---

## INACTIVE_OWNER_OR_USER
**Meaning:** The DML assigns or keeps an inactive user in a user lookup (OwnerId or a custom user lookup).

**Evidence:** Find which field holds the inactive user, on the record and on the parents the flow copies from (for example an Account-level "account owner for X" lookup).

**Usual fixes:** (1) Repair the stale data: find every record that still points at the deactivated user. (2) Guard the flow: check `<lookup>.IsActive = true` before assigning, with a fallback owner. Code alone doesn't stop recurrence while the stale data remains. Do both. (3) Add "reassign lookups" to the user-deactivation checklist.

---

## FIELD_CUSTOM_VALIDATION_EXCEPTION
**Meaning:** A validation rule blocked the DML. The message is the rule's error text.

**Evidence:**
- Read `validation_rules` in the evidence first: the script matches the message and returns the rule and its formula. Only if it is empty, search by hand: `sf data query --target-org <alias> --use-tooling-api --query "SELECT Id, ValidationName, EntityDefinition.QualifiedApiName, Active, ErrorMessage FROM ValidationRule"` (inactive rules too: the rule may have been switched off since). Then read the formula: `SELECT Metadata FROM ValidationRule WHERE Id = '<id>'` (Tooling, one row at a time).
- Note **which object** the rule is on. A flow on Opportunity that updates the Account fails on an **Account** rule, and the user's Opportunity save rolls back.
- Check whether the rule keys on `$User`, `$Profile` or `$Permission`. Flows run as the triggering user, including integration users.
- Check the record the flow wrote: which field values made the formula true?

**Usual fixes:** Fix the flow's input so it passes (set the missing field, or skip the update when the parent isn't ready); add a fault path so the user's save survives; or, if the rule shouldn't apply to automation, add a bypass: `ISCHANGED` scoping, or a custom permission assigned to the integration user (`$Permission` is evaluated for the **running user**, so a flow can't hold its own bypass). A validation rule that blocks an integration user's change can also block your own flows inside that integration's transaction.

---

## FIELD_INTEGRITY_EXCEPTION
**Meaning:** The platform rejected a value or a state as inconsistent. Examples: a recurring-event date outside its series, a polymorphic lookup of the wrong type, a dependent picklist value, a state code that doesn't belong to the country. The failing DML may not have set the bad value at all. A **second update** of a record (an after-save flow updating `$Record`) re-runs the platform check against a state that another part of the same save left in flux.

**Evidence:**
- Read the message closely. It names the rule.
- `flow.self_update_no_fault` / `self_update_hint`: does the failing element update the triggering record after save?
- Events: `event_series`. Many inserts and deletes of one recurring subject within minutes means a series edit or split.
- Events: find the **entry channel** before you name an actor. Check `logins.apps` and the login types. No browser login that day means a sync wrote it (calendar sync such as Einstein Activity Capture runs as the user).
- Check whether the flow's update touches the field the rule names. If it doesn't, the cause is the second DML, not the values.

**Usual fixes (ranked):**
1. **Remove the second DML.** Move same-record field stamps into a **before-save** flow (an Assignment to `$Record`). Nothing re-runs the platform check, and it is faster.
2. **Fault path** on the update element as a stopgap. The save survives, but the stamp is lost for the failed records.
3. Apply the same change to every flow in `same_weakness_flows` with a self-update on the same object.

**Avoid:** guards that skip a record state, such as "skip recurrence exceptions". They don't reliably stop the error, because the failing state is transient. They also silently drop the stamp on a large share of records. In one org, most new Events were recurring.

**Field notes:**
- An Opportunity close ran an after-save flow that updated contact-role Contacts. One Contact had a state value that its country didn't recognize, and the close rolled back twice. Address fields aren't history-tracked, so the bad value could only be inferred.
- Calendar sync wrote a recurring-series edit as the user. The first RCA blamed the user's "retries". `LoginHistory` showed no browser login all week, so the retries were the sync engine.

---

## REQUIRED_FIELD_MISSING
**Meaning:** The DML omitted a field that is required at the field level or by the platform.
**Evidence:** The message names the field. Check whether the source variable was null, for example because a Get Records found nothing. Check whether the field was made required recently: Setup Audit Trail (`SELECT Action, Display, CreatedDate, CreatedBy.Name FROM SetupAuditTrail ORDER BY CreatedDate DESC`).
**Usual fixes:** A null-check decision before the DML, or a default value.

---

## INVALID_CROSS_REFERENCE_KEY / ENTITY_IS_DELETED
**Meaning:** A lookup points at an Id that doesn't exist, was deleted, is the wrong type, or that the running user can't see. Or the record itself was deleted mid-transaction. **"…cannot be blank"** (for example "Assigned To ID: owner cannot be blank") means the value was **null**: see [FLOW_NULL_REFERENCE](#flow_null_reference) for where nulls come from.
**Evidence:** Query the Id with `--all-rows`. Check for merges (`MasterRecordId`) and deletions near the error time. Check hard-coded Ids in the flow (an Id copied from a sandbox doesn't exist in production).
**Usual fixes:** Re-fetch the record before the DML, and guard against deleted or merged records. Replace hard-coded Ids with a lookup by name or by custom metadata. Repair stale lookups in the data.

---

## INSUFFICIENT_ACCESS_* / INVALID_FIELD_FOR_INSERT_UPDATE
**Meaning:** The running user lacks object, field or record access, or the field isn't writeable (formula, system, or locked after insert).
**Evidence:** Check whether the flow runs in user or system context (`flow.run_in_mode`). Then:
- **INSUFFICIENT_ACCESS_ON_CROSS_REFERENCE_ENTITY**, the most common one: the problem is usually the **referenced** record, not the running user. Typical case: the flow sets `OwnerId` to a user who can't read the object or the parent record, or links to a record the new owner can't see. Check the target user's access to the object and to the parent.
- Other codes, and a user's "Insufficient Privileges": read `user_access` in the evidence (object permissions by source, org-wide default, `UserRecordAccess` on the record). For a field, check `FieldPermissions`. `sf sobject describe` runs as **you**, not as them.
- Record access missing while object permissions are there: the cause is sharing (org-wide default, role hierarchy, sharing rules, teams), not permissions. Find who owns the record and how others normally get access.
**Usual fixes:** Grant the access through a permission set; or remove the write to a non-writeable field. Record-triggered flows already run in system context. For screen and autolaunched flows, "System Context Without Sharing" lets the running user reach every record: prefer "With Sharing", and get a security review first.

---

## DUPLICATE_VALUE / DUPLICATES_DETECTED
**Meaning:** One of three things:
- A unique field or external Id collides (DUPLICATE_VALUE).
- A duplicate rule blocks the save (DUPLICATES_DETECTED).
- **The bulk variant:** "Maximum number of duplicate updates in one batch (12 allowed)". An after-save flow updates the **same parent** once per child in one bulk save, and the batched DML holds the same Id more than 12 times. Example: a recurring Event series inserts N occurrences, and each one updates its Account.

**Evidence:** The message names the variant and often the parent Id. For the bulk variant: how many children did the same transaction write (`activity_in_window.created.max_same_second`, or `event_series`)? Do they share one parent?

**Usual fixes:**
- Unique or duplicate-rule variants: Get Records first and update instead of creating (an upsert pattern), or set the duplicate rule to allow plus alert.
- Bulk variant: (1) a fault path now; (2) write the parent once per batch, for example only when the child's date is later than the parent's current value; (3) if the parent value can be derived (the latest child date), consider a roll-up or a report instead of a stored copy.

**Field note:** a recurring-series insert failed on several users' saves over about two weeks, and nobody got an email: the flow's last modifier had left the company (see `flow.error_email_recipient`).

---

## ENTITY_IS_LOCKED
**Meaning:** The record is locked by an approval process. Only users with Modify All on the object (admins), and the approver if the process allows it, can edit it.
**Evidence:** `SELECT Id, Status FROM ProcessInstance WHERE TargetObjectId = '<id>' ORDER BY CreatedDate DESC`. Check whether the flow runs in user context.
**Usual fixes:** Skip locked records in the entry condition, or run the update after approval completes. Unlocking from Apex (`Approval.unlock`) needs "Enable record locking and unlocking in Apex" in Process Automation Settings, and it bypasses the approval control: treat it as a governance decision, not a quick fix.

---

## CANNOT_INSERT_UPDATE_ACTIVATE_ENTITY
*(Also `CANNOT_EXECUTE_FLOW_TRIGGER`, which wraps a record-triggered flow's error in API and UI responses. The parser reports the inner code and keeps the outer one as `wrapper_code`.)*

**Meaning:** A wrapper. A trigger, flow or process on **another** record in the same transaction failed. The text after the code names the real failure (`<TriggerName>: execution of AfterUpdate caused by: ...`, or another flow's error).
**Evidence:** Read the inner message and treat it as the real error: find its playbook. The object it names is where the fix goes.
**Usual fixes:** Fix the inner automation. Add a fault path on the outer element so one failing automation doesn't roll back the other's save.

---

## MIXED_DML_OPERATION
**Meaning:** Setup objects (User, PermissionSetAssignment, Group, GroupMember) and non-setup objects were changed in one transaction.
**Usual fixes:** Move the setup-object DML to an asynchronous path, or to a `@future` / queueable invocable action.

---

## STRING_TOO_LONG / NUMBER_OUTSIDE_VALID_RANGE
**Meaning:** A value doesn't fit the field's length or precision.
**Usual fixes:** Truncate with `LEFT()` in a formula resource before the assignment, or widen the field. Check what else reads the field before widening it.

---

## FLOW_NULL_REFERENCE
*(The parser emits this for "The flow failed to access the value for …".)*
**Meaning:** A merge field went through an empty lookup, or used the result of a Get Records that found nothing.

**Most null bugs don't raise this error.** In record-triggered flows, `$Record.Account.Owner.Email` with no Account, and a field of a Get Records that found nothing, quietly resolve to **null**. The failure shows up later, at the DML that uses the null value, under another code: `INVALID_CROSS_REFERENCE_KEY` ("owner cannot be blank"), `REQUIRED_FIELD_MISSING`, or a validation rule. So for those codes, ask: where did the empty value come from?

**Evidence:** Read the failing element's field assignments in the active version, and trace each value back to its source (`$Record` path or Get Records). Check which link was empty on the trigger record (for example `AccountId` is null). Count the records in the last 90 days with that link empty: that is how often it will happen again.
**Usual fixes:** A decision guard (`<Get Records result> Is Null = false`, or `$Record.AccountId Is Null = false`) before the element, with a defined fallback (a default owner, or skip); or a null-safe formula resource (`IF(ISBLANK($Record.AccountId), <fallback>, $Record.Account.OwnerId)`).

**Field note (demo org):** a Case flow did Get Records on `$Record.AccountId`, then created a Task with `OwnerId = {!Get_Account.OwnerId}`. A Case without an Account made the Get Records return nothing and the OwnerId null. The error was `INVALID_CROSS_REFERENCE_KEY: Assigned To ID: owner cannot be blank`, and the user's new Case was lost.

---

## LIMIT_*
**Meaning:** A governor limit was hit (SOQL 100, DML 150, CPU 10 seconds, loop iterations), usually in a bulk save. Everything in the transaction shares the same limits: every flow and trigger on every object it touches.
**Evidence:** Check whether the error came from an integration, a Data Loader job, or a mass update (`logins`, `activity_in_window`). Look for Get Records or DML inside loops in **every** flow on the object (`other_active_flows_on_object`), not only the named one.
**Usual fixes:** Move queries and DML out of loops (collect, then one DML); tighten entry conditions; move heavy work to async or scheduled paths.

---

## Masked errors (lead conversion and friends)
**Meaning:** The surface error names one thing, but another automation in the same transaction failed. Example: "invalid Contact record type" on lead conversion was really a Contact assignment flow failing on a blank Account lookup.
**Technique:** Reproduce in anonymous Apex inside a `Savepoint` / `Database.rollback` against the same record, and catch the full exception. **Suggest this for a sandbox only** (refresh one if needed). Even a rolled-back run can send emails, make callouts, and publish platform events marked "publish immediately". This is the one place where this skill suggests running code, and the user runs it, not the skill.

---

## UNCLASSIFIED / FLOW_UNHANDLED_FAULT
Read the raw text. Find the last element that ran and the "Error Occurred" text. Read the active flow version's metadata for that element. If the message is generic ("An unhandled fault has occurred in this flow"), check the other automation on the object for the real failure, and treat it as a possible masked error. For screen flows, the running user saw the fault screen: ask what they did.

---

## System.NullPointerException
**Meaning:** Code dereferenced a null: a field on a null SObject (`c.Account.Name` with no Account, or a relationship not queried), a map `get()` that found nothing, or an unset variable.
**Evidence:** `apex[].code_excerpt` shows the failing line (marked `>`). Name the exact expression that was null and why (relationship not in the SOQL, record without a parent, empty map key). In every trigger context, relationship fields in `Trigger.new` (`Contact.Account.Name`) are null: only the lookup Id is set.
**Usual fixes:** Query the parent by Id instead of reading the relationship; null-check before the dereference; handle the "no parent" case explicitly. Add a test with a record that has no parent.

## System.QueryException
**Meaning:** Usually "List has no rows for assignment to SObject" (a single-record `SELECT` found nothing), or a non-selective query on a large object in a trigger.
**Usual fixes:** Query into a list and check `isEmpty()`; make the filter selective (indexed fields).

## System.DmlException
**Meaning:** A DML statement failed. The status code inside the message (`dml_status_code` in the parsed JSON, for example FIELD_CUSTOM_VALIDATION_EXCEPTION) is the real error: use that code's playbook.
**Usual fixes:** As for the inner code. Use `Database.insert(records, false)` and handle each `SaveResult` where partial success is acceptable.

## System.LimitException
**Meaning:** A governor limit, which can't be caught. See [LIMIT_*](#limit_). In a trigger, check whether the trigger is bulk-safe (SOQL/DML in a loop) and whether a recursion guard is missing.

## System.CalloutException
**Meaning:** An HTTP callout failed or timed out, or a callout came after uncommitted DML ("You have uncommitted work pending").
**Usual fixes:** Move the callout to a queueable or `@future(callout=true)`; add retries with backoff; check the named credential and the remote endpoint's status.

## Managed-package wrappers
**Meaning:** An error raised inside a managed package (`<ns>.<Trigger>: execution of AfterUpdate`) where the package's DML hit **your** rule or automation. The code body is hidden (`apex[].note`).
**Evidence:** Find which object the package wrote and look for your validation rules or flows on **that** object.
**Field note:** a quote-sync package pushed a Quote date to its Opportunity, and an Opportunity validation rule rejected it. The user saw a Quote save error, with no email and no `FlowInterview` row. Comparing the database values with the user's screenshot proved the rollback.
