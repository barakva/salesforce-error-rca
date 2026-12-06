# Changelog

## 0.2.0 — 2026-12-06

RCA for user-reported errors.

- **A user's own description** ("I tried to close this deal and got an error saying …") parses as `user_report`: record Ids and Lightning record URLs, the quoted message, and access wording are extracted. The skill asks for the missing facts (who, which record, roughly when, the exact message).
- **Find the failure from who and when:** `collect_evidence.py --user <Id|username|full name> --time-utc <ISO>` searches the user's `FlowInterview` errors around that time and resolves them to flows through `FlowVersionView`. It picks a failure only when the user is known and the failure matches the report (message, code; for a screen flow's fault screen, the only screen-flow failure). Each pick says why (`pick_basis`). A name that fits several users is never guessed. The rest of the evidence then runs as for an error email, with the exact failure time.
- **Messages users see:** the on-screen Apex trigger error (`Apex trigger X caused an unexpected exception …`) and a screen flow's "An unhandled fault has occurred in this flow" are recognized. The trigger's object is found from the trigger name.
- **Validation rules from a user's words:** a rule shown straight to the user carries no exception code. Its message is now matched anyway, and `same_object_as_record` tells a direct edit from automation that wrote another record.
- **Access complaints:** `user_access` shows which profile or permission set grants each object permission, the org-wide default (and the external one for portal users), the user's access to the record, permission sets that need session activation, and permission set groups not yet recalculated.
- **Registry:** `registry.py upsert` refuses a placeholder signature (`?|?|CODE`), so unrelated user reports don't share one row.
- **Parser fixes:** an email pasted with its bare subject line, or forwarded, keeps its signature. A trigger that fails inside a Queueable's DML no longer replaces the Queueable as the entry point. Curly and single quotes, error codes typed without a colon, and 18-character Ids with a bad checksum are handled.
- A user's note pasted with an error message is kept as `user_note`.

## 0.1.0 — 2026-12-06

First public release.

- Paste-in input: Flow error emails (including bulk emails with several failed interviews), Apex exception emails, the Lightning "We can't save this record" message, and fault-path alerts. Several messages pasted together are grouped by signature and org.
- Read-only evidence pass (`collect_evidence.py`): rolled-back saves (new records and edits), running user and login apps, write bursts, the active flow version and its weaknesses, `FlowInterview` history, Apex code around the failing line, same-weakness flows, data skew, and the error-email recipient.
- Wrong-org guard: stops when the pasted org Id differs from the target org.
- Matches the validation rule behind a FIELD_CUSTOM_VALIDATION_EXCEPTION (with its formula), shows the failing element's field assignments, and lists active Apex triggers on the objects involved.
- Windows-safe: UTF-8 input and output whatever the console code page, and arguments that `sf.cmd` would misread are refused.
- Playbooks for common Flow/DML codes and Apex exceptions.
- Markdown RCA report, local known-error registry (Open → Fixed → Verified / Regression) and run log.
- Demo org package with errors to reproduce, and unit tests that need no org (Linux, macOS, Windows; Python 3.9 and 3.13).
