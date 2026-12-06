#!/usr/bin/env python3
"""Run the standard RCA evidence checks for one parsed Salesforce error, read-only, in parallel.

Input: the JSON from parse_error_email.py. Output: one JSON summary on stdout. Every check is
independent: a failed check is reported in "check_errors" and never stops the others.

Usage:
  parse_error_email.py error.txt > parsed.json
  collect_evidence.py parsed.json --target-org <alias> [--window-min 10] [--login-hours 2]

  # an error with no pasted text (for example a FlowInterview row you found):
  collect_evidence.py --target-org <alias> --flow-api <ApiName> --element <Element> --code <CODE> \\
                      [--object <Object>] [--user-id 005...] [--time-utc <ISO>] [--record-id <Id>]

  # a user's own description (parse_error_email.py gives kind=user_report): add who and when, and
  # the script finds the user's failure in FlowInterview:
  collect_evidence.py parsed.json --target-org <alias> --user "Dana Smith" --time-utc <ISO> [--record-id <Id>]

Without --target-org the sf CLI's default org is used, and the output names it. The script stops
(exit 3) when the pasted text names a different org than the target, because evidence from the
wrong org is silently wrong (every record looks "rolled back"). Pass --allow-org-mismatch to override.

Read-only: SELECT queries through `sf data query` only. No DML, no deploys, no Apex execution.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from email.utils import parsedate_to_datetime
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover  (Python < 3.9)
    ZoneInfo = None
    ZoneInfoNotFoundError = KeyError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import registry  # noqa: E402
import parse_error_email  # noqa: E402

CALLS = Counter()
_CALLS_LOCK = threading.Lock()
SF = shutil.which("sf") or shutil.which("sf.cmd") or "sf"
SOQL_TIMEOUT = 180
# On Windows, sf is a .cmd batch file, and cmd.exe re-parses its command line. Python quotes each argument that
# holds a space, which makes & | < > ^ literal, but cmd.exe still ends a quoted argument at a quote character,
# breaks on a line break, and expands %NAME% when NAME is a defined environment variable. Refuse those.
CMD_SHIM = SF.lower().endswith((".cmd", ".bat"))
NAME_RE = re.compile(r"\w+")  # flow, element, object and Apex names are plain identifiers


def cmd_unsafe(arg):
    if re.search(r'["\r\n]', arg):
        return "a quote or a line break"
    env = {k.upper() for k in os.environ}
    hit = next((m.group(1) for m in re.finditer(r"(?=(%([^%]+)%))", arg) if m.group(2).upper() in env), None)
    if hit:
        return "%s, which cmd.exe would replace with an environment variable" % hit
    if re.search(r"[&|<>^]", arg) and not re.search(r"\s", arg):
        return "a shell operator in an argument that would not be quoted"
    return None


def run_sf(args, timeout):
    if CMD_SHIM:
        for x in args:
            why = cmd_unsafe(x)
            if why:
                raise ValueError("refused for sf.cmd: the argument %r holds %s" % (x[:80], why))
    return subprocess.run([SF] + args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)

# Parents whose child counts matter for lock contention / data skew (Salesforce guidance: > 10,000 children)
CHILD_COUNTS = {
    "Campaign": [("CampaignMember", "CampaignId")],
    "Account": [("Contact", "AccountId"), ("Opportunity", "AccountId"), ("Case", "AccountId")],
    "Opportunity": [("OpportunityLineItem", "OpportunityId"), ("OpportunityContactRole", "OpportunityId")],
}
SKEW_THRESHOLD = 10000
MERGEABLE = {"Account", "Contact", "Lead", "Case"}
NAME_FIELD = {"Case": "CaseNumber", "Task": "Subject", "Event": "Subject", "Contract": "ContractNumber",
              "Order": "OrderNumber", "Solution": "SolutionName", "Idea": "Title"}
HISTORY_OBJECT = {"Opportunity": "OpportunityFieldHistory"}
DML_TYPES = ("recordCreates", "recordUpdates", "recordDeletes")


# ---------- plumbing ----------

def sf_query(org, soql, tooling=False, all_rows=False):
    cmd = ["data", "query", "--target-org", org, "--json", "--query", soql]
    if tooling:
        cmd.append("--use-tooling-api")
    if all_rows:
        cmd.append("--all-rows")
    with _CALLS_LOCK:
        CALLS["sf_query"] += 1
    p = run_sf(cmd, SOQL_TIMEOUT)
    try:
        d = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise RuntimeError((p.stderr or p.stdout or "no output from sf")[:300])
    if d.get("status") != 0:
        raise RuntimeError(str(d.get("message", "query failed"))[:300])
    return d["result"]["records"]


def default_org():
    try:
        p = run_sf(["config", "get", "target-org", "--json"], 60)
        res = json.loads(p.stdout).get("result") or []
        return next((r.get("value") for r in res if r.get("value")), None)
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return None


def q(s):
    """Escape a value for a single-quoted SOQL string."""
    return str(s).replace("\\", "\\\\").replace("'", "\\'")


def safe_id(s, prefix=None):
    """Only pass well-formed Ids into SOQL."""
    if s and re.fullmatch(r"[a-zA-Z0-9]{15}(?:[a-zA-Z0-9]{3})?", s) and (not prefix or s.startswith(prefix)):
        return s
    return None


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(s):
    """Salesforce / ISO time string -> aware UTC datetime (handles Z, +0000, +00:00, fractions)."""
    if not s:
        return None
    raw = s
    s = re.sub(r"\.\d+", "", s.strip().replace(" ", "T"))
    s = re.sub(r"Z$", "+00:00", s)
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        try:  # a mail header date: "Thu, 03 Dec 2026 17:58:02 +0000"
            d = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            raise ValueError("unreadable time: %r" % raw)
    return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)


def safe(fn, errors, name):
    try:
        return fn()
    except Exception as e:  # report, never stop
        errors[name] = "%s: %s" % (type(e).__name__, e)
        return None


def interview_prefix(template, fallback):
    """The fixed text before the first merge field of a flow's interview label template."""
    if template:
        pre = template.split("{!")[0].strip()
        if pre:
            return pre
    return fallback


# ---------- checks ----------

def check_org(org):
    r = sf_query(org, "SELECT Id, Name, IsSandbox, OrganizationType, InstanceName FROM Organization")[0]
    return {"alias": org, "id": r["Id"], "name": r["Name"], "is_sandbox": r["IsSandbox"],
            "edition": r.get("OrganizationType"), "instance": r.get("InstanceName")}


def object_for_prefix(org, prefix):
    r = sf_query(org, "SELECT QualifiedApiName, Label FROM EntityDefinition WHERE KeyPrefix = '%s'" % q(prefix))
    return (r[0]["QualifiedApiName"], r[0]["Label"]) if r else (None, None)


def object_by_name(org, name):
    r = sf_query(org, "SELECT QualifiedApiName, Label FROM EntityDefinition WHERE QualifiedApiName = '%s'" % q(name))
    if not r:  # a fault alert or UI message may give the label instead
        r = sf_query(org, "SELECT QualifiedApiName, Label FROM EntityDefinition WHERE Label = '%s'" % q(name))
    return (r[0]["QualifiedApiName"], r[0]["Label"]) if r else (None, None)


def resolve_object(org, hint, rid):
    """Object from a name or label (fault alert / UI message), else from the record Id's key prefix."""
    res = object_by_name(org, hint) if hint else (None, None)
    if not res[0] and rid:
        res = object_for_prefix(org, rid[:3])
    return res


def check_user(org, uid=None, name=None):
    where = "Id = '%s'" % uid if uid else "Name = '%s'" % q(name)
    r = sf_query(org, "SELECT Id, Name, Username, IsActive, TimeZoneSidKey, LocaleSidKey, Profile.Name, UserRole.Name, "
                      "UserType FROM User WHERE " + where)
    if len(r) != 1:
        return {"ambiguous_name": name, "matches": len(r)} if name and r else None
    u = r[0]
    return {"id": u["Id"], "name": u["Name"], "username": u["Username"], "active": u["IsActive"],
            "tz": u["TimeZoneSidKey"], "locale": u.get("LocaleSidKey"), "profile": (u.get("Profile") or {}).get("Name"),
            "role": (u.get("UserRole") or {}).get("Name"), "user_type": u.get("UserType")}


MONTH_FIRST = ("%m/%d/%Y, %I:%M %p", "%m/%d/%Y %I:%M %p", "%m/%d/%Y, %H:%M", "%m/%d/%Y %H:%M")
DAY_FIRST = ("%d/%m/%Y, %H:%M", "%d/%m/%Y %H:%M", "%d/%m/%Y, %I:%M %p", "%d/%m/%Y %I:%M %p",
             "%d.%m.%Y, %H:%M", "%d.%m.%Y %H:%M", "%d-%m-%Y %H:%M")
YEAR_FIRST = ("%Y-%m-%d %H:%M", "%Y-%m-%d, %H:%M", "%Y/%m/%d %H:%M", "%Y/%m/%d, %H:%M", "%Y.%m.%d %H:%M")


def _strptime_any(s, fmts):
    for fmt in fmts:
        try:
            return dt.datetime.strptime(s, fmt), fmt
        except ValueError:
            continue
    return None, None


