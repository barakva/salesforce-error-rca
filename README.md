# Salesforce Error RCA

[![tests](https://github.com/barakva/salesforce-error-rca/actions/workflows/test.yml/badge.svg)](https://github.com/barakva/salesforce-error-rca/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/barakva/salesforce-error-rca)](https://github.com/barakva/salesforce-error-rca/releases)
[![python](https://img.shields.io/badge/python-3.9%2B-blue)](#requirements)
[![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Paste a Salesforce error. Get the proven root cause and a ranked fix.**

An [Agent Skill](https://agentskills.io) for [Claude Code](https://code.claude.com). A Flow error email tells you *which* element failed. It doesn't tell you:
- whether the user's save was lost
- what else was writing at that second
- whether the flow changed that morning
- which other flows share the same weakness

Finding that out usually takes an hour of SOQL. This skill does it in one read-only pass and writes up the result.

> **Read-only.** The skill runs SELECT queries only. It never runs DML, deploys, activates a flow or executes Apex. It suggests the fix. You make the change.

## Example

*An illustrative exchange, based on the [demo org](examples/demo-org/)'s validation-rule error:*

> **You:** *(pastes a Flow error email)* Why did this fail? Org alias is `prod`.
>
> **Claude:** **Bottom line:** When Pat set the Opportunity to Closed Won, an after-save flow tried to mark its Account as a customer. An Account validation rule requires an Industry, and this Account has none. The flow's Update Records element has no fault path, so the whole save rolled back: the Opportunity is still in Negotiation. This is the 2nd failure this week, both on Accounts without an Industry, and 41 other open Opportunities sit on such Accounts.
>
> **Top fix:** Add a fault path to `Update_Account_to_Customer` now. Then set `Industry` in the update, or skip the update when Industry is blank and alert the Account owner.
>
> Full report: `sf-error-rca-data/reports/2026-12-03-…-field-custom-v.md`

## Quick start

**1. Install** as a Claude Code plugin:

```
/plugin marketplace add barakva/salesforce-error-rca
/plugin install salesforce-error-rca@salesforce-error-rca
```

Or clone it as a plain skill, for all your projects:

```bash
git clone https://github.com/barakva/salesforce-error-rca.git ~/.claude/skills/sf-error-rca
```

**2. Log in** to the org where the error happened:

```bash
sf org login web --alias prod
```

**3. Paste the error** into Claude Code and ask what happened. Name the org alias. If you don't, the skill matches the org Id in the email to your logged-in orgs, or asks. It never silently uses your default `sf` org.

### What you can paste

| Input | Starts with |
|---|---|
| Flow error email, including bulk emails with several failed interviews | `An Error Occurred with Your "…" Flow` |
| Apex exception email | `Apex script unhandled trigger exception by user/organization: …` |
| The message a user sees (or its screenshot, typed out) | `We can't save this record because the "…" process failed …` |
| A flow's own fault-path alert | `Flow: …` / `Error: …` |
| The Apex trigger error a user sees on screen | `Apex trigger X caused an unexpected exception …` |
| A screen flow's fault screen | `An unhandled fault has occurred in this flow` |
| **A user's own description** | *"I tried to close this deal and got an error saying …"* |

For a user's description, the skill asks for what it needs: who, which record, roughly when, and the exact message. From who and when, it finds the user's failures in `FlowInterview`. It picks one only when it matches what the user reported, then resolves it to the flow, the element and the exact time. For an access complaint, it checks the user's object permissions and record access instead.

## What it checks

About 20 read-only queries, run in parallel, in a few seconds:

| Question | How it answers |
|---|---|
| **Was the save lost?** | A new record missing even with `ALL ROWS` means the transaction rolled back. For an edit, it compares `LastModifiedDate` and field history with the exact failure time from `FlowInterview`. |
| **Who or what was writing?** | Login apps (an integration, an API client, a calendar sync) and per-second write bursts. |
| **Which flow version?** | When it went live, which elements have no fault path, after-save self-updates, and abandoned drafts. |
| **How often?** | `FlowInterview` error history by day and user, and whether the path has run since the last failure: fixed, or just quiet? |
| **Which rule or trigger?** | The validation rule whose message matches, with its formula, and the active Apex triggers on the objects involved. |
| **What else is exposed?** | Other active flows on the object with the same weakness. |
| **Apex** | The code around the failing line, from the stack trace. |
| **Right org?** | It stops if the org Id in the paste isn't the org you're querying. |

Then it applies the playbook for the exception code (lock contention, validation rules, inactive owners, null references, duplicate updates, managed packages, and more). It writes an RCA in markdown with:
- the bottom line and the impact
- the evidence chain and the contributing conditions
- a ranked fix: **now**, **root fix** and **structural**, naming every other flow that needs the same change

## Requirements

- [Claude Code](https://code.claude.com), or another agent that runs shell commands and loads Agent Skills.
- Python 3.9 or later, standard library only. On Windows, also run `pip install tzdata`, so the skill can read local times in Flow emails.
- The [Salesforce CLI](https://developer.salesforce.com/tools/salesforcecli) (`sf`).
- A Salesforce user who can read the records involved, typically with **View Setup and Configuration** and **API Enabled**. `LoginHistory` also needs **Manage Users**. A check the user can't run is reported as a gap. It never stops the analysis.

The agent reads the query results: record names, user names and code excerpts. Read [SECURITY.md](SECURITY.md) before you run it against production.

## Your data folder

The skill writes to `$SF_RCA_DATA`, or to `./sf-error-rca-data/` in your current folder:

| File | What it holds |
|---|---|
| `reports/` | One RCA report per distinct error |
| `registry.md` | Known errors: signature, first and last seen, occurrences, root cause, fix and status |
| `rca-log.md` | One row per run: the evidence that proved the cause, and what misled |
| `playbook-notes.md` | Patterns learned on your org, read on the next run |

- **These files name records and users.** If the folder sits inside a repo, add it to `.gitignore`.
- **Several orgs?** Use one folder per org (`SF_RCA_DATA=./sf-error-rca-data/<alias>`), so a sandbox error isn't counted as a production one.
- **Repeat errors** are recognized at once, and their occurrences aren't counted twice.
- **Fix tracking:** when you deploy a fix, tell Claude ("the fix for X is deployed"). Later, ask "did the fix for X work?". The skill checks `FlowInterview` and marks the error **Verified** (no recurrence for 14 days while the path still runs) or **Regression**.

## Try it on a demo org

[`examples/demo-org/`](examples/demo-org/) deploys a validation rule, two flows and an Apex trigger that fail on purpose. Use a free Developer Edition or a scratch org, never production. Its README has the commands to produce each error. Paste the error you get, or use the samples in [`tests/fixtures/`](tests/fixtures/).

## Limits

- **History is short.** `FlowInterview` keeps error rows for about 2 weeks, and one row per failed transaction, not per interview. For older history, the skill asks for your old error emails.
- **Some errors email no one.** By default, flow error emails go to the flow's last modifier. If that person has left, nobody receives them. The skill flags this, and checks `FlowInterview` for failures nobody saw.
- **A user's error message is thin.** It names no record, user or element. The skill infers them from `FlowInterview` and says so.
- **It analyzes. It doesn't fix.** That is deliberate.

## Run the scripts directly

The scripts also work without an agent:

```bash
SKILL="$HOME/.claude/skills/sf-error-rca"   # or the plugin's folder
python3 "$SKILL/scripts/parse_error_email.py" error.txt > parsed.json
python3 "$SKILL/scripts/collect_evidence.py" parsed.json --target-org prod > evidence.json
python3 "$SKILL/scripts/registry.py" list
```

| Path | Purpose |
|---|---|
| [`SKILL.md`](SKILL.md) | The protocol the agent follows |
| [`scripts/parse_error_email.py`](scripts/parse_error_email.py) | Pasted text → signature, record, user, org and time |
| [`scripts/collect_evidence.py`](scripts/collect_evidence.py) | The read-only evidence pass |
| [`scripts/registry.py`](scripts/registry.py) | Known-error registry and run log |
| [`references/error-playbooks.md`](references/error-playbooks.md) | Hypotheses, evidence and ranked fixes per exception code |
| [`references/report-template.md`](references/report-template.md) | The RCA report layout |
| [`tests/`](tests/), [`evals/`](evals/) | Unit tests (no org needed) and agent test cases |

## Contributing

New error patterns are the most valuable contribution: an exception code, a trap or a fix that the playbooks don't cover yet. See [CONTRIBUTING.md](CONTRIBUTING.md). Please don't paste raw error emails into issues. They contain org Ids, record Ids and names.

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). Not affiliated with or endorsed by Salesforce or Anthropic.
