#!/usr/bin/env python3
"""Known-error registry and RCA run log for the sf-error-rca skill.

Both are markdown tables, so people can read and review them and the agent can parse them.
They live in the data folder: $SF_RCA_DATA, or ./sf-error-rca-data under the current directory.
  registry.md   one row per error signature (<flow or apex entry>|<element>|<code>)
  rca-log.md    one row per RCA run (the learning record)

Usage:
  registry.py lookup "<signature>"                     -> JSON row, or {"found": false}
  registry.py upsert --signature S [--code C] [--source F] [--seen-utc ISO]... [--add-occurrences N]
                     [--root-cause TXT] [--fix-class TXT] [--link URL_OR_PATH] [--status S]
                     [--fixed-on DATE] [--verified-on DATE]
  registry.py list [--status Open]                     -> JSON rows
  registry.py log --signature S --known yes|no --decisive TXT --confidence high|medium|low
                  [--mode single|eval] [--misled TXT] [--tool-calls N] [--correction TXT]
  registry.py where                                    -> the data folder in use

Status: Open (RCA done) -> Fixed (fix deployed) -> Verified (no recurrence >= 14 days after Fixed on)
        | Regression (recurred after Fixed on).
"""
import argparse
import datetime as dt
import json
import os
import contextlib
import re
import tempfile
import time
import sys

REG_COLS = ["Signature", "Code", "Flow / Apex", "First seen", "Last seen", "Occurrences",
            "Root cause", "Fix class", "Report / ticket", "Status", "Fixed on", "Verified on"]
LOG_COLS = ["Date (UTC)", "Mode", "Signature", "Known?", "Decisive evidence", "What misled",
            "Confidence", "Tool calls", "Correction"]
STATUSES = ("Open", "Fixed", "Verified", "Regression")

REG_HEADER = """# Known Salesforce Errors: Registry

Maintained by the `sf-error-rca` skill (`scripts/registry.py`). One row per error signature
`<flow api name or apex entry>|<element>|<exception code>`.
Status: Open -> Fixed -> Verified | Regression. Rows name records and users: keep this file out of public repos.

"""
LOG_HEADER = """# sf-error-rca: Run Log

One row per run. "Decisive evidence" shows which check proved the cause, "What misled" shows the
traps, "Correction" records where a person overruled the RCA. Review it every ~10 runs.

"""


def data_dir():
    return os.environ.get("SF_RCA_DATA") or os.path.join(os.getcwd(), "sf-error-rca-data")


def reg_path():
    return os.path.join(data_dir(), "registry.md")


def log_path():
    return os.path.join(data_dir(), "rca-log.md")