def time_anchor(parsed, tz, locale=None):
    """-> (UTC datetime, how, kind). kind sets the precision window: received / start / none."""
    if parsed.get("received_utc"):
        return parse_time(parsed["received_utc"]), "message received time (UTC)", "received"
    s = (parsed.get("start_time_local") or "").strip()
    if not s:
        return None, "no time anchor", None
    if not tz:
        return None, "no time anchor: the start time is local, and the running user's time zone is unknown", None
    try:
        # UTC and GMT need no time zone database (Windows Python ships without one).
        zone = dt.timezone.utc if tz in ("UTC", "GMT", "Etc/UTC", "Etc/GMT") else ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return None, ("no time anchor: time zone %s is unknown to this Python (on Windows: pip install tzdata), "
                      "so the local start time can't be converted. Pass --time-utc." % tz), None
    if locale:
        us = locale.startswith(("en_US", "en_PH", "es_US"))
        local, fmt = _strptime_any(s, YEAR_FIRST + (MONTH_FIRST + DAY_FIRST if us else DAY_FIRST + MONTH_FIRST))
    else:
        # No locale: refuse a date that reads two ways (3/12 vs 12/3).
        m_first, f1 = _strptime_any(s, MONTH_FIRST)
        d_first, f2 = _strptime_any(s, DAY_FIRST)
        if m_first and d_first and m_first != d_first:
            return None, ("no time anchor: %r reads as day-first or month-first, and the user's locale is unknown. "
                          "Pass --time-utc." % s), None
        local, fmt = (m_first, f1) if m_first else (d_first, f2) if d_first else _strptime_any(s, YEAR_FIRST)
    if not local:
        return None, "no time anchor: unreadable start time %r. Pass --time-utc." % s, None
    return (local.replace(tzinfo=zone).astimezone(dt.timezone.utc),
            "start time read as %s in %s (the running user's time zone and locale %s; minute precision)"
            % (fmt, tz, locale or "unknown"), "start")


# Where the failure can lie, relative to the anchor, for each kind of anchor.
WINDOWS = {
    "precise": (dt.timedelta(0), dt.timedelta(0)),  # the interview's own FlowInterview row
    "received": (dt.timedelta(minutes=15), dt.timedelta(0)),  # the email arrives after the failure
    "start": (dt.timedelta(seconds=30), dt.timedelta(minutes=3)),  # start time is cut to the minute
    "approx": (dt.timedelta(seconds=90), dt.timedelta(seconds=90)),  # the caller's time, or an inferred row
}


def window(t, kind):
    lo, hi = WINDOWS[kind]
    return t - lo, t + hi


def rows_window(rows):
    """Several FlowInterview rows could be this interview's (labels have minute precision): the failure is one
    of them, so it lies between the earliest and the latest."""
    times = sorted(parse_time(x["created"]) for x in rows)
    return times[0], times[-1]


def edit_verdict(last_modified, last_modified_by, span, how):
    lo, hi = span
    lmd = parse_time(last_modified)
    if lmd < lo:
        return ("The record exists but was last modified at %s, before the failure: the edit that fired the flow "
                "did NOT save (rolled back)." % last_modified)
    if lmd > hi:
        return ("The record was modified after the failure (%s by %s): a retry or a later edit saved. Read "
                "trigger_record_history to see what changed." % (last_modified, last_modified_by))
    return ("Inconclusive: last modified %s falls inside the time anchor's window (%s). Check the field the edit "
            "changed (for example StageName) and trigger_record_history." % (last_modified, how))


def save_mode(p, flow):
    """How the triggering record was being saved: create / update / saved (handled fault) / unknown.
    Only a create can be rolled back out of existence, and only an update has an edit to lose."""
    if p.get("kind") == "fault_alert":
        return "saved"
    if p.get("kind") == "apex":
        ev = p.get("trigger_event") or ""
        return "create" if "Insert" in ev else "update" if "Update" in ev else "unknown"
    if flow.get("trigger_type") not in ("RecordAfterSave", "RecordBeforeSave"):
        return "unknown"  # scheduled, platform event, autolaunched, screen, or the flow check failed
    rtt = flow.get("record_trigger_type") or ""
    if rtt == "Create":
        return "create"
    if rtt == "Update":
        return "update"
    if rtt == "CreateAndUpdate" and p.get("kind") == "flow" and "record_prior" in p:
        return "update" if p["record_prior"] else "create"
    return "unknown"


MISSING = {
    "create": ("never committed: transaction rolled back (save lost)",
               "Missing even with ALL ROWS. With no fault path, the error undid the whole save, including the "
               "user's own record."),
    "update": ("missing: hard-deleted, or not visible to you",
               "The flow fired on an update, so the record existed before the failure. Missing even with ALL ROWS "
               "means it was hard-deleted (or emptied from the recycle bin) later, or your user can't see it. "
               "This is not a rollback."),
    "saved": ("missing: deleted after the save, or not visible to you",
              "A fault path caught the error, so the record saved. It is gone now: deleted later, or not visible."),
    "unknown": ("missing: cause unknown (never committed, hard-deleted, or not visible to you)",
                "The run type doesn't say whether this record was being created. Check the user's save and the "
                "recycle bin by hand before calling it lost."),
}


def check_record(org, obj, rid, mode="unknown"):
    fields = "Id, CreatedDate, CreatedBy.Name, LastModifiedDate, LastModifiedBy.Name"
    r = sf_query(org, "SELECT %s FROM %s WHERE Id = '%s'" % (fields, obj, rid))
    if r:
        x = r[0]
        return {"verdict": "exists", "created": x["CreatedDate"], "created_by": (x.get("CreatedBy") or {}).get("Name"),
                "last_modified": x["LastModifiedDate"], "last_modified_by": (x.get("LastModifiedBy") or {}).get("Name")}
    extra = ", MasterRecordId" if obj in MERGEABLE else ""
    r = sf_query(org, "SELECT Id, IsDeleted%s FROM %s WHERE Id = '%s'" % (extra, obj, rid), all_rows=True)
    if r:
        if r[0].get("MasterRecordId"):
            return {"verdict": "merged", "master_record_id": r[0]["MasterRecordId"]}
        return {"verdict": "deleted (recycle bin)"}
    verdict, note = MISSING[mode]
    return {"verdict": verdict, "note": note}


def check_field_history(org, obj, rid, t):
    """Field history of the trigger record from 1 h before the failure: did a later edit or retry save?"""
    hist = HISTORY_OBJECT.get(obj) or (obj[:-3] + "__History" if obj.endswith("__c") else obj + "History")
    fk = "ParentId" if obj.endswith("__c") else obj + "Id"
    lo = iso(t - dt.timedelta(hours=1))
    r = sf_query(org, "SELECT Field, OldValue, NewValue, CreatedDate, CreatedBy.Name FROM %s WHERE %s = '%s' "
                      "AND CreatedDate >= %s ORDER BY CreatedDate LIMIT 30" % (hist, fk, rid, lo))
    return {"object": hist, "since": lo, "rows": [
        {"field": x["Field"], "old": x.get("OldValue"), "new": x.get("NewValue"), "at": x["CreatedDate"],
         "by": (x.get("CreatedBy") or {}).get("Name")} for x in r],
        "note": "Only tracked fields appear. Empty does not prove nothing changed."}


def check_other_records(org, obj, ids, mode="unknown"):
    """The same check for every other interview's record in the same paste (bulk saves)."""
    ids = [i for i in ids if safe_id(i)]
    if not ids:
        return None
    id_list = ",".join("'%s'" % i for i in ids)
    live = {x["Id"][:15]: x for x in sf_query(org, "SELECT Id, LastModifiedDate, LastModifiedBy.Name FROM %s "
                                                   "WHERE Id IN (%s)" % (obj, id_list))}
    anyrow = {x["Id"][:15] for x in sf_query(org, "SELECT Id FROM %s WHERE Id IN (%s)" % (obj, id_list), all_rows=True)}
    missing_key = "rolled_back" if mode == "create" else "missing"
    out = {"checked": len(ids), "exists": [], "deleted": [], missing_key: [], "_live": live}
    for i in ids:
        k = i[:15]
        (out["exists"] if k in live else out["deleted"] if k in anyrow else out[missing_key]).append(i)
    if out[missing_key]:
        out["missing_means"] = MISSING[mode][0]
    return out


def check_logins(org, uid, t, hours):
    lo, hi = iso(t - dt.timedelta(hours=hours)), iso(t + dt.timedelta(hours=1))
    r = sf_query(org, "SELECT LoginTime, Application, LoginType, Status FROM LoginHistory WHERE UserId = '%s' "
                      "AND LoginTime >= %s AND LoginTime <= %s ORDER BY LoginTime" % (uid, lo, hi))
    before = [x for x in r if parse_time(x["LoginTime"]) <= t]
    return {"window": "%s -> %s" % (lo, hi), "count": len(r), "apps": dict(Counter(x["Application"] for x in r)),
            "login_types": dict(Counter(x["LoginType"] for x in r)),
            "last_before_error": ("%s %s" % (before[-1]["LoginTime"], before[-1]["Application"])) if before else None,
            "hint": "An integration app (data enrichment, marketing sync, Data Loader, an API client) near the error "
                    "means bulk or parallel writes. No browser login at all means the user was not at the keyboard."}


def check_activity(org, obj, uid, t, minutes):
    lo, hi = iso(t - dt.timedelta(minutes=minutes)), iso(t + dt.timedelta(minutes=minutes))
    out = {"window": "%s -> %s" % (lo, hi)}
    for kind, field, by in (("created", "CreatedDate", "CreatedById"), ("modified", "LastModifiedDate", "LastModifiedById")):
        r = sf_query(org, "SELECT Id, %s FROM %s WHERE %s = '%s' AND %s >= %s AND %s <= %s ORDER BY %s LIMIT 2000"
                     % (field, obj, by, uid, field, lo, field, hi, field))
        per_sec = Counter(x[field][:19] for x in r)
        out[kind] = {"count": len(r), "max_same_second": max(per_sec.values()) if per_sec else 0,
                     "busiest_seconds": per_sec.most_common(3)}
    out["hint"] = "max_same_second >= 2 means concurrent writes (bulk API, integration, or a mass update)."
    return out


def summarize_filters(start):
    fs = []
    for f in start.get("filters") or []:
        v = f.get("value") or {}
        val = next((v[k] for k in ("stringValue", "booleanValue", "numberValue", "elementReference", "dateValue")
                    if v.get(k) is not None), None)
        fs.append("%s %s %s" % (f.get("field"), f.get("operator"), val))
    return {"logic": start.get("filterLogic"), "filters": fs, "formula": start.get("filterFormula")}


def resolve_flow_api(org, label):
    """Messages that carry only the flow label (UI message, fault alert): find the API name."""
    r = sf_query(org, "SELECT ApiName, IsActive FROM FlowDefinitionView WHERE Label = '%s'" % q(label))
    active = [x for x in r if x["IsActive"]]
    pick = active if len(active) == 1 else r if len(r) == 1 else []
    return {"flow_api_name": pick[0]["ApiName"] if pick else None,
            "candidates": [x["ApiName"] for x in r] if not pick else None}


