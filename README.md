# salesforce-error-rca

**From a pasted Salesforce error to a proven root cause.** An [Agent Skill](https://agentskills.io) for Claude Code.

A Flow error email says *which* element failed. It doesn't say whether the user's save was lost, what else was writing at that second, whether the flow version changed that morning, or which three other flows share the same weakness. Finding that out takes an admin an hour of SOQL. This skill does it in one read-only pass and writes up the result.

Paste any of these:

- a Flow error email: `An Error Occurred with Your "…" Flow` (bulk emails with several failed interviews included)
- an Apex exception email: `Apex script unhandled trigger exception by user/organization: …`
- the message a user screenshots: `We can't save this record because the "…" process failed …`
- a flow's own fault-path alert

…and ask *"why did this fail?"*

## What it does

1. **Parses** the text into a signature (`<flow>|<element>|<EXCEPTION_CODE>`), with the record, user, org and time.
2. **Checks the org** you name with about 20 read-only queries in parallel (a few seconds):
   - **Was the save lost?** A new record missing even with `ALL ROWS` means the transaction rolled back. For an edit, it compares `LastModifiedDate` and field history with the failure time.
   - **Who or what was writing?** Login apps (an integration, an API client, a calendar sync) and per-second write bursts.
   - **Which flow version?** When it went live, whether the failing element has a fault path, other elements without one, after-save self-updates, and abandoned drafts.
   - **How often?** `FlowInterview` error history by day and by user, and whether the path has run since the last failure (fixed or just quiet?).
   - **What else is exposed?** Other active flows on the object with the same weakness.
   - **Which rule or trigger?** The validation rule whose message matches, with its formula, and the active Apex triggers on the objects involved.
   - **Apex:** the code around the failing line, from the stack trace.
   - **Wrong-org guard:** it stops if the pasted org Id isn't the org you're querying.
3. **Applies a playbook** for the exception code (lock contention, validation rules, inactive owners, null references, duplicate updates, managed-package wrappers, and more).
4. **Writes an RCA** in markdown: bottom line, impact, evidence chain, contributing conditions, and a ranked fix (now / root fix / structural), with every other flow that needs the same change.
5. **Remembers.** A local known-error registry recognizes a repeat error instantly, avoids double counting, and tracks fixes from Open → Fixed → Verified or Regression.

It is **read-only**. It never runs DML, deploys, activates a flow or executes Apex. It suggests the fix and leaves the change to you.

## Example

*An illustrative exchange, based on the demo org's validation-rule error:*

> **You:** *(pastes a Flow error email)* why did this fail?
>
> **Claude:** Report: `sf-error-rca-data/reports/2026-12-03-rca-demo-opp-closed-won-update-account-update-account-to-customer-field-custom-v.md`
>
> **Bottom line:** When Pat set the Opportunity to Closed Won, the after-save flow tried to make its Account a customer. An Account validation rule requires an Industry, this Account has none, and the Update Records element has no fault path. So the whole save rolled back, and the Opportunity is still in Negotiation. 2 failures this week, both on Accounts without an Industry. 41 other open Opportunities sit on such Accounts.
>
> **Top fix:** Add a fault path to `Update_Account_to_Customer` now. Then add `Industry` to the update, or skip the Account update when Industry is blank and alert its owner.

## Requirements

- [Claude Code](https://code.claude.com), or another agent that can run shell commands and load Agent Skills
- Python 3.9+ (standard library only). On Windows, also `pip install tzdata`: Windows Python has no time zone database, and the skill needs it to read the local start time in Flow emails.
- [Salesforce CLI](https://developer.salesforce.com/tools/salesforcecli) (`sf`), logged in to the org where the error happened (`sf org login web --alias prod`)
- A user who can read the records involved. Typically also **View Setup and Configuration** (flow metadata) and **API Enabled**. Some checks need more: `LoginHistory` needs **Manage Users**. A check that fails is reported as a gap, never fatal.

The agent reads the query results (record names, user names, code excerpts). See [SECURITY.md](SECURITY.md) before running it against production.

## Install

**As a Claude Code plugin**
```
/plugin marketplace add barakva/salesforce-error-rca
/plugin install salesforce-error-rca@salesforce-error-rca
```
The skill then shows as `salesforce-error-rca:sf-error-rca`.

**As a plain skill** (all your projects; use `.claude/skills/` inside a project for one project only):
```bash
git clone https://github.com/barakva/salesforce-error-rca.git ~/.claude/skills/sf-error-rca
```

## Use

Paste the error into Claude Code and ask what happened. Name the org alias: *"This came from prod, alias `prod`."* If you don't, the skill matches the org Id in the email to your logged-in orgs, or asks. It never falls back silently to your `sf` default org.

Output goes to the data folder: `$SF_RCA_DATA`, or `./sf-error-rca-data/` in your current directory.

| File | What it holds |
|---|---|
| `reports/<date>-<signature>.md` | One RCA per distinct error |
| `registry.md` | Known errors: signature, first and last seen, occurrences, root cause, fix, status |
| `rca-log.md` | One row per run: the evidence that proved the cause, what misled, corrections |
| `playbook-notes.md` | Patterns learned on your org, read on the next run |

These files name records and users. **Add the folder to `.gitignore`** if it sits inside a repo. Working with several orgs? Use one data folder per org (`SF_RCA_DATA=./sf-error-rca-data/<alias>`), so a sandbox error doesn't count as a production one.

When you deploy a fix, tell Claude ("the fix for X is deployed"). The registry marks it Fixed. Later, ask "did the fix for X work?": the skill checks `FlowInterview` and marks it Verified (no recurrence for 14 days while the path still runs) or Regression.

### Run the scripts yourself

```bash
SKILL="$HOME/.claude/skills/sf-error-rca"   # or the plugin's folder
python3 "$SKILL/scripts/parse_error_email.py" error.txt > parsed.json
python3 "$SKILL/scripts/collect_evidence.py" parsed.json --target-org prod > evidence.json
python3 "$SKILL/scripts/registry.py" list
```

## Try it on a demo org

`examples/demo-org/` deploys a validation rule, two flows and an Apex trigger that fail on purpose, to a **Developer Edition or scratch org**. Its README has the commands to reproduce each error. Paste what you get, or use the matching samples in `tests/fixtures/`.

## What's inside

| Path | Purpose |
|---|---|
| `SKILL.md` | The protocol the agent follows |
| `scripts/parse_error_email.py` | Pasted text → signature and fields (Flow, Apex, UI message, fault alert; bulk emails) |
| `scripts/collect_evidence.py` | The read-only evidence pass |
| `scripts/registry.py` | Known-error registry and run log |
| `references/error-playbooks.md` | Per-exception-code hypotheses, evidence and ranked fixes |
| `references/report-template.md` | The RCA report layout |
| `examples/demo-org/` | Deployable demo errors |
| `tests/`, `evals/` | Unit tests (no org needed) and agent test cases |

## Limits

- `FlowInterview` keeps error rows for about 2 weeks, and keeps one row per failed transaction, not per interview. Longer history needs your old error emails. The skill asks for them.
- By default, flow error emails go to the flow's **last modifier**. If that person left, the errors email no one. The skill flags this, but it can't find errors nobody received. Check `FlowInterview`.
- A UI message names no record, user or element. The skill infers them from `FlowInterview` and says so.
- It analyzes. It doesn't fix. That is deliberate.

## License

[MIT](LICENSE). Not affiliated with or endorsed by Salesforce or Anthropic.
