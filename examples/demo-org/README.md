# sf-error-rca demo org

A small Salesforce DX project that plants three classic admin mistakes in an org,
so you can produce real errors and run `sf-error-rca` on them.

> **Warning:** use a Developer Edition org or a scratch org only. Never deploy this
> to production or to a shared sandbox. The components break saves on purpose.

## What it deploys

| Component | Type | The mistake |
|---|---|---|
| `Account.RCA_Demo_Customer_Needs_Industry` | Validation rule | Blocks an Account with Type = "Customer - Direct" and a blank Industry. |
| `RCA_Demo_Opp_Closed_Won_Update_Account` ("Opportunity \| Closed Won \| Update Account") | Record-triggered flow (after save, Opportunity update) | When StageName changes to Closed Won, it sets the parent Account Type to "Customer - Direct". It ignores the validation rule and has no fault path. |
| `RCA_Demo_Case_New_Notify_Account_Owner` ("Case \| New \| Notify Account Owner") | Record-triggered flow (after save, Case create) | Gets the Case's Account, then creates a Task owned by the Account owner. It does not check that the Get Records found an Account. |
| `RcaDemoContactTrigger` + `RcaDemoContactHandler` | Apex trigger + class | Before insert, it copies the Account name onto the Contact without a null check. |

All components are prefixed `RCA_Demo` / `RcaDemo`. No test class is included:
Developer Edition and scratch orgs do not need test coverage to deploy.

## Get an org

Sign up for a free Developer Edition at developer.salesforce.com/signup, then log in from this folder:

```bash
sf org login web --alias rca-demo
```

Or create a scratch org from a Dev Hub: `sf org create scratch --definition-file <your project-scratch-def.json> --alias rca-demo`.
Use `rca-demo` wherever the commands below say `<alias>`.

## Deploy

```bash
sf project deploy start --target-org <alias> --source-dir force-app
```

## Reproduce the errors

Always pass `--target-org <alias>`. The commands are bash and use `jq` to read record Ids from the CLI's JSON output (on Windows, use Git Bash or WSL).

### 1. Validation rule blocks the flow (FIELD_CUSTOM_VALIDATION_EXCEPTION)

```bash
ACC=$(sf data create record --target-org <alias> --sobject Account \
  --values "Name='RCA Demo - Northwind Traders' Type='Prospect'" --json | jq -r .result.id)
OPP=$(sf data create record --target-org <alias> --sobject Opportunity \
  --values "Name='RCA Demo - Northwind Renewal' AccountId='$ACC' StageName='Negotiation/Review' CloseDate=2026-12-31" \
  --json | jq -r .result.id)
sf data update record --target-org <alias> --sobject Opportunity --record-id $OPP \
  --values "StageName='Closed Won'"
```

Expected: the update fails and rolls back:
`We can't save this record because the “Opportunity | Closed Won | Update Account” process failed. ... FIELD_CUSTOM_VALIDATION_EXCEPTION: Industry is required for direct customers.. ...`

Bulk version (one email with two failed interviews):

```bash
echo "Id,StageName" > opps.csv
for n in 1 2; do
  A=$(sf data create record --target-org <alias> --sobject Account \
    --values "Name='RCA Demo - Bulk Account $n' Type='Prospect'" --json | jq -r .result.id)
  O=$(sf data create record --target-org <alias> --sobject Opportunity \
    --values "Name='RCA Demo - Bulk Deal $n' AccountId='$A' StageName='Negotiation/Review' CloseDate=2026-12-31" \
    --json | jq -r .result.id)
  echo "$O,Closed Won" >> opps.csv
done
sf data update bulk --target-org <alias> --sobject Opportunity --file opps.csv --wait 5
```

Both rows fail, and both Opportunities stay in Negotiation/Review.

### 2. Null result from Get Records (INVALID_CROSS_REFERENCE_KEY)

```bash
sf data create record --target-org <alias> --sobject Case \
  --values "Subject='RCA Demo - Printer offline' Origin='Web' Status='New'"
```

Expected: the insert fails and rolls back:
`... “Case | New | Notify Account Owner” process failed. ... INVALID_CROSS_REFERENCE_KEY: Assigned To ID: owner cannot be blank. ...`

### 3. Apex NullPointerException

```bash
sf data create record --target-org <alias> --sobject Contact \
  --values "FirstName='Dana' LastName='RCA Demo Rivera'"
```

Expected: the insert fails:

```
RcaDemoContactTrigger: execution of BeforeInsert

caused by: System.NullPointerException: Attempt to de-reference a null object

Class.RcaDemoContactHandler.stamp: line 7, column 1
Trigger.RcaDemoContactTrigger: line 2, column 1
```

### See what the platform logged

Failed flow interviews are saved as `FlowInterview` rows with status `Error`:

```bash
sf data query --target-org <alias> --query "SELECT Id, InterviewLabel, CurrentElement, InterviewStatus, Error, Guid, CreatedDate FROM FlowInterview WHERE InterviewStatus = 'Error' ORDER BY CreatedDate DESC LIMIT 10"
```

The Apex error does not create a `FlowInterview` row.

The org also emails each error to the last person who modified the flow or the Apex code.

## Run the skill

Paste the error email (or the CLI's error message) into Claude Code and ask:
*"Why did this fail? The org alias is `<alias>`."* If the email hasn't arrived, the samples in
`tests/fixtures/` have the same shape: they came from these components, with record Ids from the
maintainer's demo org, so the evidence checks only line up in that org.

## Uninstall

Salesforce does not delete an active flow, so deactivate the flows first.

1. Delete the demo records you created (Accounts, Opportunities, Cases named `RCA Demo - ...`).
2. Delete the failed flow interviews of the demo flows (Setup > Paused and Failed Flow Interviews),
   or by Id:

   ```bash
   sf data query --target-org <alias> --query "SELECT Id, InterviewLabel FROM FlowInterview WHERE InterviewStatus = 'Error'"
   sf data delete record --target-org <alias> --sobject FlowInterview --record-id <0Fo...>
   ```

3. Deactivate both flows:

   ```bash
   sf project deploy start --target-org <alias> --source-dir manifest/deactivate
   ```

4. Remove the components:

   ```bash
   sf project deploy start --target-org <alias> \
     --manifest manifest/package.xml \
     --post-destructive-changes manifest/destructiveChanges.xml
   ```

Add `--dry-run` to steps 3 and 4 to check them without changing anything.
While the flows are still active, the step 4 dry-run reports
`insufficient access rights on cross-reference id` for the two flows. That is expected.
If step 4 still fails for a flow after step 3, delete the flow in Setup > Flows.