def is_self_update(e, obj):
    """recordUpdates element that writes the triggering record ($Record)."""
    if e.get("inputReference") == "$Record":
        return True
    if e.get("object") == obj:
        for f in e.get("filters") or []:
            v = (f.get("value") or {}).get("elementReference")
            if f.get("field") == "Id" and v in ("$Record.Id", "$Record"):
                return True
    return False


def scan_flow_dml(m, obj):
    """Fault-path and self-update facts for one flow version's metadata."""
    out = {"self_update_no_fault": [], "dml_no_fault": []}
    for t in DML_TYPES:
        for e in m.get(t) or []:
            if e.get("faultConnector"):
                continue
            if t == "recordUpdates" and is_self_update(e, obj):
                out["self_update_no_fault"].append(e.get("name"))
            else:
                tgt = e.get("object") or ""
                out["dml_no_fault"].append("%s (%s%s)" % (e.get("name"), t, ", " + tgt if tgt else ""))
    return out


def check_flow(org, api, element, element_type_hint=None, fault_handled=False):
    if not NAME_RE.fullmatch(api or "") or (element and not NAME_RE.fullmatch(element)):
        raise ValueError("not a flow or element API name: %r / %r" % (api, element))
    # A managed flow's API name is <namespace>__<DeveloperName> (a flow's own name can't hold "__").
    ns, dev = api.split("__", 1) if "__" in api else (None, api)
    fd = sf_query(org, "SELECT Id, ActiveVersionId, LatestVersionId FROM FlowDefinition WHERE DeveloperName = '%s' "
                       "AND NamespacePrefix %s" % (q(dev), "= '%s'" % q(ns) if ns else "= null"), tooling=True)
    if not fd:
        return {"found": False, "note": "No flow with this API name in the target org. Wrong org, or deleted?"}
    av, lv = fd[0]["ActiveVersionId"], fd[0]["LatestVersionId"]
    out = {"found": True, "definition_id": fd[0]["Id"], "active_version_id": av, "latest_version_id": lv,
           "newer_draft_exists": bool(av and lv and av != lv)}
    if not av:
        out["note"] = "No active version: the flow was deactivated after the error, or the error came from a test run."
        return out
    r = sf_query(org, "SELECT VersionNumber, Status, LastModifiedDate, Metadata FROM Flow WHERE Id = '%s'" % av,
                 tooling=True)[0]
    m = r["Metadata"] or {}
    # Errors that start right after a version went live point at that version's change.
    out["active_version_since"] = r.get("LastModifiedDate")
    if out["newer_draft_exists"]:
        d = sf_query(org, "SELECT VersionNumber, Status, LastModifiedDate FROM Flow WHERE Id = '%s'" % lv, tooling=True)
        if d:
            out["newer_draft"] = {"version": d[0]["VersionNumber"], "status": d[0]["Status"],
                                  "last_modified": d[0]["LastModifiedDate"],
                                  "note": "A newer draft is often an abandoned fix attempt: read it before suggesting "
                                          "a fix. Never activate it as is."}
    start = m.get("start") or {}
    lm = sf_query(org, "SELECT LastModifiedBy FROM FlowDefinitionView WHERE ApiName = '%s'" % q(api))
    out["error_email_recipient"] = check_error_email_recipient(org, lm[0]["LastModifiedBy"]) if lm else None
    out["interview_label_template"] = m.get("interviewLabel")
    out.update({"label": m.get("label"), "active_version": r["VersionNumber"], "process_type": m.get("processType"),
                "trigger_type": start.get("triggerType"), "record_trigger_type": start.get("recordTriggerType"),
                "object": start.get("object"), "entry": summarize_filters(start), "run_in_mode": m.get("runInMode"),
                "async_or_scheduled_paths": [p.get("pathType") or p.get("name") for p in start.get("scheduledPaths") or []]})
    failing = None
    for t in DML_TYPES + ("actionCalls", "subflows"):
        for e in m.get(t) or []:
            if e.get("name") == element:
                failing = {"name": element, "type": t, "has_fault_connector": bool(e.get("faultConnector")),
                           "target_object": e.get("object") or (start.get("object")
                                                                if e.get("inputReference") == "$Record" else None),
                           "definition": element_summary(e)}
    if failing is None and element:
        for t, els in m.items():
            if isinstance(els, list) and any(isinstance(e, dict) and e.get("name") == element for e in els):
                failing = {"name": element, "type": t, "has_fault_connector": None}
    if failing is None and not element and element_type_hint:
        # UI message: the failing element had NO fault path (the error reached the user).
        # Fault alert: the failing element HAS a fault path (it sent the alert).
        cands = [e for e in m.get(element_type_hint) or [] if bool(e.get("faultConnector")) == fault_handled]
        if len(cands) == 1:
            e = cands[0]
            failing = {"name": e.get("name"), "type": element_type_hint, "has_fault_connector": fault_handled,
                       "target_object": e.get("object"), "definition": element_summary(e),
                       "resolved_from": "the only %s element %s a fault path" % (element_type_hint,
                                                                              "with" if fault_handled else "without")}
        else:
            out["failing_element_candidates"] = [e.get("name") for e in cands]
    out["failing_element"] = failing or {"name": element, "note": "not found in the active version (changed since "
                                                                  "the error?), or not resolvable from the message"}
    scan = scan_flow_dml(m, start.get("object"))
    out["elements_without_fault_path"] = scan["self_update_no_fault"] + scan["dml_no_fault"]
    out["self_update_no_fault"] = scan["self_update_no_fault"]
    if start.get("triggerType") == "RecordAfterSave" and scan["self_update_no_fault"]:
        out["self_update_hint"] = ("After-save flow updates its own triggering record with no fault path: a second DML "
                                   "that re-runs validation rules, platform checks and triggers, and loses the whole "
                                   "save on failure. Usual root fix: move these field stamps to a before-save flow.")
    return out


def _value(v):
    """A flow value object -> its readable form ({!ref}, 'text', 42, true)."""
    v = v or {}
    if v.get("elementReference") is not None:
        return "{!%s}" % v["elementReference"]
    for k in ("stringValue", "numberValue", "booleanValue", "dateValue", "dateTimeValue"):
        if v.get(k) is not None:
            return repr(v[k]) if k == "stringValue" else v[k]
    return None


def element_summary(e):
    """What a DML element does, compactly: target, filters, field assignments, connectors. Shows where a null
    value came from without reading the whole flow."""
    out = {"label": e.get("label"), "object": e.get("object"), "input_reference": e.get("inputReference"),
           "filters": ["%s %s %s" % (f.get("field"), f.get("operator"), _value(f.get("value")))
                       for f in e.get("filters") or []],
           "assignments": ["%s = %s" % (a.get("field"), _value(a.get("value"))) for a in e.get("inputAssignments") or []],
           "next": (e.get("connector") or {}).get("targetReference"),
           "on_fault": (e.get("faultConnector") or {}).get("targetReference")}
    return {k: v for k, v in out.items() if v not in (None, [], "")}


def check_validation_rules(org, messages, record_object=None):
    """Active validation rules whose error message matches the error text (or any of several candidate texts,
    for a user's description), with their formulas."""
    norm = lambda s: re.sub(r"[\s.]+$", "", " ".join((s or "").split())).lower()  # noqa: E731

    def clean(m):
        m = re.sub(r"^.*?first error:\s*[A-Z_]+,\s*", "", m or "", flags=re.S)  # Apex DmlException
        return norm(re.sub(r":\s*\[[\w\s,]*\]\s*$", "", m))  # the trailing ": [Field, ...]"
    wants = [w for w in (clean(m) for m in ([messages] if isinstance(messages, str) else messages or [])) if w]
    if not wants:
        return None
    rows = sf_query(org, "SELECT Id, ValidationName, EntityDefinition.QualifiedApiName, ErrorMessage FROM ValidationRule "
                         "WHERE Active = true", tooling=True)
    # Exact match first. Containment (the error text adds a prefix or the field name) only for messages long enough
    # not to match by accident: a rule whose message is "Required" would otherwise match everything.
    exact = [r for r in rows if norm(r.get("ErrorMessage")) in wants]
    hits = exact or [r for r in rows if len(norm(r.get("ErrorMessage"))) >= 20
                     and any(norm(r["ErrorMessage"]) in w for w in wants)]
    out = []
    for r in hits[:3]:
        md = sf_query(org, "SELECT Metadata FROM ValidationRule WHERE Id = '%s'" % r["Id"], tooling=True)
        m = (md[0].get("Metadata") if md else None) or {}
        out.append({"name": r["ValidationName"], "object": (r.get("EntityDefinition") or {}).get("QualifiedApiName"),
                    "error_message": r["ErrorMessage"], "formula": m.get("errorConditionFormula"),
                    "error_field": m.get("errorDisplayField")})
        if record_object:
            out[-1]["same_object_as_record"] = out[-1]["object"] == record_object
    return {"active_rules_checked": len(rows), "matches": out,
            "note": None if out else "No active rule has this message: a managed package, a trigger's addError, or a "
                                     "rule changed since the error."}


USER_FAILURE_LIMIT = 500
PLACEHOLDER_CODES = ("USER_REPORTED", "FLOW_UNHANDLED_FAULT", "UNCLASSIFIED")


def resolve_user(org, who):
    """--user: an Id, a username, an email or a full name. Returns exactly one user, or the candidates. A name can
    belong to several users: the single active one wins; otherwise nothing is guessed."""
    who = (who or "").strip()
    cols = "SELECT Id, Name, Username, IsActive FROM User WHERE "
    if safe_id(who, "005"):
        r, how = sf_query(org, cols + "Id = '%s'" % who), "Id"
    elif "@" in who:
        r, how = sf_query(org, cols + "Username = '%s' LIMIT 20" % q(who)), "Username"
        if not r:
            r, how = sf_query(org, cols + "Email = '%s' LIMIT 20" % q(who)), "Email"
    else:
        r, how = sf_query(org, cols + "Name = '%s' LIMIT 20" % q(who)), "Name"
    active = [u for u in r if u.get("IsActive")]
    one = r if len(r) == 1 else active if len(active) == 1 else []
    if one:
        return {"id": one[0]["Id"], "name": one[0]["Name"], "matched_on": how,
                "note": None if len(r) == 1 else "%d users have this %s; the only active one was taken." % (len(r), how)}
    return {"resolved": False, "query": who, "matched_on": how,
            "candidates": [{"id": u["Id"], "name": u["Name"], "username": u["Username"], "active": u["IsActive"]}
                           for u in r],
            "note": ("No user has this %s. Check the spelling, or pass the user's Id or username." % how if not r else
                     "%d users match: re-run with the right user's Id or username." % len(r))}


