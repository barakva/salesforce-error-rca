---
name: sf-error-rca
description: "Root-cause analysis for Salesforce runtime errors from pasted text: a Flow error email ('An Error Occurred with Your ... Flow'), an Apex exception email, the 'We can't save this record because the ... process failed' message a user sees, a fault-path alert, or a user's own description of an error they got. Runs read-only sf CLI queries to prove what happened (was the save lost? who or what was writing? which flow version?) and writes an RCA with an evidence chain and a ranked fix. Keeps a known-error registry so repeats are recognized and fixes verified. Use it whenever someone pastes such an error or a record-save exception code (UNABLE_TO_LOCK_ROW, FIELD_CUSTOM_VALIDATION_EXCEPTION, INACTIVE_OWNER_OR_USER, System.NullPointerException...) or asks why a flow or trigger failed, or whether the fix for a known error worked, even without saying RCA. Not for deployment, SOQL syntax, CLI or login errors. Never changes the org."
---

# Salesforce Error → Root Cause → Suggested Fix

The goal is one trustworthy RCA per distinct error: a proven root cause and a ranked fix that an admin who never saw the error can act on.

**Read-only, always.** This skill runs SELECT queries through the `sf` CLI. It never runs DML, deploys, activates flows, or executes Apex. Its only writes are local files in the data folder (reports, registry, run log). If a fix needs a new component, say so and let the user design it. Don't build it here. The reason: an RCA runs against production data, and a diagnostic tool that can change production is a liability.

## Setup (first run in a session)

