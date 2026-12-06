# Changelog

## 0.1.0 — unreleased

First public release.

- Paste-in input: Flow error emails (including bulk emails with several failed interviews), Apex exception emails, the Lightning "We can't save this record" message, and fault-path alerts. Several messages pasted together are grouped by signature and org.
- Read-only evidence pass (`collect_evidence.py`): rolled-back saves (new records and edits), running user and login apps, write bursts, the active flow version and its weaknesses, `FlowInterview` history, Apex code around the failing line, same-weakness flows, data skew, and the error-email recipient.
- Wrong-org guard: stops when the pasted org Id differs from the target org.
- Matches the validation rule behind a FIELD_CUSTOM_VALIDATION_EXCEPTION (with its formula), shows the failing element's field assignments, and lists active Apex triggers on the objects involved.
- Windows-safe: UTF-8 input and output whatever the console code page, and arguments that `sf.cmd` would misread are refused.
- Playbooks for common Flow/DML codes and Apex exceptions.
- Markdown RCA report, local known-error registry (Open → Fixed → Verified / Regression) and run log.
- Demo org package with errors to reproduce, and unit tests that need no org (Linux, macOS, Windows; Python 3.9 and 3.13).