def _norm_msg(s):
    return " ".join((s or "").lower().split()).rstrip(". ")


def _msg_match(wants, msg):
    """True / False when both sides have a message; None when either side has none."""
    m = _norm_msg(msg)
    wants = [w for w in (_norm_msg(x) for x in wants or []) if len(w) >= 8]
    if not wants or len(m) < 8:
        return None
    return any(w in m or m in w for w in wants)


def check_user_failures(org, uid, t, minutes, messages=None, code=None, record_object_label=None, screen_fault=False,
                        user_text=None):
    """For a user's report: the FlowInterview errors around the reported time (by that user, if known), resolved to
    flow API names through FlowVersionView. Picks one failure only when the user is known and the failure agrees
    with what the user reported (message, code, object). `messages` are the message texts taken from the report: a
    failure with another message is out. `user_text` is the user's own words: containing a failure's message counts
    for it, not containing it counts against nothing."""
    lo, hi = t - dt.timedelta(minutes=minutes), t + dt.timedelta(minutes=minutes)
    where = "InterviewStatus = 'Error' AND CreatedDate >= %s AND CreatedDate <= %s" % (iso(lo), iso(hi))
    if uid:
        where += " AND CreatedById = '%s'" % uid
    r = sf_query(org, "SELECT FlowVersionViewId, InterviewLabel, CurrentElement, CreatedDate, CreatedById, "
                      "CreatedBy.Name, Error FROM FlowInterview WHERE %s ORDER BY CreatedDate DESC LIMIT %d"
                 % (where, USER_FAILURE_LIMIT))
    truncated = len(r) >= USER_FAILURE_LIMIT
    r = list(reversed(r))  # oldest first
    out = {"window_utc": [iso(lo), iso(hi)], "user_id": uid or "any user", "failures": [],
           "caveat": "Found by user and time, not by record: FlowInterview does not store the record Id. Confirm "
                     "the record with the user, or from the interview label if the flow puts the record in it."}
    if truncated:
        out["truncated"] = ("More than %d flow errors in the window: only the latest %d were read. Narrow "
                            "--report-window-min." % (USER_FAILURE_LIMIT, USER_FAILURE_LIMIT))
    if not r:
        out["note"] = ("No flow error in this window%s. The failure may be Apex (not in FlowInterview), a validation "
                       "rule on a direct edit (no flow involved), an access problem, older than about 2 weeks, or at "
                       "another time." % (" for this user" if uid else ""))
        return out
    vids = sorted({x["FlowVersionViewId"] for x in r if safe_id(x.get("FlowVersionViewId"))})
    versions = {v["DurableId"][:15]: v for v in sf_query(
        org, "SELECT DurableId, FlowDefinitionViewId, Label, VersionNumber FROM FlowVersionView WHERE DurableId IN (%s)"
        % ",".join("'%s'" % v for v in vids))} if vids else {}
    dids = sorted({v["FlowDefinitionViewId"] for v in versions.values() if safe_id(v.get("FlowDefinitionViewId"))})
    defs = {d["DurableId"][:15]: d for d in sf_query(
        org, "SELECT DurableId, ApiName, ProcessType, TriggerObjectOrEventLabel FROM FlowDefinitionView "
             "WHERE DurableId IN (%s)" % ",".join("'%s'" % d for d in dids))} if dids else {}
    want_code = code if code and code not in PLACEHOLDER_CODES else None
    groups = OrderedDict()
    for x in r:
        v = versions.get((x.get("FlowVersionViewId") or "")[:15]) or {}
        d = defs.get((v.get("FlowDefinitionViewId") or "")[:15]) or {}
        c, msg = parse_error_email.find_exception(x.get("Error") or "")
        key = (d.get("ApiName"), x.get("CurrentElement"), c)
        g = groups.setdefault(key, {"flow_api_name": key[0], "flow_label": v.get("Label"),
                                    "flow_version": v.get("VersionNumber"), "process_type": d.get("ProcessType"),
                                    "trigger_object": d.get("TriggerObjectOrEventLabel"), "element": key[1],
                                    "code": c, "message": msg, "users": Counter(), "_rows": []})
        if not g["message"] and msg:
            g["message"] = msg
        g["users"][(x.get("CreatedBy") or {}).get("Name")] += 1
        g["_rows"].append({"label": x["InterviewLabel"], "element": x["CurrentElement"], "created": x["CreatedDate"],
                           "user_id": x.get("CreatedById"), "user": (x.get("CreatedBy") or {}).get("Name"),
                           "code": c})
    out["failures"] = fails = list(groups.values())
    for g in fails:
        g.update(count=len(g["_rows"]), first=g["_rows"][0]["created"], last=g["_rows"][-1]["created"],
                 users=dict(g["users"]))
        mm = _msg_match(messages, g["message"])
        if mm is not True and user_text and _msg_match([g["message"]], user_text):
            mm = True  # the user's own words quote the failure's message
        g["match"] = {
            "message": mm,
            "code": (g["code"].startswith(want_code) or want_code in (g["message"] or ""))
            if want_code and g["code"] else None,
            "object": (g["trigger_object"] == record_object_label)
            if record_object_label and g["trigger_object"] else None}
        if not g["flow_api_name"]:
            g["note"] = ("Flow version not resolved: it may be deleted. Find the flow in Setup from the interview "
                         "label %r." % g["_rows"][0].get("label"))
    # A failure that contradicts the report (another message or code) is out.
    elig = [g for g in fails if g["match"]["message"] is not False and g["match"]["code"] is not False
            and g["flow_api_name"]]
    basis = None
    positive = [g for g in elig if g["match"]["message"] or g["match"]["code"]]
    screens = [g for g in elig if g.get("process_type") == "Flow"]
    if len(positive) == 1:
        pick = positive[0]
        basis = "the %s matches what the user reported" % (
            "message" if pick["match"]["message"] else "error code")
    elif not positive and screen_fault and len(screens) == 1:
        pick, basis = screens[0], "the only screen-flow failure of this user in the window"
    elif not positive and len(fails) == 1 and len(elig) == 1 and elig[0]["match"]["object"] is not False:
        pick, basis = elig[0], "the only flow failure of this user in the window"
    else:
        pick = None
    if pick and not uid:
        out["note"] = ("A failure fits, but the user is unknown: these are any user's failures. Re-run with --user "
                       "before trusting it.")
        out["candidate"] = fails.index(pick)
    elif pick and truncated:
        out["note"] = "Not picked: the window was truncated. Narrow --report-window-min."
        out["candidate"] = fails.index(pick)
    elif pick:
        out["picked"], out["pick_basis"] = fails.index(pick), basis
        if pick["match"]["object"] is False:
            out["pick_caveat"] = ("This flow runs on %s, not on the record's object (%s): the user's save started "
                                  "automation that wrote a %s record." % (pick["trigger_object"], record_object_label,
                                                                          pick["trigger_object"]))
    elif not elig and any(not g["flow_api_name"] for g in fails):
        out["note"] = ("Not picked: a failure's flow version could not be resolved (see its note). Identify the flow "
                       "from the interview label, then re-run with --flow-api.")
    elif not elig:
        out["note"] = ("None of the %d flow failure(s) in the window matches what the user reported (message or "
                       "code): the error may be a validation rule on a direct edit, Apex, an access problem, or at "
                       "another time. Ask the user for the exact message." % len(fails))
    elif len(fails) > 1:
        out["note"] = ("%d different flow failures in the window, and the report does not single one out: ask the "
                       "user which one they saw (the exact message, or the time), then re-run with a narrower "
                       "--time-utc / --report-window-min." % len(fails))
    else:
        out["note"] = ("One flow failure in the window, but it runs on another object than the user's record and "
                       "nothing in the report confirms it. Ask the user for the exact message.")
    return out