def _cell(v):
    return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def _split_row(line):
    """Split a markdown table row on unescaped pipes."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    parts, cur, i = [], "", 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur += "|"
            i += 2
            continue
        if s[i] == "|":
            parts.append(cur.strip())
            cur = ""
        else:
            cur += s[i]
        i += 1
    parts.append(cur.strip())
    return parts


def read_table(path, cols):
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.startswith("|"):
                continue
            cells = _split_row(line)
            if cells[0] == cols[0] or set(cells[0]) <= {"-", " ", ":"}:
                continue
            cells += [""] * (len(cols) - len(cells))
            rows.append(dict(zip(cols, cells)))
    return rows


def write_table(path, cols, rows, header):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-", suffix=".md")
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(header)
            f.write("| " + " | ".join(cols) + " |\n")
            f.write("|" + "|".join("---" for _ in cols) + "|\n")
            for r in rows:
                f.write("| " + " | ".join(_cell(r.get(c, "")) for c in cols) + " |\n")
        for attempt in range(20):  # Windows refuses to replace a file another process is reading
            try:
                os.replace(tmp, path)  # never leave a half-written table
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


@contextlib.contextmanager
def locked(timeout=30, stale_after=120):
    """One writer at a time: read-modify-write of the registry and the log must not interleave."""
    os.makedirs(data_dir(), exist_ok=True)
    lock = os.path.join(data_dir(), ".lock")
    deadline = time.time() + timeout
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock) > stale_after:  # left by a crashed run
                    os.remove(lock)
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                raise SystemExit("The registry is locked by another run (%s). Retry, or delete the file if no run "
                                 "is active." % lock)
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def lookup(signature):
    rows = read_table(reg_path(), REG_COLS)
    for r in rows:
        if r["Signature"] == signature:
            return dict(found=True, **r)
    # A message without an API name or element ("<label>|?|<CODE>") matches on label + code when exactly one row fits.
    parts = signature.rsplit("|", 2)
    if len(parts) == 3 and parts[1] == "?":
        hits = [r for r in rows if parts[0] in (r["Flow / Apex"], r["Signature"].split("|")[0])
                and r["Signature"].endswith("|" + parts[2])]
        if len(hits) == 1:
            return dict(found=True, matched_by="flow label + code (the message names no element)", **hits[0])
    return {"found": False, "signature": signature}


def _norm_time(t):
    """Accept ...Z, ...+0000 and ...+00:00; store as YYYY-MM-DDTHH:MM:SSZ so min/max compare correctly."""
    s = re.sub(r"\.\d+", "", t.strip().replace(" ", "T"))  # drop fractional seconds (3.9 is strict)
    s = re.sub(r"Z$", "+00:00", s)
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        raise SystemExit("not an ISO time: %s" % t)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def unresolved(signature):
    """A signature with no flow or Apex entry ("?|?|CODE") would lump unrelated errors into one registry row."""
    return (signature or "").split("|", 1)[0].strip() in ("", "?")


def upsert(a):
    if unresolved(a.signature):
        raise SystemExit("Refusing signature %r: the source is unknown, so unrelated errors would share one row. "
                         "Resolve the flow or Apex entry first, use VR:<Object>.<Rule>|-|<CODE> or "
                         "ACCESS:<Object>|-|<CODE>, or log the run only." % a.signature)
    rows = read_table(reg_path(), REG_COLS)
    row = next((r for r in rows if r["Signature"] == a.signature), None)
    if row is None:
        row = {c: "" for c in REG_COLS}
        row.update(Signature=a.signature, Occurrences="0", Status="Open")
        rows.append(row)
    if a.status and a.status not in STATUSES:
        raise SystemExit("status must be one of: " + ", ".join(STATUSES))
    sets = {"Code": a.code, "Flow / Apex": a.source, "Root cause": a.root_cause, "Fix class": a.fix_class,
            "Report / ticket": a.link, "Status": a.status, "Fixed on": a.fixed_on, "Verified on": a.verified_on}
    for k, v in sets.items():
        if v is not None:
            row[k] = v
    if a.add_occurrences:
        # A hand-edited cell ("~12", "12 (est.)") must not crash the update: keep its leading number.
        m = re.match(r"\D*(\d+)", row.get("Occurrences") or "")
        row["Occurrences"] = str((int(m.group(1)) if m else 0) + a.add_occurrences)
    for t in a.seen_utc or []:
        t = _norm_time(t)
        row["First seen"] = min(filter(None, [row["First seen"], t]))
        row["Last seen"] = max(filter(None, [row["Last seen"], t]))
    write_table(reg_path(), REG_COLS, rows, REG_HEADER)
    return row


def log(a):
    rows = read_table(log_path(), LOG_COLS)
    row = {"Date (UTC)": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
           "Mode": a.mode, "Signature": a.signature, "Known?": a.known,
           "Decisive evidence": a.decisive, "What misled": a.misled or "",
           "Confidence": a.confidence, "Tool calls": a.tool_calls or "", "Correction": a.correction or ""}
    rows.append(row)
    write_table(log_path(), LOG_COLS, rows, LOG_HEADER)
    return dict(row, run_count=len(rows), self_review_due=len(rows) % 10 == 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("lookup")
    p.add_argument("signature")
    p = sub.add_parser("list")
    p.add_argument("--status", choices=STATUSES)
    sub.add_parser("where")
    p = sub.add_parser("upsert")
    p.add_argument("--signature", required=True)
    for f in ("code", "source", "root-cause", "fix-class", "link", "status", "fixed-on", "verified-on"):
        p.add_argument("--" + f)
    p.add_argument("--seen-utc", action="append", help="occurrence time (ISO); repeat for several")
    p.add_argument("--add-occurrences", type=int, default=0)
    p = sub.add_parser("log")
    p.add_argument("--mode", default="single", choices=["single", "eval"])
    p.add_argument("--signature", required=True)
    p.add_argument("--known", required=True, choices=["yes", "no"])
    p.add_argument("--decisive", required=True)
    p.add_argument("--misled")
    p.add_argument("--confidence", required=True, choices=["high", "medium", "low"])
    p.add_argument("--tool-calls")
    p.add_argument("--correction")
    a = ap.parse_args()
    if not a.cmd:
        ap.print_help()
        sys.exit(2)
    if a.cmd == "lookup":
        out = lookup(a.signature)
    elif a.cmd == "list":
        out = [r for r in read_table(reg_path(), REG_COLS) if not a.status or r["Status"] == a.status]
    elif a.cmd == "where":
        out = {"data_dir": data_dir(), "registry": reg_path(), "log": log_path(),
               "exists": os.path.isdir(data_dir())}
    elif a.cmd == "upsert":
        with locked():
            out = upsert(a)
    else:
        with locked():
            out = log(a)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