- `S=<this skill's directory>/scripts`. Run the scripts with `python3` (3.9+, standard library only; on Windows it may be `python` or `py`).
- `<tmp>` below is a temporary folder outside any repo (for example `$TMPDIR` or your session's scratch folder). The pasted text and the JSON files name records and users.
- `sf --version` must work, and the org must be logged in (`sf org list`). If `sf` is missing or the org isn't logged in, give the user the command (install from developer.salesforce.com/tools/salesforcecli, then `sf org login web --alias <alias>`). Don't run the login yourself: it opens a browser. Meanwhile you may parse the error and give the playbook's hypothesis, labelled **unproven**. Write no registry row for an unproven run.
- **Pick the org.** Use the alias the user names. If they name none and the paste has an org Id (`org_id` after Step 1), find the alias whose org Id starts with it in `sf org list --json`. Otherwise ask. Don't fall back silently to the `sf` default org: it is often a sandbox. The evidence script compares the org Id in the pasted text with the target org and stops on a mismatch. Evidence from the wrong org is silently wrong: every record would look "rolled back".
- **Data folder:** `$SF_RCA_DATA`, or `./sf-error-rca-data` in the current directory (`python3 $S/registry.py where`). It holds `reports/`, `registry.md`, `rca-log.md` and `playbook-notes.md`. These files name records and users, so suggest adding the folder to `.gitignore` if it is inside a repo. The registry is keyed by signature, not by org: if the user works with several orgs (production and sandboxes), use one data folder per org (`SF_RCA_DATA=./sf-error-rca-data/<alias>`), or a sandbox failure will count as a production occurrence.

## Step 1: Parse

Save the pasted text, exactly as pasted, to a file in `<tmp>`, then:
```bash
python3 $S/parse_error_email.py <tmp>/error.txt > <tmp>/parsed.json
```
This gives the **signature** `<flow API name or Apex entry>|<element>|<EXCEPTION_CODE>`, plus the record, user, org and time fields. Don't extract fields by eye: the parser handles HTML, bulk emails and odd quotes.

- One email can report **several failed interviews** (a bulk save). `interview_count` and `trigger_record_ids` cover all of them, and each one may be a lost save. Count failed interviews, not emails.
- Several messages pasted together are grouped by signature and org. `other_signatures` lists the rest. Handle each group separately (`--signature "<sig>"`, plus `--org-id <id>` when `mixed_orgs_note` says the paste spans orgs: each org needs its own evidence run against its own alias).
- `kind`:
  - `flow` and `apex`: full emails. Everything needed is there. An Apex email with `wrapped_flow_label` means the Apex DML fired that flow and the **flow** failed (`dml_status_code` is the flow's error, `dml_wrapper_code` the wrapper): investigate the flow too (`collect_evidence.py --flow-api …`, or ask for its error email).
  - `apex` with `source_channel: "ui"`: the trigger error as the user saw it on screen. No user, org or time: ask, and pass them in Step 3.
  - `ui_message`: no record, user or time. The evidence script infers them from `FlowInterview`. Ask the user which record and when, if they know. A screen flow's "An unhandled fault has occurred in this flow" is also a `ui_message`, with no flow label (`FLOW_UNHANDLED_FAULT`): handle it like a user report (below).
  - `user_report`: a user's own description. See "A user's report" below before Step 2.
  - `fault_alert`: the flow's own fault path caught the error. The record **saved**, and only the failing element's work is missing.
- A screenshot: type the visible text into the file and parse it anyway.
- `user_note`: what the user wrote around a pasted message ("Dana says she got this when closing the deal"). Use it as context.

### A user's report

When a user tells you what happened in their own words ("I tried to close this deal and got an error"), the paste parses as `user_report`, with the record Id or Lightning URL, the quoted message (`error_message`, `message_candidates`) and `access_issue` when the words say they lack access. The signature is a placeholder (`?|?|USER_REPORTED`) until Step 3 finds the failure.

1. **Get four facts** before Step 3. Ask only for the ones missing (`user_report_todo` in the evidence lists them):
   - **who**: the user's Id, username or full name (`--user`). A name that fits several users is not guessed: `user_lookup` lists the candidates, and nothing is searched until you pass the right one
   - **which record**: its URL or Id (`--record-id`), if the paste has none
   - **roughly when**: convert it to UTC (`--time-utc`). "About an hour ago" is fine: the search window is ±60 minutes (`--report-window-min`). An access complaint needs no time
   - **the exact message**, or a screenshot typed out. A user's paraphrase matches less reliably.
2. **Run Step 3** with those flags. With who and when, the script searches that user's `FlowInterview` errors in the window, resolves each one to its flow, and returns `user_failures`. Each failure has `match` (message, code, object: true, false, or null when unknown). It picks one (`picked`, with `pick_basis`) only when the user is known and:
   - exactly one failure matches the reported message or code, and none contradicts it, or
   - for a screen flow's fault screen, exactly one screen-flow failure is in the window, or
   - exactly one failure is in the window, and nothing in the report contradicts it.

   Then the flow, element, code, message and exact failure time come from that failure (the user's words stay in `user_text`), and the rest of the evidence runs as for an error email. Use `resolved_signature` for the registry. Say in the report that the failure was **found by user and time, not by record** (`caveat`): `FlowInterview` does not store the record Id. A `pick_caveat` means the flow runs on another object than the user's record: the user's save started automation that failed there.
3. **None picked**: `note` says why. Several failures: show the user the candidates (time, flow, message) and ask which one they saw, then re-run with a narrower time. One failure that doesn't match: ask for the exact message. Without `--user`, a fitting failure is only a `candidate` (it may be another user's). `truncated`: narrow `--report-window-min`.
4. **No failure found**: the cause is not a flow, or not in that window. In order:
   - `validation_rules` matched the user's words: a validation rule. `same_object_as_record: true` means the user's own edit hit it directly, with no flow involved. `false` means automation (a flow or Apex) wrote that other record, and its `FlowInterview` row may be purged or the writer may be Apex: check `apex_triggers` and the flows on the user's object.
   - The user saw an Apex trigger error: ask for the exact on-screen text, and parse that (`apex`, `source_channel: "ui"`).
   - `access_issue` is true: read `user_access` (object permissions by profile and permission set, org-wide default, and the user's access to the record), then the INSUFFICIENT_ACCESS playbook.
   - Otherwise: the time is off, or the failure is older than about 2 weeks. Ask again.
5. **Registry**: never record the placeholder `?|?|<CODE>`, because it would lump unrelated errors into one row (`registry.py upsert` refuses it). Use `resolved_signature`, or for a cause without a flow or Apex entry:
   - a validation rule on a direct edit: `VR:<Object>.<RuleName>|-|FIELD_CUSTOM_VALIDATION_EXCEPTION`
   - an access problem: `ACCESS:<Object>|-|INSUFFICIENT_ACCESS`

   If the cause stays unknown, write the run log only.

## Step 2: Is this a known error?

```bash
python3 $S/registry.py lookup "<signature>"
```
| Registry | What to do |
|---|---|
| not found | Full RCA. For a `ui_message`, `fault_alert` or `user_report`, the parsed signature may miss: use `registry` and `already_counted` from the Step 3 evidence, which looks up the `resolved_signature` again. |
| **Open** | Run Step 3 anyway (it's cheap) and read `already_counted`. **true**: the failures are already recorded. Write no report. Tell the user, and link the earlier report. Mention only genuinely new facts. **false**: check that the new failures fit the registered root cause (same users or integration, same parent record). If they fit, write a short "New occurrences" report (see the template). If they don't fit, do a full RCA and say what differs. |
| **Fixed** / **Verified** | The error came back after a fix: a **Regression**. Do the full RCA and name the earlier report and fix in the first line. |
| **Regression** | Full RCA. Focus on why the previous fix didn't hold. |

## Step 3: Collect the standard evidence (one call)

```bash
python3 $S/collect_evidence.py <tmp>/parsed.json --target-org <alias> > <tmp>/evidence.json
```
Add what the paste lacks and the user knows: `--time-utc <ISO>` (Apex emails carry no time: ask when the email arrived), `--record-id <Id>` and `--object <Object>` (a UI message names no record), `--user <Id, username or full name>`. Without a time, the login, activity and history checks are skipped (`time_anchor_todo`).

It runs about 20 read-only queries in parallel (a few seconds) and returns:

| Key | What it tells you |
|---|---|
| `org`, `org_check` | Which org was queried, and whether it matches the pasted org Id. Exit code 3 = mismatch: get the right alias, don't override blindly. |
| `save_mode`, `trigger_record.verdict` | `save_mode` says how the record was being saved: `create`, `update`, `saved` (a handled fault) or `unknown` (scheduled, platform event, or unreadable). Only for `create` does a missing record read **"never committed: transaction rolled back"**: the user's new record was lost, the key impact fact. Otherwise a missing record reads "missing: …" with the possible causes: not a rollback. |
| `trigger_record.edit_verdict`, `trigger_record_history` | For an existing record: did the edit that fired the flow save, or did a retry save later? Read `edit_verdict_caveat` when present: on an async or scheduled path the save had already committed. Not given for a `fault_alert` (the record saved). |
| `other_interview_records` | The same check for the other interviews in a bulk email (`exists` / `deleted` / `rolled_back` for a create, `missing` otherwise), with `edit_verdicts` per record for an update. |
| `running_user`, `time_anchor_utc`, `time_anchor_source` | Who ran it, and when, in UTC. The source sets how precise the verdicts can be: the interview's own `FlowInterview` row is exact; an email's received time only bounds the failure from above. |
| `user_failures`, `user_report_todo`, `user_lookup` | For a user's report: the flow errors in the window around `--time-utc` (by that user when known), each with flow, element, code, message, times and `match`, plus `picked` and `pick_basis` when one fits. `user_report_todo` names the facts still missing. `user_lookup` appears when `--user` matched no user, or several. |
| `user_access` | For an access complaint: object permissions with the profile or permission set that grants each one (or a note that the object has no per-object permissions, like Task), the org-wide default (and the external one for portal users), `UserRecordAccess` for the record, and `assignment_flags` (permission sets that need session activation, groups not yet recalculated). Field-level security is not included. |
| `resolved_element`, `element_note` | For a UI message or fault alert: the failing element, taken from `FlowInterview.CurrentElement` when it exists, else guessed from the metadata. Read the note when they disagree. |
| `logins` | An integration app, an API login, or no browser login near the error means bulk, parallel, or sync writes. The user named in the email may not have been at the keyboard. |
| `activity_in_window.*.max_same_second` | 2 or more means concurrent writes. |
| `flow` | Active version and since when, entry conditions, run mode, `newer_draft_exists` / `newer_draft`, `elements_without_fault_path`, `self_update_no_fault` + `self_update_hint`, and `error_email_recipient` (an inactive last modifier means the flow's errors email nobody). |
| `flow.failing_element` | The failing element, whether it has a fault connector, its target object, and its `definition`: filters and field assignments (`OwnerId = {!Get_Account.OwnerId}`), which show where a null or bad value came from. |
| `validation_rules` | For FIELD_CUSTOM_VALIDATION_EXCEPTION: the active rule(s) whose message matches, with the object and the formula. |
| `apex_triggers` | Active Apex triggers on the trigger object and on the object the failing element writes, with their events. |
| `version_note` | The error came from an older version than the active one. |
| `apex` | For Apex errors: each stack frame's class or trigger, last modified, and a `code_excerpt` with the failing line marked `>`. |
| `failure_history` | `FlowInterview` errors: same signature, other codes on the same element, by day, by user. A **lower bound**: one row per failed transaction, kept about 2 weeks (`truncated` when only the newest 2,000 were read). |
| `inferred_from_flowinterview` | For pastes without user or time: what was taken from `FlowInterview`. Confirm it is the same failure. |
| `since_last_failure` | Records created or modified on the object since the last failure, with the entry conditions **not** applied: an upper bound on runs of the failing path. 0 means quiet, not fixed. |
| `same_weakness_flows`, `twin_flows` | Other active after-save flows on the object with the same weakness (report the **high**-relevance ones as twins, the low ones only as general hardening), and same-named flows on other objects. |
| `other_active_flows_on_object` | Every active flow on the object, with trigger type and order: the other automation in the same transaction. |
| `records_named_in_error` | Ids in the message (often a **parent**: locked Campaign, duplicate Account), with child counts and a `data_skew` flag. |
| `event_series` | Event errors only: series inserts and deletes around the error. |
| `registry`, `already_counted`, `resolved_signature` | Known-error status. A UI message or fault alert gets a `resolved_signature` once the element is known: use it from here on. |
| `stale_note`, `long_range_history_note` | Say so when the error is old. History beyond about 2 weeks needs the user's mailbox. |
| `check_errors` | Every failed check is a gap. Close it by hand, or name it under "Open questions". Some need extra permissions (for example `LoginHistory` needs Manage Users). |

The verdicts assume a record-triggered flow. Read `flow.process_type`, `flow.trigger_type` and `flow.async_or_scheduled_paths`, and adjust:

| Flow type | What changes |
|---|---|
| Record-triggered, async or scheduled path | The path runs in its own later transaction. The triggering save had already committed: only the path's work is lost (`edit_verdict_caveat`). |
| Screen flow | No `$Record`, so `trigger_record` doesn't apply. Each screen commits the work before it, so only the work since the last screen is lost. The user saw the fault screen: ask what they entered. |
| Schedule-triggered | Runs as the Automated Process user, so `logins` and "who was at the keyboard" don't apply. Count how many records in the batch got the update and how many didn't. |
| Platform event-triggered | Runs as the Automated Process user (or the configured user). The publisher's save is not affected. The event's work is lost, with no automatic retry. |

## Step 4: Playbook and the checks a script can't do

Open `references/error-playbooks.md` and read **only** the section for this exception code. Also read `<data folder>/playbook-notes.md` if it exists: those are notes from earlier runs on this org. Run the extra queries the playbook lists that the evidence doesn't already answer. If the evidence points elsewhere, the evidence wins.

Then do three checks by hand:

1. **Read the failing element in the active version** when `flow.failing_element.definition` isn't enough (for example to trace a value through earlier elements): `sf data query --target-org <alias> --use-tooling-api --result-format json --query "SELECT Metadata FROM Flow WHERE Id = '<flow.active_version_id>'"`. Don't read a local repo copy: it may hold a newer draft, not what ran. For Apex, `apex[].code_excerpt` shows the line. Query the full `Body` if you need more.
2. **Long-range history, for a new RCA.** `FlowInterview` keeps about 2 weeks. Ask the user whether they have older error emails for this flow (a mailbox search on the flow label), and for the earliest one. Errors that start within hours or days of `flow.active_version_since` point at that version's change. If the user has no older emails, say that the history covers only about 2 weeks.
3. **Every writer of the field involved.** If the root cause depends on a value that automation sets (a default lookup, a status), find **all** the flows, triggers and integrations that write it, not only the one in the error. A fix that changes one writer leaves the others. If the user has a where-used tool (for example the [salesforce-ssot](https://github.com/barakva/salesforce-ssot) skill), use it. Otherwise, read the active flows on the object (`other_active_flows_on_object`) and search their metadata for the field.

Stop when the evidence explains **every** fact in the error. If one fact stays unexplained, say so. Don't paper over it.

## Step 5: Root cause

- **Bottom line**: 2–3 plain sentences. What happened, why, and what it cost: lost saves, wrong values, or noise only. A rolled-back record is a lost **attempt**. Before you call it lost data, check whether a retry saved (`trigger_record_history`, the user's later records, `event_series`). A record deleted later counts as deleted, not as rolled back.
- **Evidence chain**: numbered findings, each with the query or artifact that proves it.
- **Contributing conditions**: the set of conditions that must **all** be true for the error to occur. Removing any one prevents it, so this list is where the fix options come from.
- **Exposure**: turn the data conditions into one count query: how many records are set up to fail the same way next? For example, open Opportunities whose Account has a blank Industry, or Cases created without an Account in the last 30 days. This tells the user how urgent the fix is, and gives them the list for the "Now" repair.
- **Before you name a person** as the actor of a bulk write, prove they were at the keyboard (`logins`: any browser login that day?). Integrations and syncs (data enrichment, marketing automation, calendar sync) run as the human who connected them.

## Step 6: Suggested resolution

Rank the fixes:
1. **Now**: data repair or user action for the records already affected.
2. **Root fix**: the smallest declarative change that removes the cause: a fault path, an async path, an entry condition, a decision guard, or moving a stamp to before-save. Use Apex only when Flow can't do it.
3. **Structural**: what stops the whole class of error. Mark anything that adds a new component (field, flow, setting) as "new component: check for an existing one first".

For each fix, give what changes, why it works, the risk, and **every flow with the same weakness** that needs the same change.

- **Before you recommend a guard that skips records** (an entry condition or decision), count how many recent records it would skip, and say what they lose. A guard that silently drops automation on a large share of records is worse than the error.
- **When a fix adds a fault path that sends an alert**, recommend this format, because this skill parses it: subject `Flow error: <short name>`, then one line each `Flow: <flow label>`, `Flow API Name: <api name>`, `Element: <element api name>`, `<Object>: <record Id>` (the trigger record first), and `Error: {!$Flow.FaultMessage}`.
- If `flow.error_email_recipient.active` is false, add the routing fix: Setup → Process Automation Settings → send flow error emails to Apex Exception Email Recipients.
- Recommend Flow, never Workflow Rules or Process Builder (both past end of support since 31 December 2025).

## Step 7: Write the report

Write the report with `references/report-template.md`, to `<data folder>/reports/`.

**Dry run:** if the request says `--dry-run` (or "dry run"), write the report but skip Step 8: no registry row, no run log, no notes.

## Step 8: Learn (every run, except a dry run)

This is how the next run gets faster.

1. **Registry**: write or refresh the signature's row (use `resolved_signature` when there is one):
   ```bash
   python3 $S/registry.py upsert --signature "<sig>" --code <CODE> --source "<flow label or Apex entry>" \
     --seen-utc <first> --seen-utc <last> --add-occurrences <n new> \
     --root-cause "<one line>" --fix-class "<one line>" --link "<report path or ticket URL>" --status Open
   ```
   For a regression, use `--status Regression`. **No double counting:** `--add-occurrences` counts only failures **newer than** the row's `Last seen` (with about 60 s of tolerance). If none are newer, pass `--add-occurrences 0` and no `--seen-utc`. When the user says a fix was deployed, set `--status Fixed --fixed-on <date>`. A later run with 0 failures 14 or more days after that date, while the path still ran (`since_last_failure`), sets `--status Verified --verified-on <date>`.
2. **Run log**: one row per signature handled:
   ```bash
   python3 $S/registry.py log --signature "<sig>" --known yes|no --confidence high|medium|low \
     --decisive "<the evidence that proved it; times in UTC with Z>" --misled "<false leads, or empty>"
   ```
3. **Playbook notes**: if this run found a contributing condition, trap, or fix pattern that the playbook doesn't have, append a short, dated note to `<data folder>/playbook-notes.md` under a heading for the code. If the evidence showed a playbook fix was wrong, add an **Avoid:** note that says why. If a note is generic and holds no org data, suggest that the user contribute it upstream.
4. **Corrections**: if the user later says the RCA or the fix was wrong, add a log row with `--correction "<what was wrong → what was right>"`, and fix the registry row and the notes. Corrections are the highest-value learning signal.
5. **Self-review**: when `log` returns `self_review_due: true` (every 10 runs), read the run log and propose to the user: checks that were never decisive, checks done by hand again and again (candidates for the script), and recurring traps for the notes. Propose. Don't apply silently.

## Step 9: Reply

Reply with:
- the report path,
- the bottom line (3 lines at most),
- the top fix, and the open questions that need the user (for example "do you have older error emails?").

## Did the fix work?

When the user asks whether a fix worked (no new error pasted):
1. `python3 $S/registry.py list --status Fixed` and pick the row. Its signature gives the flow API name, the element and the code.
2. Run the evidence without a paste: `python3 $S/collect_evidence.py --target-org <alias> --flow-api <api> --element <element> --code <CODE>`.
3. Read `failure_history` (any failure after the row's `Fixed on` date?) and `since_last_failure` (did the path run at all since then?).
4. Update the row: no failure, 14 or more days since the fix, and the path ran → `--status Verified --verified-on <date>`. A failure after the fix → `--status Regression`, then do a full RCA. The path didn't run, or fewer than 14 days → leave it Fixed, and say why it isn't proven yet.

## Gotchas learned the hard way

- Errored interviews **stay** in `FlowInterview` (`InterviewStatus = 'Error'`) even when the save rolled back. But there is **one row per failed transaction, not per interview**: a bulk email with 2 interviews may leave 1 row. The rows hold no record Id, and `Error` can be selected but not filtered on.
- `FlowVersionView` has no `MasterLabel`. Use the Tooling objects `FlowDefinition` / `Flow`, or `FlowDefinitionView`.
- The record named in `UNABLE_TO_LOCK_ROW` or `DUPLICATE_VALUE` is usually a **parent** (Campaign, Account), not the record the flow tried to write. Never pass it to `--record-id`: it gives a false "rolled back" verdict.
- Flow error emails go to the flow's **last modifier** by default. A flow last saved by a departed admin fails silently. Check `FlowInterview`, not only the inbox.
- An existing record doesn't prove the triggering edit saved. For update-triggered flows, read `edit_verdict`.
- `sf sobject describe` and your own queries run as **you** (usually an admin), not as the user who hit the error. Check their permissions explicitly.