def check_user_access(org, uid, obj, rid):
    """For an access error: what the user's profile and permission sets grant on the object, and their access to
    the record. Your own describe runs as you, not as them."""
    out = {}
    asg = sf_query(org, "SELECT PermissionSet.Label, PermissionSet.IsOwnedByProfile, PermissionSet.HasActivationRequired, "
                        "PermissionSetGroup.MasterLabel, PermissionSetGroup.Status FROM PermissionSetAssignment "
                        "WHERE AssigneeId = '%s'" % uid)
    flags = []
    for x in asg:
        ps, psg = x.get("PermissionSet") or {}, x.get("PermissionSetGroup") or {}
        if ps.get("HasActivationRequired"):
            flags.append("Permission set %r needs session activation: it grants nothing until the user activates it."
                         % ps.get("Label"))
        if psg.get("Status") and psg["Status"] != "Updated":
            flags.append("Permission set group %r has status %s: its permissions may not be recalculated yet."
                         % (psg.get("MasterLabel"), psg["Status"]))
    if flags:
        out["assignment_flags"] = flags
    if obj:
        r = sf_query(org, "SELECT Parent.Label, Parent.IsOwnedByProfile, Parent.Profile.Name, PermissionsRead, "
                          "PermissionsCreate, PermissionsEdit, PermissionsDelete, PermissionsViewAllRecords, "
                          "PermissionsModifyAllRecords FROM ObjectPermissions WHERE SobjectType = '%s' AND ParentId IN "
                          "(SELECT PermissionSetId FROM PermissionSetAssignment WHERE AssigneeId = '%s')" % (obj, uid))
        if not r and not sf_query(org, "SELECT Id FROM ObjectPermissions WHERE SobjectType = '%s' LIMIT 1" % obj):
            out["object_permissions"] = (
                "No ObjectPermissions rows exist for %s in this org: its access is not set per object (for example "
                "Task, Event, opportunity products or User follow the parent record or other settings)." % obj)
        else:
            grants = {}
            for x in r:
                par = x.get("Parent") or {}
                src = "profile %s" % ((par.get("Profile") or {}).get("Name") or "?") if par.get("IsOwnedByProfile") \
                    else par.get("Label")
                for perm in ("Read", "Create", "Edit", "Delete", "ViewAllRecords", "ModifyAllRecords"):
                    if x.get("Permissions" + perm):
                        grants.setdefault(perm, []).append(src)
            out["object_permissions"] = {perm: grants.get(perm) or "NOT GRANTED" for perm in
                                         ("Read", "Create", "Edit", "Delete", "ViewAllRecords", "ModifyAllRecords")}
        u = sf_query(org, "SELECT UserType FROM User WHERE Id = '%s'" % uid)
        utype = u[0].get("UserType") if u else None
        sm = sf_query(org, "SELECT InternalSharingModel, ExternalSharingModel FROM EntityDefinition "
                           "WHERE QualifiedApiName = '%s'" % obj)
        if sm:
            out["org_wide_default"] = sm[0]["InternalSharingModel"]
            if utype and utype != "Standard":
                out["org_wide_default_external"] = sm[0].get("ExternalSharingModel")
                out["user_type"] = utype
    if rid:
        r = sf_query(org, "SELECT RecordId, HasReadAccess, HasEditAccess, HasDeleteAccess, MaxAccessLevel FROM "
                          "UserRecordAccess WHERE UserId = '%s' AND RecordId = '%s'" % (uid, rid))
        out["record_access"] = {k: v for k, v in (r[0] if r else {}).items() if k != "attributes"} or "no row"
    out["note"] = ("Object permissions come from the profile and permission sets (including permission set groups). "
                   "Record access adds the sharing model, role hierarchy, sharing rules and teams. Field-level security "
                   "is not covered here: check FieldPermissions for the field the user named.")
    return out


def check_apex_triggers(org, objects):
    """Active Apex triggers on the trigger object and on the object the failing element writes."""
    objs = sorted({o for o in objects if o and re.fullmatch(r"\w+", o)})
    if not objs:
        return None
    # For a custom object, TableEnumOrId holds the object's Id (01I...), not its name.
    keys = {o: o for o in objs}  # TableEnumOrId -> object; custom objects keyed by their 15-character Id
    custom = [o for o in objs if o.endswith("__c")]
    if custom:
        for d in sf_query(org, "SELECT DurableId, QualifiedApiName FROM EntityDefinition WHERE QualifiedApiName IN (%s)"
                          % ",".join("'%s'" % o for o in custom)):
            keys[d["DurableId"][:15]] = d["QualifiedApiName"]
    r = sf_query(org, "SELECT Name, NamespacePrefix, TableEnumOrId, UsageBeforeInsert, UsageAfterInsert, "
                      "UsageBeforeUpdate, UsageAfterUpdate FROM ApexTrigger WHERE Status = 'Active' AND TableEnumOrId IN (%s)"
                      % ",".join("'%s'" % k for k in keys), tooling=True)
    events = ("BeforeInsert", "AfterInsert", "BeforeUpdate", "AfterUpdate")
    return {o: ["%s%s [%s]" % (x["NamespacePrefix"] + "." if x.get("NamespacePrefix") else "", x["Name"],
                               ", ".join(ev for ev in events if x.get("Usage" + ev)))
                for x in r if (keys.get(x["TableEnumOrId"]) or keys.get(x["TableEnumOrId"][:15])) == o] for o in objs}


def check_apex(org, stack):
    """Apex classes and triggers named in the stack: version facts plus the code around each failing line."""
    seen, out = [], []
    for frame in stack[:6]:
        m = re.match(r"(Class|Trigger)\.([\w.<>]+): line (\d+), column (\d+)", frame)
        if not m:
            continue
        kind, parts, line = m.group(1), m.group(2).split("."), int(m.group(3))
        # Trigger.<Name> | Trigger.<ns>.<Name>
        # Class.<Name>.<method> | Class.<Name>.<Inner>.<method> | Class.<ns>.<Name>.<method> | ... .<init>
        if kind == "Trigger":
            ns, name = (parts[0], parts[1]) if len(parts) > 1 else (None, parts[0])
        else:
            ns, name = None, parts[0]
            if len(parts) >= 3:
                # Three or more parts: <ns>.<Class>.<method> or <Class>.<Inner>.<method>. Try the namespace
                # reading first; the query below falls back to the outer class.
                ns, name = parts[0], parts[1]
        if (kind, ns, name) in seen:
            out.append({"frame": frame, "see": name})
            continue
        seen.append((kind, ns, name))
        obj = "ApexTrigger" if kind == "Trigger" else "ApexClass"
        extra = ", TableEnumOrId" if kind == "Trigger" else ""
        where = "Name = '%s' AND NamespacePrefix %s" % (q(name), "= '%s'" % q(ns) if ns else "= null")
        sel = ("SELECT Id, Name, NamespacePrefix, ApiVersion, Status, LastModifiedDate, LastModifiedBy.Name, Body%s "
               "FROM %s WHERE " % (extra, obj))
        r = sf_query(org, sel + where)
        if not r and ns and kind == "Class":  # not a namespace: an inner class of a local outer class
            ns, name = None, parts[0]
            r = sf_query(org, sel + "Name = '%s' AND NamespacePrefix = null" % q(name))
        if not r:
            out.append({"frame": frame, "found": False})
            continue
        x = r[0]
        body = x.get("Body") or ""
        lines = body.splitlines()
        hidden = body.strip() in ("(hidden)", "")
        excerpt = None if hidden else "\n".join("%s%4d  %s" % (">" if i + 1 == line else " ", i + 1, lines[i])
                                                for i in range(max(0, line - 6), min(len(lines), line + 3)))
        out.append({"frame": frame, "type": obj, "name": name, "namespace": ns, "api_version": x.get("ApiVersion"),
                    "status": x.get("Status"), "last_modified": x.get("LastModifiedDate"),
                    "last_modified_by": (x.get("LastModifiedBy") or {}).get("Name"),
                    "trigger_object": x.get("TableEnumOrId"), "code_excerpt": excerpt,
                    "note": "Managed package code: body hidden; the fix belongs to the vendor or to your data." if hidden else None})
    return out


HISTORY_LIMIT = 2000


def check_history(org, label_prefix, element, code, dated_labels=True):
    """FlowInterview error rows. Caveats: one row per failed TRANSACTION, not per interview (a bulk email with
    2 interviews can leave 1 row), and rows are kept only for a limited time (about 2 weeks in practice).
    `Error` can be selected but not filtered on, so the code split happens here."""
    base = ("SELECT InterviewLabel, CurrentElement, CreatedDate, CreatedById, CreatedBy.Name, Error FROM FlowInterview "
            "WHERE InterviewStatus = 'Error' AND ")
    # Newest first with a cap (the CLI returns at most 10,000 rows), then back to time order.
    tail = " ORDER BY CreatedDate DESC LIMIT %d" % HISTORY_LIMIT
    r, matched_by = [], None
    if label_prefix and len(label_prefix) >= 4:  # a 1-3 character prefix matches unrelated flows
        # "_" is a LIKE wildcard that also matches itself, and escaping it isn't supported on every object:
        # leave it, and filter exactly below.
        r = sf_query(org, base + "InterviewLabel LIKE '%s%%'" % q(label_prefix.replace("%", "")) + tail)
        # LIKE is case-insensitive and also matches longer labels ("Opp Update" matches "Opp Update Account ...").
        # With the default label template "<label> {!$Flow.CurrentDateTime}", the prefix is followed by a date.
        pat = re.compile(re.escape(label_prefix) + (r"\s+\d" if dated_labels else ""))
        r = [x for x in r if pat.match(x.get("InterviewLabel") or "")]
        matched_by = "interview label prefix"
    if not r and element:
        # The interview label template can differ from the flow label, so fall back to the element name.
        r = sf_query(org, base + "CurrentElement = '%s'" % q(element) + tail)
        matched_by = "element name (check interview_labels: another flow may use the same element name)"
    if not matched_by:
        return None
    truncated = len(r) >= HISTORY_LIMIT
    r.reverse()
    for x in r:
        # The parser's own code extraction, so a pasted error and its FlowInterview row get the same code.
        x["_code"] = (parse_error_email.find_exception(x.get("Error") or "") or (None,))[0] or "UNKNOWN"
    same_el = [x for x in r if not element or x["CurrentElement"] == element]
    same = [x for x in same_el if not code or x["_code"] == code]
    return {"all_errors_for_flow": len(r), "same_element": len(same_el), "same_signature": len(same),
            "codes_on_same_element": dict(Counter(x["_code"] for x in same_el)),
            "first": same[0]["CreatedDate"] if same else None, "last": same[-1]["CreatedDate"] if same else None,
            "by_day": dict(Counter(x["CreatedDate"][:10] for x in same)),
            "users": dict(Counter((x.get("CreatedBy") or {}).get("Name") for x in same)),
            "other_elements": dict(Counter(x["CurrentElement"] for x in r if x not in same_el)),
            "matched_by": matched_by,
            "interview_labels": sorted({re.sub(r"\s+\d{1,2}[/.]\d{1,2}[/.]\d{2,4}.*$", "", x["InterviewLabel"] or "")
                                        for x in r})[:5],
            "_rows": [{"label": x["InterviewLabel"], "element": x["CurrentElement"], "code": x["_code"],
                       "created": x["CreatedDate"], "user_id": x.get("CreatedById"),
                       "user": (x.get("CreatedBy") or {}).get("Name"), "error": (x.get("Error") or "")[:400]}
                      for x in same],
            "truncated": truncated or None,
            "caveat": "A lower bound: one row per failed transaction, and old rows are purged (about 2 weeks)."
                      + (" Only the newest %d rows were read." % HISTORY_LIMIT if truncated else "")}


