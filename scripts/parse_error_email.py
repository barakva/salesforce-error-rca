#!/usr/bin/env python3
"""Parse pasted Salesforce error text into structured JSON.

Recognized shapes (paste the whole message; HTML or plain text both work):
  flow         "An Error Occurred with Your "<label>" Flow" emails, including BULK emails that
               report several failed interviews (one block per interview).
  apex         "Apex script unhandled (trigger) exception by user/organization: ..." emails, and the
               trigger error a user sees on save ("Apex trigger X caused an unexpected exception ..." or
               "X: execution of BeforeInsert caused by: ..."): source_channel="ui", no user, org or time.
  ui_message   The Lightning message a user sees on save: "We can't save this record because the
               "<label>" process failed. Give your Salesforce admin these details. ..." (often a
               screenshot: type the text into a file). Also a screen flow's "An unhandled fault has
               occurred in this flow" (no flow label: the evidence script finds the flow from user + time).
  fault_alert  A custom alert sent by a flow's own fault path, in the format this skill recommends:
               lines "Flow: <label>", "Flow API Name: <api name>", "Element: <element>",
               "<Object>: <record Id>", "Error: <fault message>". The record
               SAVED (the fault path caught the error); only the failing element's work is missing.
  user_report  Anything else: a user's own description ("I tried to close this opp and got an error saying
               ..."). Record Ids and Lightning record URLs, quoted error text, an exception code and access
               wording are extracted. The evidence script finds the failure from the user and the time.

Several messages pasted together are split and grouped by signature. The output describes the
largest group (grouped by signature and org); "other_signatures" lists the rest. Re-run with --signature
(and --org-id) to get one of them.

Usage:
  parse_error_email.py FILE                 # -> JSON for the main signature in FILE
  parse_error_email.py -                    # read from stdin
  parse_error_email.py FILE --signature S   # -> JSON for signature S only
  parse_error_email.py FILE --all           # -> JSON list, one row per failed interview

The signature "<flow api name or apex entry>|<element>|<EXCEPTION_CODE>" identifies an error for
the known-error registry. Regression tests: tests/test_parser.py.
"""
import argparse
import html
import json
import re
import sys
from collections import OrderedDict

SF_ID = r"\b[a-zA-Z0-9]{15}(?:[a-zA-Z0-9]{3})?\b"
EXC_CODE = re.compile(r"\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+){1,})\s*:")
NOT_CODES = {"API_NAME"}  # look like codes, are not exception codes
# Codes that wrap another automation's failure; the inner code is the real error.
WRAPPER_CODES = {"CANNOT_EXECUTE_FLOW_TRIGGER", "CANNOT_INSERT_UPDATE_ACTIVATE_ENTITY"}


def find_wrapper(text):
    """The wrapper code in front of the real one, if any (it tells which channel surfaced the error)."""
    codes = [c for c in EXC_CODE.findall(text or "") if c not in NOT_CODES]
    if len(codes) > 1 and codes[0] in WRAPPER_CODES and any(c not in WRAPPER_CODES for c in codes):
        return codes[0]
    return None
QUOTES = "\"“”„«»"

# "This error occurred when the flow tried to <verb> records" -> the failing element's metadata type
FLOW_VERBS = {"create": "recordCreates", "update": "recordUpdates", "delete": "recordDeletes",
              "look up": "recordLookups", "get": "recordLookups"}


