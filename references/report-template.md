# RCA Report Template

Write the report as markdown to `<data folder>/reports/<YYYY-MM-DD>-<slug>.md`, where `<slug>` is the signature in lowercase with every run of non-alphanumeric characters replaced by `-` (cut to 80 characters). The reader is an admin who never saw the error message. They must be able to act on the report alone, or paste it into a ticket.

Keep the section order. Keep the `Signature:` line exact: it is how a later run, or a person, matches the report to the registry. Write every time in UTC with a `Z`.

```markdown
# RCA: <EXCEPTION_CODE> in <Flow label or Apex entry>

**Signature:** `<signature>`
**Occurrences:** <n failed interviews> (<first UTC> → <last UTC>) · **Users:** <names> · **Org:** <org name> (<production|sandbox>)
**Source:** <flow API name> v<active version> · **Element:** <element> (<type>)   ← for Apex: class/trigger + line
**Status:** New | Known (registry: <status>) | Regression of <link>   · **Confidence:** high | medium | low
**Reported by:** <user, what they said, when>   ← only for a user's report

## Bottom line
2–3 plain sentences: what happened, why, and what it cost (lost saves? wrong values? noise only?).

## Impact
- Data lost? (record missing even with ALL ROWS → the save rolled back; or the edit didn't save)
- Affected records and users (Ids)
- Did a retry or a later edit save? (field history, the user's later records)
- Exposure: how many records are set up to fail the same way next (the count query and its result)

## Evidence chain
| # | Finding | Evidence (query or artifact) |
|---|---|---|
| 1 | … | … |

## Contributing conditions (all must be true)
1. …

## Suggested resolution
| Priority | Action | Why it works | Risk |
|---|---|---|---|
| Now | data repair / user action for records already affected | … | … |
| Root fix | the smallest change that removes the cause | … | … |
| Structural | what stops the whole class of error | … | … |

**Same weakness elsewhere:** other flows or elements to fix in the same change (from `same_weakness_flows` with high relevance, and `twin_flows`).

## Open questions
- Anything the evidence did not explain, and every failed check from `check_errors` that you could not close by hand.

---
*Read-only analysis by sf-error-rca. Nothing was changed in the org.*
```

## Short forms

- **Known error, new occurrences** (registry Open, `already_counted: false`, and the new failures fit the registered root cause): write `<date>-<slug>-occurrences.md` with only the header, a "New occurrences" section (count, time range, users, record Ids) and one line on whether they fit the registered root cause. Don't repeat the full RCA.
- **Already counted** (`already_counted: true`): write no report. Tell the user it is a known error, already recorded, and link the earlier report.
- **Dry run** (`--dry-run` in the request): write the report, but skip the registry and the run log.