def check_since_last_failure(org, obj, uid, last_failure, record_trigger_type):
    """Has the failing path run since the last failure? Separates 'fixed' from 'quiet' (nobody did the thing)."""
    ts = iso(parse_time(last_failure))
    field = "CreatedDate" if record_trigger_type == "Create" else "LastModifiedDate"
    by = "CreatedById" if field == "CreatedDate" else "LastModifiedById"
    out = {"since": ts, "counted_by": field}
    out["records_by_anyone"] = sf_query(org, "SELECT COUNT(Id) n FROM %s WHERE %s > %s" % (obj, field, ts))[0]["n"]
    if uid:
        out["records_by_running_user"] = sf_query(
            org, "SELECT COUNT(Id) n FROM %s WHERE %s = '%s' AND %s > %s" % (obj, by, uid, field, ts))[0]["n"]
    out["hint"] = ("These count every record created or modified on the object since the last failure. The flow's "
                   "entry conditions are NOT applied, so they are an upper bound on runs of the failing path. 0 records "
                   "= quiet, NOT fixed. Many records = the path may have run: before calling it fixed, count the "
                   "records that met the entry conditions (flow.entry).")
    return out


def check_named_record(org, rid):
    obj, _ = object_for_prefix(org, rid[:3])
    out = {"id": rid, "object": obj}
    if not obj:
        return out
    nf = NAME_FIELD.get(obj, "Name")
    r = safe(lambda: sf_query(org, "SELECT %s FROM %s WHERE Id = '%s'" % (nf, obj, rid)), out, "name_error")
    if r:
        out["name"] = r[0].get(nf)
    elif r == []:
        out["exists"] = False
    for child, fk in CHILD_COUNTS.get(obj, []):
        rr = safe(lambda: sf_query(org, "SELECT COUNT(Id) n FROM %s WHERE %s = '%s'" % (child, fk, rid)),
                  out, child + "_error")
        if rr:
            n = rr[0].get("n", rr[0].get("expr0"))
            out[child + "_count"] = n
            if n and n > SKEW_THRESHOLD:
                out["data_skew"] = "%s children > %s: lock contention is likely under concurrency" % (child, SKEW_THRESHOLD)
    return out


def check_same_weakness(org, obj_label, obj, this_api):
    """Other ACTIVE after-save flows on the same object with the DML weaknesses that most often turn a flow
    error into a lost save: updating $Record after save, and DML without a fault path. Name-based twins miss these."""
    defs = sf_query(org, "SELECT ApiName, ActiveVersionId, LastModifiedBy FROM FlowDefinitionView WHERE IsActive = true "
                         "AND TriggerType = 'RecordAfterSave' AND TriggerObjectOrEventLabel = '%s'" % q(obj_label))
    defs = [d for d in defs if d["ApiName"] != this_api and d.get("ActiveVersionId")]

    def one(d):
        r = sf_query(org, "SELECT Metadata FROM Flow WHERE Id = '%s'" % d["ActiveVersionId"], tooling=True)
        s = scan_flow_dml(r[0]["Metadata"] or {}, obj) if r else {}
        return dict(flow=d["ApiName"], last_modified_by=d.get("LastModifiedBy"), **s)

    with ThreadPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(one, defs))
    return [x for x in res if x.get("self_update_no_fault") or x.get("dml_no_fault")]


def check_error_email_recipient(org, name):
    """By default, flow error emails go to the user who last modified the flow (Process Automation Settings).
    An inactive last modifier means the flow's errors email nobody."""
    if not name:
        return None
    r = sf_query(org, "SELECT Name, IsActive FROM User WHERE Name = '%s'" % q(name))
    active = any(x["IsActive"] for x in r) if r else None
    return {"last_modified_by": name, "active": active,
            "note": None if active else "Inactive or unknown last modifier: with default settings this flow's error "
                                        "emails reach no one. Fix: Setup > Process Automation Settings > send flow "
                                        "error emails to Apex Exception Email Recipients."}


def check_event_series(org, uid, t, minutes):
    """Event errors: the running user's Event inserts/deletes in the window, with recurrence flags."""
    lo, hi = iso(t - dt.timedelta(minutes=minutes)), iso(t + dt.timedelta(minutes=minutes))
    r = sf_query(org, "SELECT Subject, IsRecurrence2, IsRecurrence2Exception, IsChild, IsDeleted, CreatedDate FROM Event "
                      "WHERE CreatedById = '%s' AND CreatedDate >= %s AND CreatedDate <= %s ORDER BY CreatedDate "
                      "LIMIT 2000" % (uid, lo, hi), all_rows=True)
    return {"window": "%s -> %s" % (lo, hi), "events_created": len(r),
            "deleted_since": sum(bool(x["IsDeleted"]) for x in r),
            "recurring_occurrences": sum(bool(x["IsRecurrence2"]) and not x["IsChild"] for x in r),
            "recurrence_exceptions": sum(bool(x["IsRecurrence2Exception"]) for x in r),
            "invitee_children": sum(bool(x["IsChild"]) for x in r),
            "by_minute": dict(Counter(x["CreatedDate"][:16] for x in r)),
            "top_subjects": Counter(x["Subject"] for x in r).most_common(3),
            "hint": "Many inserts + deletes of one recurring subject within minutes = a series edit or split. "
                    "Calendar sync (for example Einstein Activity Capture) writes as the user: check logins."}


def check_object_flows(org, obj_label, this_api):
    r = sf_query(org, "SELECT ApiName, TriggerType, RecordTriggerType, TriggerOrder FROM FlowDefinitionView "
                      "WHERE IsActive = true AND TriggerObjectOrEventLabel = '%s'" % q(obj_label))
    return ["%s [%s/%s, order %s]" % (x["ApiName"], x["TriggerType"], x["RecordTriggerType"], x.get("TriggerOrder"))
            for x in r if x["ApiName"] != this_api]


def check_twins(org, api):
    """Flows on other objects that share this flow's name after the first token (copies across objects)."""
    if not api or "_" not in api or not NAME_RE.fullmatch(api):
        return []
    rest = api.split("_", 1)[1]
    r = sf_query(org, "SELECT ApiName, IsActive FROM FlowDefinitionView WHERE ApiName LIKE '%%%s'" % q(rest))
    return ["%s (%s)" % (x["ApiName"], "active" if x["IsActive"] else "inactive") for x in r
            if x["ApiName"] != api and x["ApiName"].endswith("_" + rest)]


# ---------- orchestration ----------

