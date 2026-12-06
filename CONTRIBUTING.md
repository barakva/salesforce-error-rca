# Contributing

Thanks for helping. The most valuable contributions are **new error patterns**: an exception code, a trap or a fix that the playbooks don't have yet.

## Ground rules

- **No org data in the repo.** No company, person or record names, no record Ids, org Ids or hostnames from a real org. Describe patterns generically ("a data-enrichment tool inserted Contacts in parallel"). Test fixtures use the demo org in `examples/demo-org/` or made-up values.
- **Read-only stays read-only.** The skill must never run DML, deploy, or execute code in an org.
- **Standard library only.** Scripts run on Python 3.9+ with no dependencies, on macOS, Linux and Windows.

## Adding an error pattern

1. Add or extend the code's section in `references/error-playbooks.md`: meaning, evidence, ranked fixes, and an **Avoid:** line for a fix that looks right but isn't.
2. If the parser needs to read a new message shape, add a fixture under `tests/fixtures/` and a case in `tests/test_parser.py`.
3. If a check is done by hand again and again, consider adding it to `scripts/collect_evidence.py`, with a fake-org test in `tests/test_evidence.py`.

## Running the tests

```bash
python3 -m unittest discover -s tests -v
```

No org is needed. CI runs the same command on Linux, macOS and Windows with Python 3.9 and 3.13.

## Testing against a real org

Use a Developer Edition or scratch org, never production. `examples/demo-org/` deploys two flows, a validation rule and an Apex trigger that fail on purpose, so you can produce real errors and run the skill end to end.