def html_to_text(s):
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|tr|li|h\d)>", "\n", s)
    s = re.sub(r"(?i)<hr\s*/?>", "\n----\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = s.replace("\r", "")
    s = re.sub(r"[ \t ]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()


def looks_like_html(s):
    return bool(re.search(r"(?i)<(html|body|div|p|br|table|td|span)\b", s))


def load_text(raw, source="pasted"):
    """Raw paste -> {"meta": {...}, "text": plain text}. Accepts a JSON wrapper with subject/body keys
    (the shape most mail connectors return), so the received time survives as the time anchor."""
    meta = {"source": source}
    body = raw
    if raw.lstrip().startswith("{"):
        try:
            j = json.loads(raw)
            meta["subject"] = j.get("subject")
            meta["received_utc"] = j.get("receivedDateTime") or j.get("received_utc")
            meta["sender_name"] = (j.get("sender") or {}).get("name") if isinstance(j.get("sender"), dict) else None
            b = j.get("body")
            body = b.get("content", "") if isinstance(b, dict) else (b or j.get("bodyPreview", ""))
        except (json.JSONDecodeError, AttributeError):
            pass
    fid = re.search(r"flowId=(301[a-zA-Z0-9]{12,15})", body)  # lives in an href that stripping loses
    if fid:
        meta["flow_version_id"] = fid.group(1)
    text = html_to_text(body) if looks_like_html(body) else body.replace("\r", "")
    subj = re.match(r"\s*Subject:\s*([^\n]+)", text)
    if subj and not meta.get("subject"):
        meta["subject"] = subj.group(1).strip()
    return {"meta": meta, "text": text}


def load(path):
    if path == "-":
        # Decode stdin as UTF-8 whatever the console code page is (Windows: cp1252).
        return load_text(sys.stdin.buffer.read().decode("utf-8-sig", errors="replace"), "stdin")
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return load_text(f.read(), path)


def grab(pattern, text, flags=0, group=1):
    m = re.search(pattern, text or "", flags)
    return m.group(group).strip() if m else None


def clean_message(msg):
    msg = re.split(r"You can look up ExceptionCode|\n----|Error ID:", msg)[0]
    return " ".join(msg.split()).rstrip(". ")[:500]


def find_exception(text):
    """-> (CODE, message). Prefers the final "Error Occurred:" block. A wrapper code that only says "another
    automation failed" gives way to the inner code: "CANNOT_EXECUTE_FLOW_TRIGGER: ... FIELD_CUSTOM_VALIDATION_
    EXCEPTION: msg" -> FIELD_CUSTOM_VALIDATION_EXCEPTION (call find_wrapper for the outer one)."""
    zones = [z for z in re.findall(r"Error Occurred:(.*?)(?=You can look up ExceptionCode|----|Error Occurred:|$)",
                                   text, re.S) if z.strip()]
    zone = zones[-1] if zones else text  # the last block is the failure that ended the interview
    found = [m for m in EXC_CODE.finditer(zone) if m.group(1) not in NOT_CODES]
    inner = [m for m in found if m.group(1) not in WRAPPER_CODES]
    if found and not inner:
        # Only a wrapper ("CANNOT_EXECUTE_FLOW_TRIGGER: The flow failed to access the value for ..."): the
        # real error may be one without a SOAP code. Look behind the wrapper first.
        code, msg = _no_code_error(zone[found[-1].end():])
        if code:
            return code, msg
    pick = inner[0] if inner else (found[0] if found else None)
    if pick:
        return pick.group(1), clean_message(zone[pick.end():])
    code, msg = _no_code_error(zone)
    if code:
        return code, msg
    return "UNCLASSIFIED", " ".join(zone.split())[:500]


def _no_code_error(zone):
    """Flow errors without a SOAP code (null reference, formula errors, limits)."""
    for pat, code in [
        (r"(The flow failed to access the value for [^\n]+?)(?:\.\s|\n|$)", "FLOW_NULL_REFERENCE"),
        (r"(Too many SOQL queries[^\n]*)", "LIMIT_SOQL_QUERIES"),
        (r"(Number of iterations exceeded[^\n]*)", "LIMIT_ITERATIONS"),
        (r"(Apex CPU time limit exceeded[^\n]*)", "LIMIT_CPU_TIME"),
        (r"(Too many DML[^\n]*)", "LIMIT_DML"),
        (r"(The formula expression is invalid[^\n]*)", "FLOW_FORMULA_INVALID"),
        (r"(An unhandled fault has occurred in this flow[^\n]*)", "FLOW_UNHANDLED_FAULT"),
    ]:
        v = grab(pat, zone)
        if v:
            return code, clean_message(v)
    return None, None


def valid_sf_id(i):
    """An 18-character Id carries a checksum of its first 15; words that only look like Ids fail it."""
    if len(i) == 15:
        return True
    abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
    return len(i) == 18 and i[15:] == "".join(
        abc[sum(1 << j for j, c in enumerate(i[k * 5:k * 5 + 5]) if "A" <= c <= "Z")] for k in range(3))


def ids_in(text):
    """Salesforce Ids in free text: 15/18 chars mixing digits and letters (not an UPPER_CASE code)."""
    return sorted({i for i in re.findall(SF_ID, text or "")
                   if any(c.isdigit() for c in i) and any(c.isalpha() for c in i)})


# ---------- flow error emails ----------
# Layout: a shared header (flow label, "Error element", every error joined by "---"), then one block per
# failed interview, each starting at "Flow Details" + "Flow API Name:" with its own GUID, user, start
# time, $Record and "Error Occurred".
BLOCK_START = re.compile(r"Flow Details\s*\n\s*Flow API Name:")


def split_interviews(text):
    starts = [m.start() for m in BLOCK_START.finditer(text)]
    if not starts:
        return text, [text]
    header = text[:starts[0]]
    blocks = [text[s:(starts[i + 1] if i + 1 < len(starts) else len(text))] for i, s in enumerate(starts)]
    return header, blocks


def parse_flow_interview(header, block, meta, full):
    d = OrderedDict(kind="flow")
    d["flow_label"] = grab(r'An Error Occurred with Your [%s](.+?)[%s] Flow' % (QUOTES, QUOTES), header, re.I) or grab(
        r'error occurred with your [%s](.+?)[%s] flow' % (QUOTES, QUOTES), meta.get("subject") or "", re.I)
    d["flow_api_name"] = grab(r"Flow API Name:\s*(\S+)", block)
    d["flow_version"] = grab(r"\bVersion:\s*(\d+)", block)
    d["flow_type"] = grab(r"\bType:\s*([^\n]+)", block)
    d["activation_status"] = grab(r"Activation Status:\s*([^\n]+)", block)
    org = grab(r"\bOrg:\s*([^\n]+)", block)
    d["org"] = org
    d["org_id"] = grab(r"\((00D[a-zA-Z0-9]{12,15})\)", org or "")
    d["error_element"] = grab(r"Error element\s+(\S+)\s*\(", header) or grab(r"Error element\s+(\S+)\s*\(", full)
    d["error_element_type"] = grab(r"Error element\s+\S+\s*\((\w+)\)", header) or grab(
        r"Error element\s+\S+\s*\((\w+)\)", full)
    zone_src = block if "Error Occurred:" in block else full
    code, msg = find_exception(zone_src)
    d["exception_code"] = code
    d["error_message"] = msg.split("---")[0].strip()  # a bulk email joins identical messages with ---
    err_zone = grab(r"Error Occurred:(.*?)(?:You can look up|----|$)", zone_src, re.S) or ""
    d["error_record_ids"] = ids_in(err_zone)
    cu = re.search(r"Current User:\s*(.+?)\s*\((005[a-zA-Z0-9]{12,15})\)", block)
    d["running_user_name"] = cu.group(1) if cu else None
    d["running_user_id"] = cu.group(2) if cu else None
    d["start_time_local"] = grab(r"Start time:\s*([^\n]+)", block)
    d["duration"] = grab(r"Duration:\s*([^\n]+)", block)
    d["interview_guid"] = grab(r"Interview GUID:\s*(\S+)", block)
    # matches FlowInterview.InterviewLabel exactly: the key to "is this failure already counted?"
    d["interview_label"] = grab(r"Interview Label:\s*([^\n]+)", block)
    rec = re.search(r"\$Record\s*=\s*(\w+)\s*\(([a-zA-Z0-9]{15,18})\)", block)
    d["trigger_object"] = rec.group(1) if rec else None
    d["trigger_record_id"] = rec.group(2) if rec else None
    # $Record__Prior is set only when the interview ran on an update (create runs have no prior record)
    d["record_prior"] = bool(re.search(r"\$Record__Prior\s*=\s*\w+\s*\(", block))
    d["salesforce_error_id"] = grab(r"Salesforce Error ID:\s*([^\n]+)", full)
    d["api_version"] = grab(r"API Version for Running the Flow:\s*(\d+)", block)
    return d


# ---------- Apex exception emails ----------
STACK_LINE = re.compile(r"((?:Class|Trigger)\.[\w.<>]+: line \d+, column \d+)")


def parse_apex(text, meta):
    d = OrderedDict(kind="apex", flow_label=None, flow_api_name=None)
    stack = STACK_LINE.findall(text)
    # entry point: "<Trigger>: execution of <Event>", else the async class name, else the outermost frame's class
    outer = grab(r"^(?:Class|Trigger)\.([\w]+(?:\.[\w]+)?)", stack[-1]) if stack else None
    ou = re.search(r"by user/organization:\s*(005[a-zA-Z0-9]{12,15})/(00D[a-zA-Z0-9]{12,15})", text)
    email = bool(ou) or bool(re.search(r"Failed to process (?:batch|Queueable job)|Apex script unhandled", text, re.I))
    # In an email, "X: execution of ..." mid-line is a NESTED trigger inside a DML message, not the entry point.
    mid = None if email else grab(r"\b(\w+(?:\.\w+)?: execution of (?:Before|After)\w+)", text)
    d["apex_entry"] = grab(r"^\s*([\w.]+: execution of \w+)", text, re.M) or mid or grab(
        r"Failed to process (?:batch|Queueable job) for class '([\w.]+)'", text) or (
        outer.split(".")[0] if outer else None)
    m = re.search(r"caused by:\s*((?:System|[\w]+)\.[\w.]*Exception|[\w.]+Exception):\s*([^\n]+)", text)
    if not m:
        m = re.search(r"^\s*((?:System\.)?\w*Exception):\s*([^\n]+)", text, re.M)
    if m:
        # On screen the stack follows the message on the same line: cut it off.
        msg = re.split(r"\s*:?\s*(?:Class|Trigger)\.[\w.<>]+: line \d+", m.group(2))[0]
        d["exception_code"], d["error_message"] = m.group(1), clean_message(msg)
        # "... first error: FIELD_CUSTOM_VALIDATION_EXCEPTION, <msg>: [Field]" -> the real status code
        full_msg = text[m.start(2):]
        dml = grab(r"first error:\s*([A-Z][A-Z0-9_]+)", full_msg) or (EXC_CODE.search(m.group(2)) or [None, None])[1]
        if d["exception_code"].endswith("DmlException") and dml:
            if dml in WRAPPER_CODES:
                # The DML fired a flow or trigger that failed: report the inner code, keep the wrapper.
                d["dml_wrapper_code"] = dml
                inner_code = find_exception(full_msg.split(dml, 1)[1])[0]
                dml = inner_code if inner_code != "UNCLASSIFIED" else dml
            d["dml_status_code"] = dml
        wrapped = grab(r"because the [%s](.+?)[%s] (?:process|flow) failed" % (QUOTES, QUOTES), full_msg, re.I | re.S)
        if wrapped:
            d["wrapped_flow_label"] = wrapped  # the Apex DML fired this flow, and the flow is what failed
    else:
        d["exception_code"], d["error_message"] = find_exception(text)
    d["stack"] = stack
    d["stack_top"] = stack[0] if stack else None
    d["running_user_id"] = ou.group(1) if ou else None
    d["org_id"] = ou.group(2) if ou else None
    d["org"] = grab(r"Organization:\s*([^\n]+)", text)
    if not email and re.search(r"Apex trigger \w+ caused an unexpected exception|Review all error messages|"
                               r"Error: Invalid Data", text, re.I):
        d["source_channel"] = "ui"
        d["note"] = ("The trigger error as the user saw it: no user, org or time. Ask who saw it, on which record, "
                     "and when, and pass --user / --record-id / --time-utc.")
    elif not ou:
        d["note"] = "Apex text without the email's user/organization line: pass --user and --time-utc if you know them."
    trig = grab(r"^\s*(\w+): execution of (?:Before|After)\w+", text, re.M) or (None if email else grab(
        r"\b(\w+): execution of (?:Before|After)\w+", text))  # on screen it sits mid-line
    d["apex_trigger"] = trig
    d["trigger_event"] = grab(r": execution of (\w+)", text)
    # element = the top stack frame without line/column, so a line shift doesn't create a new signature
    d["error_element"] = re.sub(r": line \d+, column \d+$", "", d["stack_top"]) if d["stack_top"] else None
    d["error_record_ids"] = ids_in(d.get("error_message"))
    return d


# ---------- Lightning UI message ----------
def parse_ui_message(text, meta):
    d = OrderedDict(kind="ui_message", flow_api_name=None, error_element=None)
    d["flow_label"] = grab(r"because the [%s](.+?)[%s] (?:process|flow) failed" % (QUOTES, QUOTES), text, re.I | re.S)
    tail = text.split("these details.", 1)[-1] if "these details." in text else text
    code, msg = find_exception(tail)
    d["exception_code"], d["error_message"] = code, re.sub(r"^This error occurred when the flow tried to \w+(?: \w+)? "
                                                           r"records:\s*", "", msg)
    d["wrapper_code"] = find_wrapper(tail)
    verb = grab(r"flow tried to (create|update|delete|look up|get) records", tail, re.I)
    d["element_type_hint"] = FLOW_VERBS.get((verb or "").lower())
    d["salesforce_error_id"] = grab(r"Error ID:\s*([^\n]+?)\s*$", text, re.M)
    d["error_record_ids"] = ids_in(msg)
    d["note"] = ("A UI message names no record, user, element or time. Ask who saw it, on which record, and "
                 "when; the evidence script also infers them from matching FlowInterview rows.")
    return d


# ---------- screen flow fault (what a user sees when a screen flow fails) ----------
def parse_screen_fault(text, meta):
    d = OrderedDict(kind="ui_message", flow_label=None, flow_api_name=None, error_element=None,
                    exception_code="FLOW_UNHANDLED_FAULT",
                    error_message="An unhandled fault has occurred in this flow")
    d["salesforce_error_id"] = grab(r"Error ID:\s*([^\n]+?)\s*$", text, re.M)
    d["note"] = ("A screen flow's generic fault screen: it names no flow. Ask who saw it and when; the evidence "
                 "script finds the flow from the user's FlowInterview errors.")
    return d


# ---------- a user's own description ----------
URL_RECORD = re.compile(r"/lightning/r/(\w+)/([a-zA-Z0-9]{15}(?:[a-zA-Z0-9]{3})?)\b")
ACCESS_WORDS = re.compile(r"insufficient (?:privileges|access)|(?:don.t|do not|doesn.t|does not) have (?:the )?"
                          r"(?:level of )?(?:access|permission)|no access to|not authorized|INSUFFICIENT_ACCESS", re.I)


def parse_user_report(text, meta):
    """Free text: what a user said. Pull out what a script can trust; the agent asks for the rest."""
    d = OrderedDict(kind="user_report", flow_label=None, flow_api_name=None, error_element=None)
    url = URL_RECORD.search(text)
    ids = [i for i in ids_in(text) if valid_sf_id(i)]
    d["trigger_object"] = url.group(1) if url else None
    records = [i for i in ids if not i.startswith("005")]
    d["trigger_record_id"] = url.group(2) if url else (records[0] if len(records) == 1 else None)
    quoted = re.findall(r"[%s]([^%s\n]{8,300})[%s]" % (QUOTES, QUOTES, QUOTES), text)  # double quotes only:
    # a curly apostrophe (can’t, it’s) is not a quote
    said = grab(r"(?:error|message)(?: saying| said| says|:)\s*['%s]?(.{8,300}?)(?:'?\s+(?:when|while|on|after)\s|"
                r"[%s]|'\s|'$|\s+https?://|\n|$)" % (QUOTES, QUOTES), text, re.I)
    # The reporter is a 005 Id outside the error text: one inside it ("cross-reference id: 005...") is a target.
    outside = re.sub(r"[%s][^%s\n]*[%s]|cross-reference id:?\s*\w+" % (QUOTES, QUOTES, QUOTES), " ", text, flags=re.I)
    users = [i for i in ids_in(outside) if i.startswith("005") and valid_sf_id(i)]
    d["running_user_id"] = users[0] if len(users) == 1 else None
    cross_ref = bool(re.search(r"cross.reference", text, re.I))
    access = bool(ACCESS_WORDS.search(text)) and not cross_ref  # a cross-reference error comes from automation
    code, msg = find_exception(text)
    if code == "UNCLASSIFIED":
        # Users and admins often type a code without the colon that follows it in Salesforce's own messages.
        bare = grab(r"\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+){2,})\b", text)
        code = bare or ("INSUFFICIENT_ACCESS" if access else "USER_REPORTED")
        msg = grab(re.escape(bare) + r"[\s,:;-]*([^\n]{8,300})", text) if bare else None
    d["exception_code"] = code
    d["error_message"] = (quoted[0] if quoted else said or msg or " ".join(text.split())[:300]).strip()
    d["message_candidates"] = list(OrderedDict.fromkeys(x.strip() for x in quoted + ([said] if said else [])))[:5]
    d["access_issue"] = access or code in ("INSUFFICIENT_ACCESS", "INSUFFICIENT_ACCESS_OR_READONLY")
    d["error_record_ids"] = [i for i in ids if i != d["trigger_record_id"] and not i.startswith("005")]
    d["user_text"] = " ".join(text.split())[:1000]
    d["note"] = ("A user's own description. Before the evidence run, get: which user, which record (a URL is "
                 "enough), roughly when, and the exact message or a screenshot. With user + time, the evidence "
                 "script finds the failure in FlowInterview.")
    return d


# ---------- fault-path alerts (the format this skill recommends for fault connectors) ----------
def parse_fault_alert(text, meta):
    d = OrderedDict(kind="fault_alert", fault_handled=True)
    d["flow_label"] = grab(r"^\s*Flow:\s*([^\n]+)", text, re.M)
    d["flow_api_name"] = grab(r"^\s*Flow API Name:\s*(\S+)", text, re.M)
    d["error_element"] = grab(r"^\s*Element:\s*(\S+)", text, re.M)
    err = grab(r"^\s*Error:\s*(.*)", text, re.M | re.S) or ""
    code, msg = find_exception(err)
    d["exception_code"], d["error_message"] = code, msg
    verb = grab(r"flow tried to (create|update|delete|look up|get) records", err, re.I)
    d["element_type_hint"] = FLOW_VERBS.get((verb or "").lower())
    skip = {"Flow", "Error", "Element", "Flow API Name", "User", "Running User"}
    recs = [(k.strip(), v) for k, v in re.findall(r"^\s*([A-Za-z][\w ]*?):\s*([a-zA-Z0-9]{15,18})\s*$", text, re.M)
            if k.strip() not in skip]
    d["trigger_object_label"], d["trigger_record_id"] = recs[0] if recs else (None, None)
    d["error_record_ids"] = sorted(set(ids_in(err)) | {v for _, v in recs[1:]})
    ru = re.search(r"^\s*(?:Running )?User:\s*(.+?)\s*(?:\((005[a-zA-Z0-9]{12,15})\))?\s*$", text, re.M)
    d["running_user_name"] = (ru.group(1) if ru else None) or meta.get("sender_name")
    d["running_user_id"] = ru.group(2) if ru else None
    return d


def classify(text):
    if re.search(r"An Error Occurred with Your .* Flow|Flow API Name:\s*\S+\s*\n\s*Type:", text, re.I):
        return "flow"
    if re.search(r"Apex script unhandled (trigger )?exception|Failed to process (?:batch|Queueable job) for class",
                 text, re.I):
        return "apex"  # the Apex email header wins, even when the DML it reports wrapped a flow failure
    # A UI message or a fault alert can quote a nested trigger error ("... execution of BeforeInsert caused by:
    # System.NullPointerException"), so test them before the Apex patterns.
    if re.search(r"can.t save this record because the", text, re.I):
        return "ui_message"
    if re.search(r"An unhandled fault has occurred (?:in|while processing) (?:this|the) flow", text, re.I):
        return "screen_fault"
    if re.search(r"^\s*Flow:\s*\S", text, re.M) and re.search(r"^\s*Error:", text, re.M):
        return "fault_alert"
    if re.search(r"^\s*caused by:\s*System\.|^\s*[\w.]+: execution of (Before|After)|Apex trigger \w+ caused an "
                 r"unexpected exception|\b\w+: execution of (?:Before|After)\w+\s+caused by:", text, re.I | re.M):
        return "apex"
    return "user_report"


# Several messages pasted together: split before each message header.
MESSAGE_START = re.compile(
    r"(?m)^(?=[ \t]*(?:Subject:[^\n]*\n\s*)?(?:An Error Occurred with Your |Apex script unhandled |"
    r"We can.t save this record because )|[ \t]*(?:Subject:\s*)?Flow error:)")
FAULT_ALERT_START = re.compile(r"(?m)^(?=[ \t]*Flow:[ \t]*\S)")
HEADER_LINE = re.compile(r"^\s*(?:Subject|From|To|Sent|Date|Cc|Bcc|Reply-To|Importance|Received)\s*:", re.I)


def _header_only(part):
    return all(HEADER_LINE.match(x) for x in part.splitlines() if x.strip())


def split_messages(text):
    starts = [m.start() for m in MESSAGE_START.finditer(text)]
    if len(starts) <= 1 and "Flow error:" not in text and len(FAULT_ALERT_START.findall(text)) > 1:
        starts = [m.start() for m in FAULT_ALERT_START.finditer(text)]  # bare fault alerts, no subject lines
    if not starts:
        return [text]
    parts, carry = [], ""
    prefix = text[:starts[0]]
    if prefix.strip():
        # A user's note ("Dana got this:") is its own part. A bare subject line, a forwarded-message block or
        # mail headers belong to the message they head.
        if not _header_only(prefix) and classify(prefix) == "user_report":
            parts.append(prefix)
        else:
            carry = prefix
    for s, e in zip(starts, starts[1:] + [len(text)]):
        chunk = carry + text[s:e]
        if _header_only(chunk):  # a Subject line or mail headers: keep them with the message they head
            carry = chunk
            continue
        carry = ""
        if chunk.strip():
            parts.append(chunk)
    if carry.strip():
        parts.append(carry)
    return parts or [text]


def _finish(d, meta):
    subj = (meta.get("subject") or "").lower()
    d["is_sandbox_hint"] = subj.startswith("sandbox:") or None  # the evidence script checks the real org
    code = d.get("exception_code") or "?"
    if d.get("dml_status_code") and d["dml_status_code"] not in code:
        code = "%s:%s" % (code, d["dml_status_code"])  # System.DmlException alone says little
    d["signature"] = "|".join([
        d.get("flow_api_name") or d.get("apex_entry") or d.get("flow_label") or "?",
        d.get("error_element") or "?",
        code + "_FAULT_HANDLED" if d.get("fault_handled") else code,
    ])
    d.update({k: v for k, v in meta.items() if v})
    return d


def parse_interviews(item):
    """Every failed interview in a paste, as flat dicts (one per interview)."""
    rows = []
    for n, part in enumerate(split_messages(item["text"]), 1):
        meta = dict(item["meta"], message_index=n)
        kind = classify(part)
        if kind == "flow":
            header, blocks = split_interviews(part)
            found = [parse_flow_interview(header, b, meta, part) for b in blocks]
        elif kind == "apex":
            found = [parse_apex(part, meta)]
        elif kind == "ui_message":
            found = [parse_ui_message(part, meta)]
        elif kind == "fault_alert":
            found = [parse_fault_alert(part, meta)]
        elif kind == "screen_fault":
            found = [parse_screen_fault(part, meta)]
        else:
            found = [parse_user_report(part, meta)]
        rows += [_finish(r, meta) for r in found]
    return rows


INTERVIEW_KEYS = ("message_index", "interview_guid", "interview_label", "trigger_record_id", "record_prior",
                  "running_user_id", "running_user_name", "start_time_local", "exception_code", "signature")


def summarize(rows, message_count):
    """Rows of ONE signature -> the object collect_evidence.py reads: the first interview's fields at the
    top level, plus every interview and all their record Ids."""
    d = OrderedDict(rows[0])
    d.pop("message_index", None)
    d["interview_count"] = len(rows)
    d["message_count"] = len({r.get("message_index") for r in rows})
    d["trigger_record_ids"] = list(OrderedDict.fromkeys(r["trigger_record_id"] for r in rows
                                                        if r.get("trigger_record_id")))
    d["error_record_ids"] = sorted({i for r in rows for i in r.get("error_record_ids") or []})
    users = OrderedDict()
    for r in rows:
        if r.get("running_user_id") or r.get("running_user_name"):
            k = "%s (%s)" % (r.get("running_user_name") or "?", r.get("running_user_id") or "?")
            users[k] = users.get(k, 0) + 1
    d["users"] = users
    d["interviews"] = [OrderedDict((k, r.get(k)) for k in INTERVIEW_KEYS) for r in rows]
    d["pasted_message_count"] = message_count
    return d


def parse(item, signature=None, org_id=None):
    """Group the paste by (signature, org). Errors from two orgs never share a group: the evidence for one
    group is collected in one org, and the other org's records would look "rolled back" there."""
    rows = parse_interviews(item)
    groups = OrderedDict()
    for r in rows:
        groups.setdefault((r["signature"], (r.get("org_id") or "")[:15]), []).append(r)
    keys = [k for k in groups if (not signature or k[0] == signature) and (not org_id or k[1] == org_id[:15])]
    if not keys:
        raise SystemExit("not in this paste: %s %s\nfound: %s" % (signature or "", org_id or "", "; ".join(
            "%s (org %s)" % k for k in groups)))
    real = [k for k in keys if groups[k][0]["kind"] != "user_report"] or keys
    main = max(real, key=lambda k: (len(groups[k]), not k[0].startswith("?") and "|?|" not in k[0]))
    counted = [r for r in rows if r["kind"] != "user_report"] or rows  # a user's note is not a message
    out = summarize(groups[main], len({r.get("message_index") for r in counted}))
    note_rows = [r for k, g in groups.items() if k != main for r in g if r["kind"] == "user_report"]
    if note_rows:
        out["user_note"] = " | ".join(r["user_text"] for r in note_rows)[:1000]  # what the user wrote around it
        filled = []
        for key in ("trigger_record_id", "trigger_object", "running_user_id"):
            val = next((r.get(key) for r in note_rows if r.get(key)), None)
            if val and not out.get(key):
                out[key] = val
                filled.append(key)
        if filled:
            out["from_user_note"] = filled
    out["other_signatures"] = [OrderedDict(signature=k[0], org_id=k[1] or None, interviews=len(g))
                               for k, g in groups.items() if k != main and g[0]["kind"] != "user_report"]
    if len({k[1] for k in groups if k[1]}) > 1:
        out["mixed_orgs_note"] = ("The paste holds errors from more than one org. This output covers org %s only; "
                                  "re-run with --org-id for the others, and point the evidence script at the "
                                  "matching org." % (main[1] or "?"))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path", help="file holding the pasted error text, or - for stdin")
    ap.add_argument("--signature", help="return this signature's group instead of the largest one")
    ap.add_argument("--org-id", help="with errors from several orgs pasted together: return this org's group")
    ap.add_argument("--all", action="store_true", help="one row per failed interview, ungrouped")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # names and messages can be non-Latin; Windows defaults to cp1252
    item = load(a.path)
    out = parse_interviews(item) if a.all else parse(item, a.signature, a.org_id)
    json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