def build_input(a):
    if a.flow_api:
        return {"kind": "flow", "flow_api_name": a.flow_api, "flow_label": a.label, "error_element": a.element,
                "exception_code": a.code, "running_user_id": a.user_id, "received_utc": a.time_utc,
                "trigger_record_id": a.record_id, "trigger_object": a.object,
                "signature": "%s|%s|%s" % (a.flow_api, a.element or "?", a.code or "?")}
    if not a.parsed:
        return None
    if a.parsed == "-":
        return json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    with open(a.parsed, encoding="utf-8-sig") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parsed", nargs="?", help="JSON file from parse_error_email.py (or - for stdin)")
    ap.add_argument("--target-org", "-o", "--org", dest="org", help="sf org alias or username (default: sf default org)")
    ap.add_argument("--allow-org-mismatch", action="store_true")
    ap.add_argument("--window-min", type=int, default=10)
    ap.add_argument("--login-hours", type=int, default=2)
    m = ap.add_argument_group("errors with no pasted text (for example from a FlowInterview row)")
    m.add_argument("--flow-api")
    m.add_argument("--label", help="flow label or interview label prefix")
    m.add_argument("--element")
    m.add_argument("--code")
    m.add_argument("--object", help="trigger object API name")
    m.add_argument("--user-id")
    m.add_argument("--user", help="the user: Id, username or full name (for a user's report)")
    m.add_argument("--report-window-min", type=int, default=60,
                   help="for a user's report: search their flow errors this many minutes around --time-utc")
    m.add_argument("--time-utc", help="time of the failure, ISO (FlowInterview.CreatedDate)")
    m.add_argument("--record-id", help="trigger record Id. Not the parent Id named in a lock or duplicate error")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # names and messages can be non-Latin; Windows defaults to cp1252
    p = build_input(a)
    if p is None:
        ap.error("give a parsed JSON file, or --flow-api with the options above")
    if isinstance(p, list) or "groups" in p:
        sys.exit("Pass the JSON of one signature (parse_error_email.py FILE), not a list.")
    if a.user and not a.user_id and safe_id(a.user, "005"):
        a.user_id, a.user = a.user, None
    if a.parsed:  # facts the paste lacks (an Apex email has no time) can be supplied by the caller
        for key, val in (("received_utc", a.time_utc), ("running_user_id", a.user_id),
                         ("trigger_record_id", a.record_id), ("trigger_object", a.object)):
            if val:
                p[key] = val

    org = a.org or default_org()
    if not org:
        sys.exit("No org: pass --target-org <alias> (see `sf org list`).")
    errors = {}
    ev = {"signature": p.get("signature"), "kind": p.get("kind")}

    # ---- phase 0: which org are we in? Wrong org = every verdict wrong. ----
    org_info = safe(lambda: check_org(org), errors, "org")
    if not org_info:
        print(json.dumps({"error": "Cannot query the org '%s'. Is the sf login valid? (`sf org display --target-org %s`)"
                                   % (org, org), "check_errors": errors}, indent=2))
        sys.exit(2)
    ev["org"] = org_info
    pasted_org = (p.get("org_id") or "")[:15]
    if pasted_org and pasted_org != org_info["id"][:15]:
        ev["org_check"] = "MISMATCH: the error came from org %s (%s), but --target-org %s is %s (%s)." % (
            pasted_org, p.get("org") or "?", org, org_info["id"][:15], org_info["name"])
        if not a.allow_org_mismatch:
            ev["stop"] = "Evidence not collected. Re-run with the alias of the org that sent the error."
            print(json.dumps(ev, indent=2, ensure_ascii=False))
            sys.exit(3)
    elif pasted_org:
        ev["org_check"] = "ok: the pasted org Id matches the target org"
    else:
        ev["org_check"] = ("The paste names no org Id. Confirm with the user that %s (%s, %s) is where the error "
                           "happened." % (org, org_info["name"], "sandbox" if org_info["is_sandbox"] else "production"))

    ev["registry"] = registry.lookup(p.get("signature") or "")

    # ---- phase 0b: a user's report names no flow: find their failure from who and when ----
    report_rows = []
    screen_fault = p.get("kind") == "ui_message" and not p.get("flow_label")
    is_report = p.get("kind") == "user_report" or screen_fault
    user_unresolved = False
    if a.user:
        found = safe(lambda: resolve_user(org, a.user), errors, "user_lookup")
        if found and found.get("id"):
            p["running_user_id"] = found["id"]
            if found.get("note"):
                ev["user_lookup"] = found
        else:
            user_unresolved = True
            ev["user_lookup"] = found or ("The user lookup failed: see check_errors.user_lookup. No failure search "
                                          "was run.")
    if is_report:
        uid0 = safe_id(p.get("running_user_id"), "005")
        t0 = safe(lambda: parse_time(a.time_utc), errors, "time") if a.time_utc else None
        if t0 and not user_unresolved:
            rid0 = safe_id(p.get("trigger_record_id"))
            rec_label = None
            if rid0 or p.get("trigger_object"):
                rec_label = (safe(lambda: resolve_object(org, p.get("trigger_object"), rid0), errors,
                                  "record_object") or (None, None))[1]
            # The parser falls back to the user's whole text as error_message when nothing is quoted: those are
            # the user's words, not Salesforce's message, so they may count for a failure but never against one.
            own_words = " ".join((p.get("user_text") or "").split())[:300]
            wants = [w for w in [p.get("error_message")] + (p.get("message_candidates") or [])
                     if w and " ".join(w.split()) != own_words]
            uf = safe(lambda: check_user_failures(
                org, uid0, t0, a.report_window_min, wants, p.get("exception_code"), rec_label, screen_fault,
                p.get("user_text")), errors, "user_failures")
            if uf:
                if uf.get("picked") is not None:
                    g = uf["failures"][uf["picked"]]
                    report_rows = g["_rows"]
                    p.update(flow_api_name=g["flow_api_name"], flow_label=g["flow_label"], error_element=g["element"],
                             flow_version=str(g["flow_version"]) if g.get("flow_version") else None)
                    if g.get("code") and g["code"] != "UNCLASSIFIED":
                        # The org's record of the failure beats the user's retelling (kept in user_text).
                        p["exception_code"] = g["code"]
                        if g.get("message"):
                            p["error_message"] = g["message"]
                for g in uf["failures"]:
                    g.pop("_rows", None)
                ev["user_failures"] = uf
        todo = [x for x, ok in (("the user (--user: Id, username or full name)", uid0 and not user_unresolved),
                                ("roughly when (--time-utc)", t0 or p.get("access_issue")),
                                ("the record (--record-id, or its URL in the paste)", p.get("trigger_record_id")))
                if not ok]
        if todo:
            ev["user_report_todo"] = "Ask the user for: " + "; ".join(todo) + "."

    # ---- phase 1: identity of the flow / code, the object and the user ----
    if p.get("kind") in ("fault_alert", "ui_message") and not p.get("flow_api_name") and p.get("flow_label"):
        res = safe(lambda: resolve_flow_api(org, p["flow_label"]), errors, "resolve_flow") or {}
        ev["flow_resolution"] = res
        p["flow_api_name"] = res.get("flow_api_name")
    rid = safe_id(p.get("trigger_record_id"))
    uid = safe_id(p.get("running_user_id"), "005")
    pasted_element = p.get("error_element")
    with ThreadPoolExecutor(max_workers=4) as ex:
        obj_hint = p.get("trigger_object") or p.get("trigger_object_label")
        f_obj = ex.submit(safe, (lambda: resolve_object(org, obj_hint, rid)) if (obj_hint or rid) else (lambda: None),
                          errors, "object")
        f_user = ex.submit(safe, (lambda: check_user(org, uid=uid)) if uid else
                           (lambda: check_user(org, name=p["running_user_name"])) if p.get("running_user_name") else
                           (lambda: None), errors, "user")
        f_flow = ex.submit(safe, (lambda: check_flow(org, p["flow_api_name"], p.get("error_element"),
                                                      p.get("element_type_hint"), bool(p.get("fault_handled"))))
                           if p.get("flow_api_name") else (lambda: None), errors, "flow")
        f_apex = ex.submit(safe, (lambda: check_apex(org, p.get("stack") or [])) if p.get("kind") == "apex" else
                           (lambda: None), errors, "apex")
        obj, obj_label = f_obj.result() or (None, None)
        user, flow, apex = f_user.result(), f_flow.result() or {}, f_apex.result()
    if flow:
        ev["flow"] = flow
        obj = obj or flow.get("object")
    # A UI message or fault alert names no element: the metadata guess is checked against FlowInterview below.
    element_guess = (flow.get("failing_element") or {}).get("name") if not pasted_element else None
    if apex is not None:
        ev["apex"] = apex
        trig_obj = next((x.get("trigger_object") for x in apex if x.get("trigger_object")), None)
        if not trig_obj and not obj and p.get("apex_trigger") and NAME_RE.fullmatch(p["apex_trigger"]):
            # The on-screen trigger message names the trigger but no record: the trigger knows its object.
            r = safe(lambda: sf_query(org, "SELECT TableEnumOrId FROM ApexTrigger WHERE Name = '%s'" % p["apex_trigger"]),
                     errors, "trigger_object") or []
            trig_obj = r[0]["TableEnumOrId"] if len(r) == 1 else None
        if trig_obj and trig_obj.startswith("01I"):  # a custom object's Id
            r = safe(lambda: sf_query(org, "SELECT QualifiedApiName FROM EntityDefinition WHERE DurableId = '%s'"
                                           % trig_obj[:15]), errors, "trigger_object") or []
            trig_obj = r[0]["QualifiedApiName"] if r else None
        if trig_obj and not obj:
            obj = trig_obj
    if obj and not obj_label:
        res = safe(lambda: object_by_name(org, obj), errors, "object_label")
        if res and res[0]:
            obj, obj_label = res
    if user and user.get("id") and not uid:
        uid = user["id"]
    ev["trigger_object"] = obj
    ev["running_user"] = user

    # ---- phase 1b: failure history (also fills in user and time for messages that lack them) ----
    hist = None
    if p.get("flow_api_name") or p.get("flow_label"):
        template = flow.get("interview_label_template")
        prefix = interview_prefix(template, p.get("flow_label") or flow.get("label"))
        dated = not template or "{!" not in template or template.split("{!", 1)[1].startswith("$Flow.CurrentDateTime")
        hist_of = lambda el: check_history(org, prefix, el, p.get("exception_code"), dated)  # noqa: E731
        hist = safe(lambda: hist_of(pasted_element), errors, "history")
        rows = (hist or {}).get("_rows") or []
        if not pasted_element:
            # FlowInterview.CurrentElement is the evidence; the metadata guess ("the only update without a fault
            # path") is only a guess.
            els = sorted({x["element"] for x in rows if x.get("element")})
            el = els[0] if len(els) == 1 else element_guess
            if len(els) > 1:
                ev["element_note"] = "FlowInterview shows several failing elements for this code: %s." % ", ".join(els)
            if el and element_guess and el != element_guess:
                ev["element_note"] = ("FlowInterview says %s failed; the metadata guess was %s. Using %s."
                                      % (el, element_guess, el))
            if el:
                p["error_element"] = ev["resolved_element"] = el
                if flow and (flow.get("failing_element") or {}).get("name") != el:
                    again = safe(lambda: check_flow(org, p["flow_api_name"], el), errors, "flow_recheck")
                    if again:
                        flow["failing_element"] = dict(again.get("failing_element") or {},
                                                       resolved_from="FlowInterview.CurrentElement")
                        flow.pop("failing_element_candidates", None)
                if rows:
                    hist = safe(lambda: hist_of(el), errors, "history") or hist
        ev["failure_history"] = hist
    rows = (hist or {}).pop("_rows", []) if hist else []
    # The pasted interviews' own FlowInterview rows (exact label match) give the failure time to the second;
    # email times are rounded to the minute (start time) or lag by seconds to minutes (received time).
    labels = {i.get("interview_label") for i in p.get("interviews") or []} - {None}
    matched = [x for x in rows if x["label"] in labels]

    def own_rows(label, user_id):
        """FlowInterview rows of one pasted interview: same label (minute resolution) and same user."""
        return [x for x in rows if label and x["label"] == label
                and (not user_id or (x.get("user_id") or "")[:15] == user_id[:15])]

    first = (p.get("interviews") or [{}])[0]
    own = own_rows(first.get("interview_label") or p.get("interview_label"), uid)
    anchor_kind = None
    time_inferred = False
    if report_rows:
        own = report_rows  # the user's own failures, found from who and when: they beat the reported time
    if own and (not a.time_utc or report_rows):
        p["received_utc"] = own[0]["created"]
        anchor_kind = "precise" if len(own) == 1 else "rows"
        if len(own) > 1:
            ev["time_anchor_note"] = (("The user failed %d times in the window with this flow, element and code: the "
                                       "reported failure is one of them, between %s and %s." if report_rows else
                                       "%d FlowInterview rows share this interview's label and user (labels have "
                                       "minute precision): the failure is one of them, between %s and %s.")
                                      % (len(own), own[0]["created"], own[-1]["created"]))
    if rows and (not uid or not (p.get("received_utc") or p.get("start_time_local"))):
        last = rows[-1]
        ev["inferred_from_flowinterview"] = {"user": last["user"], "user_id": last["user_id"], "time": last["created"],
                                             "note": "The paste had no user or time: taken from the most recent "
                                                     "matching FlowInterview error. Confirm it is the same failure."}
        if not uid and safe_id(last.get("user_id"), "005"):
            uid = last["user_id"]
            ev["running_user"] = user = safe(lambda: check_user(org, uid=uid), errors, "user")
        if not (p.get("received_utc") or p.get("start_time_local")):
            p["received_utc"] = last["created"]
            time_inferred = True
    t, how, kind = safe(lambda: time_anchor(p, (user or {}).get("tz"), (user or {}).get("locale")), errors,
                        "time") or (None, "error", None)
    if anchor_kind == "precise":
        how = ("FlowInterview.CreatedDate of the user's failure, found by user and time (exact to the second)"
               if report_rows else "FlowInterview.CreatedDate of the pasted interview (exact to the second)")
    elif anchor_kind == "rows":
        how = ("FlowInterview.CreatedDate of one of %d failures of this user in the window" % len(own)
               if report_rows else
               "FlowInterview.CreatedDate of one of %d rows with this interview's label and user" % len(own))
    elif a.time_utc:
        anchor_kind, how = "approx", "--time-utc given by the caller"
    elif time_inferred and t:
        # Possibly another user's failure: never treat it as exact.
        anchor_kind, how = "approx", "FlowInterview.CreatedDate of the most recent matching error (inferred)"
    else:
        anchor_kind = kind
    ev["time_anchor_utc"], ev["time_anchor_source"] = (iso(t) if t else None), how
    if not t:
        ev["time_anchor_todo"] = ("No time: the logins, activity and field-history checks were skipped. Ask the user when "
                                  "the error email arrived, and re-run with --time-utc <ISO>.")

    # ---- phase 2: independent checks in parallel ----
    mode = save_mode(p, flow)
    ev["save_mode"] = mode
    jobs = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        if obj and rid:
            jobs["trigger_record"] = ex.submit(safe, lambda: check_record(org, obj, rid, mode), errors, "trigger_record")
            if t:
                jobs["trigger_record_history"] = ex.submit(safe, lambda: check_field_history(org, obj, rid, t),
                                                           errors, "field_history")
            others = [i for i in p.get("trigger_record_ids") or [] if i != p.get("trigger_record_id")]
            if others:
                jobs["other_interview_records"] = ex.submit(safe, lambda: check_other_records(org, obj, others, mode),
                                                            errors, "other_interview_records")
        if uid and t:
            jobs["logins"] = ex.submit(safe, lambda: check_logins(org, uid, t, a.login_hours), errors, "logins")
        if obj and uid and t:
            jobs["activity_in_window"] = ex.submit(safe, lambda: check_activity(org, obj, uid, t, a.window_min),
                                                   errors, "activity")
        if p.get("flow_api_name"):
            jobs["twin_flows"] = ex.submit(safe, lambda: check_twins(org, p["flow_api_name"]), errors, "twins")
        if obj_label:
            jobs["other_active_flows_on_object"] = ex.submit(
                safe, lambda: check_object_flows(org, obj_label, p.get("flow_api_name")), errors, "object_flows")
            if p.get("kind") != "apex":
                jobs["same_weakness_flows"] = ex.submit(
                    safe, lambda: check_same_weakness(org, obj_label, obj, p.get("flow_api_name")), errors, "same_weakness")
        code = p.get("dml_status_code") or p.get("exception_code")
        texts = [p.get("error_message")] + (p.get("message_candidates") or [])
        if p.get("kind") == "user_report" and p.get("exception_code") == "USER_REPORTED":
            texts.append(p.get("user_text"))  # a rule shown straight to the user carries no exception code
        if (code == "FIELD_CUSTOM_VALIDATION_EXCEPTION" or p.get("exception_code") == "USER_REPORTED") and any(texts):
            jobs["validation_rules"] = ex.submit(safe, lambda: check_validation_rules(org, [x for x in texts if x], obj),
                                                 errors, "validation_rules")
        if p.get("access_issue") and uid:
            jobs["user_access"] = ex.submit(safe, lambda: check_user_access(org, uid, obj, rid), errors, "user_access")
        tgt_obj = (flow.get("failing_element") or {}).get("target_object")
        if obj or tgt_obj:
            jobs["apex_triggers"] = ex.submit(safe, lambda: check_apex_triggers(org, [obj, tgt_obj]), errors,
                                              "apex_triggers")
        if obj == "Event" and uid and t:
            jobs["event_series"] = ex.submit(safe, lambda: check_event_series(org, uid, t, a.window_min),
                                             errors, "event_series")
        named = [i for i in p.get("error_record_ids") or [] if i != p.get("trigger_record_id") and safe_id(i)]
        if named:
            jobs["records_named_in_error"] = ex.submit(
                safe, lambda: [check_named_record(org, i) for i in named[:5]], errors, "named_records")
        for k, f in jobs.items():
            ev[k] = f.result()

    # ---- phase 3: derived facts ----
    now = dt.datetime.now(dt.timezone.utc)

    # An existing trigger record does not mean the triggering EDIT saved (update-triggered flows).
    # Only an update has an edit to lose; a create either exists or rolled back, a handled fault saved.
    tr = ev.get("trigger_record") or {}
    if tr.get("verdict") == "exists" and t and anchor_kind and mode == "update":
        span = rows_window(own) if anchor_kind == "rows" else window(t, anchor_kind)
        tr["edit_verdict"] = edit_verdict(tr["last_modified"], tr.get("last_modified_by"), span, how)
        if flow.get("async_or_scheduled_paths"):
            tr["edit_verdict_caveat"] = ("The flow has async or scheduled paths (%s). If the failing element is on one "
                                         "of them, it ran in its own later transaction: the triggering save had "
                                         "already committed, and this verdict does not apply."
                                         % ", ".join(str(x) for x in flow["async_or_scheduled_paths"]))

    if p.get("kind") == "fault_alert":
        el = (flow.get("failing_element") or {}).get("name")
        if p.get("flow_api_name") and el:
            ev["resolved_signature"] = "%s|%s|%s_FAULT_HANDLED" % (p["flow_api_name"], el, p.get("exception_code"))
        ev["fault_alert_note"] = ("The fault path caught this error: the triggering record SAVED. The loss is the failing "
                                  "element's work only (a missing child record or field stamp). FlowInterview keeps no "
                                  "Error row for handled faults.")
    if p.get("kind") in ("ui_message", "user_report") and p.get("flow_api_name") and p.get("error_element"):
        ev["resolved_signature"] = "%s|%s|%s" % (p["flow_api_name"], p["error_element"], p.get("exception_code"))
    if ev.get("resolved_signature") and not (ev.get("registry") or {}).get("found"):
        ev["registry"] = registry.lookup(ev["resolved_signature"])

    # The other interviews of a bulk paste: each one against its own FlowInterview row.
    oir = ev.get("other_interview_records") or {}
    live = oir.pop("_live", {}) if oir else {}
    if live and mode == "update":
        verdicts = {}
        for i in (p.get("interviews") or [])[1:]:
            rec = live.get((i.get("trigger_record_id") or "")[:15])
            if not rec:
                continue
            mine = own_rows(i.get("interview_label"), safe_id(i.get("running_user_id"), "005"))
            if mine:
                verdicts[i["trigger_record_id"]] = edit_verdict(
                    rec["LastModifiedDate"], (rec.get("LastModifiedBy") or {}).get("Name"), rows_window(mine),
                    "its own FlowInterview row" if len(mine) == 1 else "%d rows with its label" % len(mine))
            else:
                verdicts[i["trigger_record_id"]] = ("No FlowInterview row for this interview (purged, or another "
                                                    "label): compare LastModifiedDate %s with its failure time by hand."
                                                    % rec["LastModifiedDate"])
        oir["edit_verdicts"] = verdicts

    # Version drift: the error came from an older version, or the code changed after the error.
    if flow.get("active_version") and p.get("flow_version") and str(flow["active_version"]) != str(p["flow_version"]):
        ev["version_note"] = ("The error came from v%s; v%s is active now (since %s). Check whether the new version "
                              "already changes the failing element." % (p["flow_version"], flow["active_version"],
                                                                        flow.get("active_version_since")))
    if t:
        changed = [x["name"] for x in apex or [] if x.get("last_modified") and parse_time(x["last_modified"]) > t]
        if changed:
            ev["apex_changed_since_error"] = changed

    # Which FlowInterview rows are this paste's failures? (exact InterviewLabel match, computed in phase 1b)
    if labels:
        ev["pasted_interview_rows"] = matched or "no matching FlowInterview row (purged, or a different label)"

    # Already counted? A known signature whose failures are not newer than the registry's Last seen.
    reg = ev.get("registry") or {}
    last_seen = safe(lambda: parse_time(reg["Last seen"]), errors, "registry_last_seen") \
        if reg.get("found") and reg.get("Last seen") else None
    if last_seen:
        times = [parse_time(x["created"]) for x in matched] or ([t] if t else [])
        if times:
            newest = max(times)
            ev["already_counted"] = newest <= last_seen + dt.timedelta(seconds=60)
            ev["already_counted_basis"] = "newest failure %s vs registry Last seen %s (status %s)" % (
                iso(newest), reg["Last seen"], reg.get("Status"))

    if t:
        age_h = (now - t).total_seconds() / 3600
        ev["error_age_hours"] = round(age_h, 1)
        if age_h > 24:
            ev["stale_note"] = "The failure is %.1f days old (%s). Say so in the reply." % (age_h / 24, iso(t))

    last = (hist or {}).get("last")
    if obj and last:
        ev["since_last_failure"] = safe(lambda: check_since_last_failure(org, obj, uid, last,
                                                                         flow.get("record_trigger_type")),
                                        errors, "since_last")

    ev["long_range_history_note"] = (
        "FlowInterview keeps error rows for a limited time (about 2 weeks). For a new RCA, ask the user for the "
        "earliest error email they have for this flow (a mailbox search on the flow label), and compare it with "
        "flow.active_version_since.")

    fe = flow.get("failing_element") or {}
    tgt = fe.get("target_object")
    is_self = fe.get("name") in (flow.get("self_update_no_fault") or [])
    for x in ev.get("same_weakness_flows") or []:
        same_tgt = bool(tgt) and any(d.endswith(", %s)" % tgt) for d in x.get("dml_no_fault", []))
        x["relevance"] = ("high: writes the same target object without a fault path" if same_tgt else
                          "high: same self-update weakness" if is_self and x.get("self_update_no_fault") else
                          "low: other DML without a fault path (general hardening only)")
    if ev.get("same_weakness_flows"):
        ev["same_weakness_flows"].sort(key=lambda x: not x["relevance"].startswith("high"))

    ev["check_errors"] = errors
    ev["sf_queries_run"] = CALLS["sf_query"]
    print(json.dumps(ev, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
