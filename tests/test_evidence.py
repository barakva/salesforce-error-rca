"""collect_evidence.py against a fake org (sf_query replaced). No org access needed."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import collect_evidence as ce  # noqa: E402

ORG_ID = "00D000000000001AAA"
USER = "005000000000001AAA"
FLOW_META = {
    "label": "Opportunity | Closed Won | Update Account", "processType": "AutoLaunchedFlow",
    "interviewLabel": "Opportunity | Closed Won | Update Account {!$Flow.CurrentDateTime}",
    "start": {"object": "Opportunity", "triggerType": "RecordAfterSave", "recordTriggerType": "Update",
              "filters": [{"field": "StageName", "operator": "IsChanged", "value": {"booleanValue": True}}]},
    "recordUpdates": [
        {"name": "Update_Account", "object": "Account", "filters": [
            {"field": "Id", "value": {"elementReference": "$Record.AccountId"}}]},
        {"name": "Stamp_Close", "inputReference": "$Record"},
    ],
}


class FakeOrg:
    """Answers the SOQL that collect_evidence sends. Unknown queries return []."""

    def __init__(self, record_exists=True, last_modified="2026-12-01T08:00:00.000+0000", trigger="Update",
                 scheduled_paths=None, rules=None, fi_rows=None, trigger_type="RecordAfterSave", others=None,
                 meta_patch=None):
        self.record_exists = record_exists
        self.last_modified = last_modified
        self.meta = json.loads(json.dumps(FLOW_META))
        self.meta["start"]["recordTriggerType"] = trigger
        self.meta["start"]["triggerType"] = trigger_type
        if meta_patch:
            meta_patch(self.meta)
        self.fi_rows = fi_rows
        self.others = others or {}  # other interview record Id -> LastModifiedDate, or None = hard-deleted
        if scheduled_paths:
            self.meta["start"]["scheduledPaths"] = scheduled_paths
        self.rules = rules or []
        self.seen = []

    def __call__(self, org, soql, tooling=False, all_rows=False):
        self.seen.append(soql)
        s = soql
        if "FROM Organization" in s:
            return [{"Id": ORG_ID, "Name": "Demo Org", "IsSandbox": False, "OrganizationType": "Developer Edition",
                     "InstanceName": "X1"}]
        if "FROM EntityDefinition" in s:
            if "'006'" in s or "'Opportunity'" in s:
                return [{"QualifiedApiName": "Opportunity", "Label": "Opportunity"}]
            if "'001'" in s or "'Account'" in s:
                return [{"QualifiedApiName": "Account", "Label": "Account"}]
            if "'00T'" in s or "'Task'" in s:
                return [{"QualifiedApiName": "Task", "Label": "Task"}]
            return []
        if "FROM User WHERE" in s:
            return [{"Id": USER, "Name": "Pat Admin", "Username": "pat@example.com", "IsActive": "Name =" not in s or True,
                     "TimeZoneSidKey": "America/Los_Angeles", "Profile": {"Name": "System Administrator"},
                     "UserRole": None, "UserType": "Standard"}]
        if "FROM FlowDefinitionView WHERE Label" in s:
            return [{"ApiName": "Opp_Closed_Won_Update_Account", "IsActive": True}]
        if "FROM FlowDefinition WHERE" in s:
            return [{"Id": "300000000000001", "ActiveVersionId": "301000000000002", "LatestVersionId": "301000000000002"}]
        if "Metadata FROM Flow WHERE" in s:
            return [{"VersionNumber": 2, "Status": "Active", "LastModifiedDate": "2026-11-30T10:00:00.000+0000",
                     "Metadata": self.meta}]
        if "LastModifiedBy FROM FlowDefinitionView WHERE ApiName" in s:
            return [{"LastModifiedBy": "Pat Admin"}]
        if "FROM FlowInterview" in s and self.fi_rows is not None:
            return list(reversed(self.fi_rows))  # the script asks newest first
        if "FROM FlowInterview" in s:
            return [{"InterviewLabel": "Opportunity | Closed Won | Update Account 12/3/2026, 1:41 AM",
                     "CurrentElement": "Update_Account", "CreatedDate": "2026-12-03T09:41:07.000+0000",
                     "CreatedById": USER, "CreatedBy": {"Name": "Pat Admin"},
                     "Error": "This error occurred when the flow tried to update records: "
                              "FIELD_CUSTOM_VALIDATION_EXCEPTION: Industry is required for customers."}]
        if s.startswith("SELECT Id, LastModifiedDate, LastModifiedBy.Name FROM"):
            return [{"Id": i, "LastModifiedDate": lm, "LastModifiedBy": {"Name": "Pat Admin"}}
                    for i, lm in self.others.items() if lm]
        if s.startswith("SELECT Id FROM") and "Id IN" in s:
            return [{"Id": i} for i, lm in self.others.items() if lm]
        if s.startswith("SELECT Id, CreatedDate") and "FROM Opportunity" in s:
            if not self.record_exists:
                return []
            return [{"CreatedDate": "2026-11-01T00:00:00.000+0000", "CreatedBy": {"Name": "Pat Admin"},
                     "LastModifiedDate": self.last_modified, "LastModifiedBy": {"Name": "Pat Admin"}}]
        if "SELECT Id, IsDeleted" in s:
            return []
        if "FROM ValidationRule WHERE Active" in s:
            return self.rules
        if "Metadata FROM ValidationRule" in s:
            return [{"Metadata": {"errorConditionFormula": "ISBLANK(Industry)"}}]
        if "COUNT(Id)" in s:
            return [{"n": 3}]
        return []


def run(argv, fake):
    out = io.StringIO()
    code = 0
    with mock.patch.object(ce, "sf_query", fake), mock.patch.object(sys, "argv", ["collect_evidence.py"] + argv), \
            contextlib.redirect_stdout(out):
        try:
            ce.main()
        except SystemExit as e:
            code = e.code
    return code, json.loads(out.getvalue())


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["SF_RCA_DATA"] = self.tmp

    def tearDown(self):
        os.environ.pop("SF_RCA_DATA", None)
        shutil.rmtree(self.tmp)

    def parsed(self, **kw):
        p = {"kind": "flow", "flow_label": "Opportunity | Closed Won | Update Account",
             "flow_api_name": "Opp_Closed_Won_Update_Account", "flow_version": "2", "error_element": "Update_Account",
             "exception_code": "FIELD_CUSTOM_VALIDATION_EXCEPTION", "org_id": ORG_ID[:15], "running_user_id": USER[:15],
             "trigger_record_id": "006000000000001AAA", "trigger_object": "Opportunity",
             "received_utc": "2026-12-03T09:41:30Z",
             "interviews": [{"interview_label": "Opportunity | Closed Won | Update Account 12/3/2026, 1:41 AM"}],
             "signature": "Opp_Closed_Won_Update_Account|Update_Account|FIELD_CUSTOM_VALIDATION_EXCEPTION"}
        p.update(kw)
        path = os.path.join(self.tmp, "parsed.json")
        with open(path, "w") as f:
            json.dump(p, f)
        return path

    def test_org_mismatch_stops_before_any_evidence(self):
        fake = FakeOrg()
        code, ev = run([self.parsed(org_id="00D999999999999"), "--target-org", "demo"], fake)
        self.assertEqual(code, 3)
        self.assertIn("MISMATCH", ev["org_check"])
        self.assertEqual(len(fake.seen), 1)  # only the Organization query ran

    def test_failed_update_on_existing_record_is_not_called_saved(self):
        code, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg(last_modified="2026-12-01T08:00:00.000+0000"))
        self.assertEqual(code, 0)
        self.assertEqual(ev["org_check"], "ok: the pasted org Id matches the target org")
        self.assertEqual(ev["trigger_record"]["verdict"], "exists")
        self.assertIn("did NOT save", ev["trigger_record"]["edit_verdict"])
        self.assertEqual(ev["flow"]["failing_element"]["has_fault_connector"], False)
        self.assertEqual(ev["flow"]["failing_element"]["target_object"], "Account")
        self.assertEqual(ev["flow"]["self_update_no_fault"], ["Stamp_Close"])
        self.assertIn("self_update_hint", ev["flow"])
        self.assertEqual(ev["failure_history"]["same_signature"], 1)
        self.assertEqual(len(ev["pasted_interview_rows"]), 1)

    def test_later_edit_is_reported_as_saved_after_failure(self):
        _, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg(last_modified="2026-12-03T09:45:00.000+0000"))
        self.assertIn("modified after the failure", ev["trigger_record"]["edit_verdict"])

    def test_precise_flowinterview_time_beats_minute_rounded_email_time(self):
        # created/last modified 30 s before the failure: within the email's minute, but before the exact row time
        _, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg(last_modified="2026-12-03T09:40:37.000+0000"))
        self.assertIn("exact to the second", ev["time_anchor_source"])
        self.assertEqual(ev["time_anchor_utc"], "2026-12-03T09:41:07Z")
        self.assertIn("did NOT save", ev["trigger_record"]["edit_verdict"])

    def test_imprecise_time_near_last_modified_is_inconclusive(self):
        path = self.parsed(interviews=[{"interview_label": "no such label"}])
        _, ev = run([path, "--target-org", "demo"], FakeOrg(last_modified="2026-12-03T09:41:00.000+0000"))
        self.assertEqual(ev["time_anchor_source"], "message received time (UTC)")
        self.assertTrue(ev["trigger_record"]["edit_verdict"].startswith("Inconclusive"))

    def test_caller_time_fills_a_paste_without_one(self):
        path = self.parsed(received_utc=None, interviews=None)
        _, ev = run([path, "--target-org", "demo", "--time-utc", "2026-12-03T09:50:00Z"], FakeOrg())
        self.assertEqual(ev["time_anchor_utc"], "2026-12-03T09:50:00Z")
        self.assertEqual(ev["time_anchor_source"], "--time-utc given by the caller")

    def test_missing_new_record_is_rolled_back(self):
        _, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg(record_exists=False, trigger="Create"))
        self.assertTrue(ev["trigger_record"]["verdict"].startswith("never committed"))

    def test_missing_record_of_update_flow_is_not_a_rollback(self):
        # The record existed before an update-triggered flow ran: a rollback can't remove it.
        _, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg(record_exists=False, trigger="Update"))
        self.assertTrue(ev["trigger_record"]["verdict"].startswith("missing: hard-deleted"))

    def test_fault_alert_gets_no_edit_verdict(self):
        # A handled fault means the record saved; comparing LastModifiedDate with the time would mislead.
        path = self.parsed(kind="fault_alert", interviews=None, fault_handled=True)
        _, ev = run([path, "--target-org", "demo"], FakeOrg())
        self.assertNotIn("edit_verdict", ev["trigger_record"])
        self.assertIn("fault_alert_note", ev)

    def test_async_paths_add_an_edit_verdict_caveat(self):
        _, ev = run([self.parsed(), "--target-org", "demo"],
                    FakeOrg(scheduled_paths=[{"name": "Later", "pathType": "AsyncAfterCommit"}]))
        self.assertIn("edit_verdict", ev["trigger_record"])
        self.assertIn("AsyncAfterCommit", ev["trigger_record"]["edit_verdict_caveat"])

    def test_history_codes_match_the_parser(self):
        _, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg())
        self.assertEqual(ev["failure_history"]["codes_on_same_element"], {"FIELD_CUSTOM_VALIDATION_EXCEPTION": 1})
        self.assertEqual(ev["failure_history"]["same_signature"], 1)

    def test_validation_rule_short_message_is_not_a_substring_match(self):
        rules = [{"Id": "03d000000000001", "ValidationName": "Short", "ErrorMessage": "Required",
                  "EntityDefinition": {"QualifiedApiName": "Account"}},
                 {"Id": "03d000000000002", "ValidationName": "Industry_Needed",
                  "ErrorMessage": "Industry is required for customers.",
                  "EntityDefinition": {"QualifiedApiName": "Account"}}]
        path = self.parsed(error_message="Industry is required for customers. Required")
        _, ev = run([path, "--target-org", "demo"], FakeOrg(rules=rules))
        self.assertEqual([m["name"] for m in ev["validation_rules"]["matches"]], ["Industry_Needed"])

    def test_bad_flow_name_is_refused_not_queried(self):
        fake = FakeOrg()
        _, ev = run([self.parsed(flow_api_name="X' OR Name != '"), "--target-org", "demo"], fake)
        self.assertIn("flow", ev["check_errors"])
        self.assertFalse(any("FROM FlowDefinition WHERE" in s for s in fake.seen))

    def test_ui_message_resolves_flow_element_user_and_time(self):
        path = self.parsed(kind="ui_message", flow_api_name=None, error_element=None, org_id=None,
                           running_user_id=None, trigger_record_id=None, trigger_object=None, received_utc=None,
                           interviews=None, element_type_hint="recordUpdates",
                           signature="Opportunity | Closed Won | Update Account|?|FIELD_CUSTOM_VALIDATION_EXCEPTION")
        code, ev = run([path, "--target-org", "demo"], FakeOrg())
        self.assertEqual(code, 0)
        self.assertIn("names no org", ev["org_check"])
        self.assertEqual(ev["flow_resolution"]["flow_api_name"], "Opp_Closed_Won_Update_Account")
        # two recordUpdates without a fault path: the metadata can't pick one, FlowInterview.CurrentElement can
        self.assertEqual(ev["resolved_element"], "Update_Account")
        self.assertEqual(ev["flow"]["failing_element"]["resolved_from"], "FlowInterview.CurrentElement")
        self.assertNotIn("failing_element_candidates", ev["flow"])
        self.assertEqual(ev["resolved_signature"],
                         "Opp_Closed_Won_Update_Account|Update_Account|FIELD_CUSTOM_VALIDATION_EXCEPTION")
        self.assertEqual(ev["inferred_from_flowinterview"]["user_id"], USER)
        self.assertEqual(ev["time_anchor_utc"], "2026-12-03T09:41:07Z")

    def test_soql_escaping_and_id_guard(self):
        self.assertEqual(ce.q("O'Brien \\ x"), "O\\'Brien \\\\ x")
        self.assertIsNone(ce.safe_id("006' OR Name != '"))
        self.assertIsNone(ce.safe_id("001000000000001AAA", "005"))
        self.assertEqual(ce.safe_id("005000000000001"), "005000000000001")

    def test_parse_time_accepts_salesforce_formats(self):
        a = ce.parse_time("2026-12-03T09:41:07.000+0000")
        self.assertEqual(a, ce.parse_time("2026-12-03T09:41:07Z"))
        self.assertEqual(ce.iso(a), "2026-12-03T09:41:07Z")




class PlumbingTest(unittest.TestCase):
    def test_cmd_shim_refuses_cmd_metacharacters(self):
        with mock.patch.object(ce, "CMD_SHIM", True), mock.patch.object(ce.subprocess, "run") as run_, \
                mock.patch.dict(os.environ, {"RCA_TEST_VAR": "x"}):
            for bad in ['SELECT Id FROM X WHERE Name = \'a"b\'', "SELECT Id FROM X WHERE Name LIKE '%RCA_TEST_VAR%'",
                        "SELECT Id\nFROM X", "alias&calc"]:
                with self.assertRaises(ValueError):
                    ce.run_sf(["data", "query", "--target-org", "demo", "--query", bad], 5)
            run_.assert_not_called()

    def test_cmd_shim_allows_the_queries_the_script_builds(self):
        # LIKE patterns and flow labels with "|" are safe inside a quoted argument.
        ok = ["SELECT InterviewLabel FROM FlowInterview WHERE InterviewLabel LIKE 'Opportunity | Closed Won%' "
              "ORDER BY CreatedDate", "SELECT ApiName FROM FlowDefinitionView WHERE ApiName LIKE '%Closed_Won'"]
        with mock.patch.object(ce, "CMD_SHIM", True), mock.patch.object(ce.subprocess, "run") as run_:
            for soql in ok:
                ce.run_sf(["data", "query", "--target-org", "demo", "--query", soql], 5)
            self.assertEqual(run_.call_count, 2)

    def test_apex_frames_constructor_inner_class_and_namespace(self):
        seen = []

        def fake(org, soql, tooling=False, all_rows=False):
            seen.append(soql)
            if "Name = 'Outer' AND NamespacePrefix = null" in soql or "Name = 'Ctor' AND NamespacePrefix = null" in soql:
                return [{"Name": soql.split("Name = '")[1].split("'")[0], "Body": "a\nb\nc", "ApiVersion": 66}]
            if "Name = 'Pkg' AND NamespacePrefix = 'ns'" in soql:
                return [{"Name": "Pkg", "Body": "(hidden)"}]
            return []

        with mock.patch.object(ce, "sf_query", fake):
            out = ce.check_apex("demo", ["Class.Outer.Inner.run: line 2, column 1",
                                         "Class.Ctor.<init>: line 1, column 1",
                                         "Class.ns.Pkg.go: line 9, column 1"])
        self.assertEqual([(x.get("name"), x.get("namespace")) for x in out],
                         [("Outer", None), ("Ctor", None), ("Pkg", "ns")])
        self.assertIn(">   2  b", out[0]["code_excerpt"])
        self.assertTrue(out[2]["note"].startswith("Managed package"))



LABEL = "Opportunity | Closed Won | Update Account"


def fi(label_time, created, user=USER, element="Update_Account", label=None):
    return {"InterviewLabel": label or "%s %s" % (LABEL, label_time), "CurrentElement": element, "CreatedDate": created,
            "CreatedById": user, "CreatedBy": {"Name": "Pat Admin" if user == USER else "Sam Other"},
            "Error": "FIELD_CUSTOM_VALIDATION_EXCEPTION: Industry is required for customers."}


class ReviewRegressionTest(EvidenceTest.__bases__[0]):
    """Cases from the pre-publication code review. Each failed before its fix."""

    def setUp(self):
        EvidenceTest.setUp(self)

    def tearDown(self):
        EvidenceTest.tearDown(self)

    parsed = EvidenceTest.parsed

    def test_anchor_uses_the_first_interviews_own_row_not_the_earliest_pasted_row(self):
        # Two pasted emails. The OTHER interview failed first (09:40:00). This record was last modified at 09:40:30,
        # before its own failure at 09:41:07: its edit did not save. Anchoring on 09:40:00 said "a retry saved".
        rows = [fi("12/3/2026, 1:40 AM", "2026-12-03T09:40:00.000+0000"),
                fi("12/3/2026, 1:41 AM", "2026-12-03T09:41:07.000+0000")]
        path = self.parsed(interviews=[{"interview_label": LABEL + " 12/3/2026, 1:41 AM", "running_user_id": USER},
                                       {"interview_label": LABEL + " 12/3/2026, 1:40 AM", "running_user_id": USER}])
        _, ev = run([path, "--target-org", "demo"], FakeOrg(fi_rows=rows, last_modified="2026-12-03T09:40:30.000+0000"))
        self.assertEqual(ev["time_anchor_utc"], "2026-12-03T09:41:07Z")
        self.assertIn("did NOT save", ev["trigger_record"]["edit_verdict"])

    def test_same_label_rows_of_other_users_are_not_used(self):
        rows = [fi("12/3/2026, 1:41 AM", "2026-12-03T09:41:02.000+0000", user="005000000000002AAA"),
                fi("12/3/2026, 1:41 AM", "2026-12-03T09:41:07.000+0000")]
        _, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg(fi_rows=rows))
        self.assertEqual(ev["time_anchor_utc"], "2026-12-03T09:41:07Z")
        self.assertIn("exact to the second", ev["time_anchor_source"])

    def test_scheduled_flow_gets_no_rollback_or_edit_verdict(self):
        _, ev = run([self.parsed(), "--target-org", "demo"], FakeOrg(trigger_type="Scheduled", trigger=None))
        self.assertEqual(ev["save_mode"], "unknown")
        self.assertNotIn("edit_verdict", ev["trigger_record"])
        _, ev = run([self.parsed(), "--target-org", "demo"],
                    FakeOrg(trigger_type="Scheduled", trigger=None, record_exists=False))
        self.assertTrue(ev["trigger_record"]["verdict"].startswith("missing: cause unknown"))

    def test_create_and_update_flow_reads_record_prior(self):
        path = self.parsed(record_prior=True)
        _, ev = run([path, "--target-org", "demo"], FakeOrg(trigger="CreateAndUpdate", record_exists=False))
        self.assertEqual(ev["save_mode"], "update")
        self.assertTrue(ev["trigger_record"]["verdict"].startswith("missing: hard-deleted"))
        _, ev = run([self.parsed(record_prior=False), "--target-org", "demo"],
                    FakeOrg(trigger="CreateAndUpdate", record_exists=False))
        self.assertTrue(ev["trigger_record"]["verdict"].startswith("never committed"))

    def test_fault_alert_missing_record_is_not_a_rollback(self):
        path = self.parsed(kind="fault_alert", interviews=None, fault_handled=True)
        _, ev = run([path, "--target-org", "demo"], FakeOrg(trigger="Create", record_exists=False))
        self.assertTrue(ev["trigger_record"]["verdict"].startswith("missing: deleted after the save"))

    def test_history_like_is_unescaped_and_longer_labels_are_dropped(self):
        rows = [fi(None, "2026-12-03T09:30:00.000+0000", user="005000000000002AAA",
                   label=LABEL + " Extra 12/3/2026, 1:30 AM"),
                fi("12/3/2026, 1:41 AM", "2026-12-03T09:41:07.000+0000")]
        fake = FakeOrg(fi_rows=rows, meta_patch=lambda m: m.update(interviewLabel="My_Flow Label {!$Flow.CurrentDateTime}"))
        rows[1]["InterviewLabel"] = "My_Flow Label 12/3/2026, 1:41 AM"
        _, ev = run([self.parsed(interviews=None), "--target-org", "demo"], fake)
        like = [q for q in fake.seen if "InterviewLabel LIKE" in q][0]
        self.assertIn("LIKE 'My_Flow Label%'", like)
        self.assertIn("LIMIT", like)
        self.assertEqual(ev["failure_history"]["same_signature"], 1)

    def test_ui_message_element_comes_from_flowinterview(self):
        def patch(m):
            m["recordUpdates"][1]["faultConnector"] = {"targetReference": "Log"}  # metadata guess: Update_Account
        rows = [fi("12/3/2026, 1:41 AM", "2026-12-03T09:41:07.000+0000", element="Stamp_Close")]
        path = self.parsed(kind="ui_message", flow_api_name="Opp_Closed_Won_Update_Account", error_element=None,
                           org_id=None, interviews=None, element_type_hint="recordUpdates", received_utc=None,
                           running_user_id=None, trigger_record_id=None)
        _, ev = run([path, "--target-org", "demo"], FakeOrg(fi_rows=rows, meta_patch=patch))
        self.assertEqual(ev["resolved_element"], "Stamp_Close")
        self.assertIn("metadata guess was Update_Account", ev["element_note"])
        self.assertEqual(ev["resolved_signature"].split("|")[1], "Stamp_Close")

    def test_other_interviews_of_an_update_flow_get_their_own_verdicts(self):
        other, gone = "006000000000002AAA", "006000000000003AAA"
        rows = [fi("12/3/2026, 1:41 AM", "2026-12-03T09:41:07.000+0000"),
                fi("12/3/2026, 1:42 AM", "2026-12-03T09:42:10.000+0000")]
        path = self.parsed(trigger_record_ids=["006000000000001AAA", other, gone], interviews=[
            {"interview_label": LABEL + " 12/3/2026, 1:41 AM", "trigger_record_id": "006000000000001AAA",
             "running_user_id": USER},
            {"interview_label": LABEL + " 12/3/2026, 1:42 AM", "trigger_record_id": other, "running_user_id": USER},
            {"interview_label": LABEL + " 12/3/2026, 1:43 AM", "trigger_record_id": gone, "running_user_id": USER}])
        _, ev = run([path, "--target-org", "demo"],
                    FakeOrg(fi_rows=rows, others={other: "2026-12-03T09:50:00.000+0000", gone: None}))
        oir = ev["other_interview_records"]
        self.assertEqual(oir["missing"], [gone])
        self.assertNotIn("rolled_back", oir)
        self.assertIn("modified after the failure", oir["edit_verdicts"][other])

    def test_received_time_window_is_one_sided(self):
        # The email arrived 09:44:00; a retry saved at 09:41:40, possibly after the failure: not "did NOT save".
        path = self.parsed(interviews=None, received_utc="2026-12-03T09:44:00Z")
        _, ev = run([path, "--target-org", "demo"], FakeOrg(fi_rows=[], last_modified="2026-12-03T09:41:40.000+0000"))
        self.assertTrue(ev["trigger_record"]["edit_verdict"].startswith("Inconclusive"))
        _, ev = run([path, "--target-org", "demo"], FakeOrg(fi_rows=[], last_modified="2026-12-03T09:44:30.000+0000"))
        self.assertIn("modified after the failure", ev["trigger_record"]["edit_verdict"])

    def test_validation_rule_match_survives_dml_prefix_and_field_suffix(self):
        rules = [{"Id": "03d000000000003", "ValidationName": "Close_Date", "ErrorMessage": "Enter a close date.",
                  "EntityDefinition": {"QualifiedApiName": "Opportunity"}}]
        for msg in ("Enter a close date.: [CloseDate]",
                    "Update failed. First exception on row 0; first error: FIELD_CUSTOM_VALIDATION_EXCEPTION, "
                    "Enter a close date.: [CloseDate]"):
            _, ev = run([self.parsed(error_message=msg), "--target-org", "demo"], FakeOrg(rules=rules))
            self.assertEqual([m["name"] for m in ev["validation_rules"]["matches"]], ["Close_Date"], msg)

    def test_namespaced_flow_is_queried_by_namespace(self):
        fake = FakeOrg()
        run([self.parsed(flow_api_name="acme__Opp_Sync"), "--target-org", "demo"], fake)
        self.assertTrue(any("DeveloperName = 'Opp_Sync' AND NamespacePrefix = 'acme'" in q for q in fake.seen))


class TimeParsingTest(unittest.TestCase):
    def test_locale_decides_day_or_month_first(self):
        p = {"start_time_local": "12/03/2026, 19:57"}
        self.assertIsNone(ce.time_anchor(p, "UTC")[0])  # ambiguous without a locale
        self.assertEqual(ce.iso(ce.time_anchor(p, "UTC", "en_US")[0]), "2026-12-03T19:57:00Z")
        self.assertEqual(ce.iso(ce.time_anchor(p, "UTC", "en_GB")[0]), "2026-03-12T19:57:00Z")

    def test_formats_without_a_comma(self):
        for s, want in (("03.12.2026 19:57", "2026-12-03T19:57:00Z"), ("2026-12-03 19:57", "2026-12-03T19:57:00Z"),
                        ("12/3/2026 7:57 PM", "2026-12-03T19:57:00Z")):
            t, how, kind = ce.time_anchor({"start_time_local": s}, "UTC", "en_US" if "PM" in s else "de_DE")
            self.assertEqual((ce.iso(t), kind), (want, "start"), s)

    def test_mail_header_date(self):
        self.assertEqual(ce.iso(ce.parse_time("Thu, 03 Dec 2026 17:58:02 +0000")), "2026-12-03T17:58:02Z")



class ReportOrg(FakeOrg):
    """FakeOrg plus the queries of the user-report path."""

    def __init__(self, failures=None, users=None, assignments=None, perm_rows=None, **kw):
        FakeOrg.__init__(self, **kw)
        self.failures = failures if failures is not None else []
        self.users = users  # None: FakeOrg's one user
        self.assignments = assignments or []
        self.perm_rows = perm_rows

    def __call__(self, org, soql, tooling=False, all_rows=False):
        s = soql
        if "FROM FlowInterview" in s and "CreatedDate >=" in s:
            self.seen.append(s)
            rows = sorted(self.failures, key=lambda x: x["CreatedDate"])
            return rows[::-1] if "DESC" in s else rows
        if self.users is not None and "FROM User WHERE" in s and "Id = " not in s:
            self.seen.append(s)
            return self.users
        if "FROM PermissionSetAssignment WHERE AssigneeId" in s and "ObjectPermissions" not in s:
            self.seen.append(s)
            return self.assignments
        if "FROM ObjectPermissions" in s and self.perm_rows is not None:
            self.seen.append(s)
            return self.perm_rows
        if "FROM FlowVersionView WHERE DurableId IN" in s:
            self.seen.append(s)
            return [{"DurableId": "301000000000002AAA", "FlowDefinitionViewId": "300000000000001AAA",
                     "Label": LABEL, "VersionNumber": 2},
                    {"DurableId": "301000000000009AAA", "FlowDefinitionViewId": "300000000000009AAA",
                     "Label": "Case | New | Notify", "VersionNumber": 1}]
        if "FROM FlowDefinitionView WHERE DurableId IN" in s:
            self.seen.append(s)
            return [{"DurableId": "300000000000001AAA", "ApiName": "Opp_Closed_Won_Update_Account",
                     "ProcessType": "AutoLaunchedFlow", "TriggerObjectOrEventLabel": "Opportunity"},
                    {"DurableId": "300000000000009AAA", "ApiName": "Case_New_Notify",
                     "ProcessType": "AutoLaunchedFlow", "TriggerObjectOrEventLabel": "Case"}]
        if "FROM ObjectPermissions" in s:
            self.seen.append(s)
            return [{"Parent": {"Label": "X", "IsOwnedByProfile": True, "Profile": {"Name": "Sales User"}},
                     "PermissionsRead": True, "PermissionsEdit": False}]
        if "InternalSharingModel" in s:
            self.seen.append(s)
            return [{"InternalSharingModel": "Private"}]
        if "FROM UserRecordAccess" in s:
            self.seen.append(s)
            return [{"RecordId": "006000000000001AAA", "HasReadAccess": True, "HasEditAccess": False,
                     "MaxAccessLevel": "Read"}]
        return FakeOrg.__call__(self, org, soql, tooling, all_rows)


def failure(created, version="301000000000002", element="Update_Account", code="FIELD_CUSTOM_VALIDATION_EXCEPTION",
            msg="Industry is required for customers."):
    return {"FlowVersionViewId": version, "InterviewLabel": "%s 12/3/2026" % LABEL, "CurrentElement": element,
            "CreatedDate": created, "CreatedById": USER, "CreatedBy": {"Name": "Pat Admin"},
            "Error": "This error occurred when the flow tried to update records: %s: %s" % (code, msg)}


class UserReportEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["SF_RCA_DATA"] = self.tmp

    def tearDown(self):
        os.environ.pop("SF_RCA_DATA", None)
        shutil.rmtree(self.tmp)

    def report(self, **kw):
        d = {"kind": "user_report", "exception_code": "USER_REPORTED", "flow_label": None, "flow_api_name": None,
             "error_element": None, "error_message": "Industry is required for customers.",
             "trigger_object": "Opportunity", "trigger_record_id": "006000000000001AAA",
             "user_text": "I closed the deal and got an error saying Industry is required for customers.",
             "access_issue": False, "signature": "?|?|USER_REPORTED"}
        d.update(kw)
        path = os.path.join(self.tmp, "report.json")
        with open(path, "w") as f:
            json.dump(d, f)
        return path

    def test_who_and_when_find_the_failure_and_its_verdict(self):
        fails = [failure("2026-12-03T09:41:07.000+0000"),
                 failure("2026-12-03T09:43:00.000+0000", version="301000000000009", element="Create_Task",
                         code="INVALID_CROSS_REFERENCE_KEY", msg="owner cannot be blank")]
        fake = ReportOrg(failures=fails, last_modified="2026-12-03T09:40:00.000+0000")
        _, ev = run([self.report(), "--target-org", "demo", "--user-id", USER, "--time-utc", "2026-12-03T10:00:00Z"],
                    fake)
        uf = ev["user_failures"]
        self.assertEqual(len(uf["failures"]), 2)
        self.assertEqual(uf["picked"], 0)  # the one whose message matches what the user reported
        self.assertEqual(ev["resolved_signature"],
                         "Opp_Closed_Won_Update_Account|Update_Account|FIELD_CUSTOM_VALIDATION_EXCEPTION")
        self.assertEqual(ev["time_anchor_utc"], "2026-12-03T09:41:07Z")  # the failure, not the reported time
        self.assertIn("did NOT save", ev["trigger_record"]["edit_verdict"])
        self.assertTrue(any("CreatedById = '%s'" % USER in q for q in fake.seen))

    def test_several_failures_and_no_matching_message_pick_nothing(self):
        fails = [failure("2026-12-03T09:41:07.000+0000"),
                 failure("2026-12-03T09:43:00.000+0000", version="301000000000009", element="Create_Task",
                         code="INVALID_CROSS_REFERENCE_KEY", msg="owner cannot be blank")]
        _, ev = run([self.report(error_message="it broke", user_text="it broke"), "--target-org", "demo",
                     "--user-id", USER, "--time-utc", "2026-12-03T10:00:00Z"], ReportOrg(failures=fails))
        self.assertNotIn("picked", ev["user_failures"])
        self.assertIn("ask the user which one", ev["user_failures"]["note"])
        self.assertNotIn("resolved_signature", ev)

    def test_missing_facts_become_questions(self):
        _, ev = run([self.report(), "--target-org", "demo"], ReportOrg())
        self.assertIn("the user (--user", ev["user_report_todo"])
        self.assertIn("roughly when (--time-utc)", ev["user_report_todo"])
        self.assertNotIn("user_failures", ev)

    def test_validation_rule_found_from_the_users_words(self):
        rules = [{"Id": "03d000000000002", "ValidationName": "Industry_Needed",
                  "ErrorMessage": "Industry is required for customers.",
                  "EntityDefinition": {"QualifiedApiName": "Account"}}]
        path = self.report(error_message="no idea", message_candidates=[])
        _, ev = run([path, "--target-org", "demo"], ReportOrg(rules=rules))
        self.assertEqual([m["name"] for m in ev["validation_rules"]["matches"]], ["Industry_Needed"])

    def test_access_report_checks_the_users_permissions_not_flows(self):
        fake = ReportOrg()
        path = self.report(exception_code="INSUFFICIENT_ACCESS", access_issue=True, error_message="Insufficient Privileges")
        _, ev = run([path, "--target-org", "demo", "--user-id", USER, "--time-utc", "2026-12-03T10:00:00Z"], fake)
        ua = ev["user_access"]
        self.assertEqual(ua["object_permissions"]["Read"], ["profile Sales User"])
        self.assertEqual(ua["object_permissions"]["Edit"], "NOT GRANTED")
        self.assertEqual((ua["org_wide_default"], ua["record_access"]["MaxAccessLevel"]), ("Private", "Read"))
        # A flow can also fail on access: the failure search still runs when the time is known.
        self.assertTrue(any("FROM FlowInterview" in q and "CreatedDate >=" in q for q in fake.seen))
        self.assertNotIn("roughly when", ev.get("user_report_todo") or "")  # access needs no time

    def test_access_report_flags_session_sets_outdated_groups_and_objects_without_permissions(self):
        fake = ReportOrg(perm_rows=[], assignments=[
            {"PermissionSet": {"Label": "Deal Desk", "HasActivationRequired": True}, "PermissionSetGroup": None},
            {"PermissionSet": {"Label": "g"}, "PermissionSetGroup": {"MasterLabel": "Sales Bundle",
                                                                    "Status": "Outdated"}}])
        path = self.report(exception_code="INSUFFICIENT_ACCESS", access_issue=True, trigger_object="Task",
                           trigger_record_id="00T000000000001AAA", error_message="Insufficient Privileges")
        _, ev = run([path, "--target-org", "demo", "--user-id", USER], fake)
        ua = ev["user_access"]
        self.assertIn("No ObjectPermissions rows", ua["object_permissions"])
        self.assertTrue(any("session activation" in f for f in ua["assignment_flags"]))
        self.assertTrue(any("Outdated" in f for f in ua["assignment_flags"]))

    def test_unknown_user_is_reported_and_nothing_is_searched_or_picked(self):
        fake = ReportOrg(users=[], failures=[failure("2026-12-03T09:41:07.000+0000")])
        _, ev = run([self.report(), "--target-org", "demo", "--user", "Nobody Here", "--time-utc",
                     "2026-12-03T10:00:00Z"], fake)
        self.assertEqual(ev["user_lookup"]["candidates"], [])
        self.assertNotIn("user_failures", ev)
        self.assertNotIn("resolved_signature", ev)
        self.assertIn("the user (--user", ev["user_report_todo"])

    def test_ambiguous_user_lists_candidates(self):
        two = [{"Id": USER, "Name": "Pat Admin", "Username": "a@example.com", "IsActive": True},
               {"Id": "005000000000002AAA", "Name": "Pat Admin", "Username": "b@example.com", "IsActive": True}]
        _, ev = run([self.report(), "--target-org", "demo", "--user", "Pat Admin", "--time-utc",
                     "2026-12-03T10:00:00Z"], ReportOrg(users=two, failures=[failure("2026-12-03T09:41:07.000+0000")]))
        self.assertEqual(len(ev["user_lookup"]["candidates"]), 2)
        self.assertNotIn("user_failures", ev)

    def test_one_active_user_among_namesakes_is_taken(self):
        two = [{"Id": USER, "Name": "Pat Admin", "Username": "a@example.com", "IsActive": True},
               {"Id": "005000000000002AAA", "Name": "Pat Admin", "Username": "b@example.com", "IsActive": False}]
        _, ev = run([self.report(), "--target-org", "demo", "--user", "Pat Admin", "--time-utc",
                     "2026-12-03T10:00:00Z"], ReportOrg(users=two, failures=[failure("2026-12-03T09:41:07.000+0000")]))
        self.assertEqual(ev["user_failures"]["picked"], 0)
        self.assertIn("only active one", ev["user_lookup"]["note"])

    def test_without_a_user_a_fitting_failure_is_only_a_candidate(self):
        _, ev = run([self.report(), "--target-org", "demo", "--time-utc", "2026-12-03T10:00:00Z"],
                    ReportOrg(failures=[failure("2026-12-03T09:41:07.000+0000")]))
        uf = ev["user_failures"]
        self.assertNotIn("picked", uf)
        self.assertEqual(uf["candidate"], 0)
        self.assertEqual(uf["user_id"], "any user")
        self.assertNotIn("resolved_signature", ev)

    def test_a_single_failure_with_another_message_is_not_picked(self):
        fails = [failure("2026-12-03T09:43:00.000+0000", version="301000000000009", element="Create_Task",
                         code="INVALID_CROSS_REFERENCE_KEY", msg="owner cannot be blank")]
        _, ev = run([self.report(), "--target-org", "demo", "--user-id", USER, "--time-utc",
                     "2026-12-03T10:00:00Z"], ReportOrg(failures=fails))
        uf = ev["user_failures"]
        self.assertNotIn("picked", uf)
        self.assertIs(uf["failures"][0]["match"]["message"], False)
        self.assertIn("None of the 1 flow failure", uf["note"])

    def test_the_picked_failure_gives_the_code_and_message(self):
        _, ev = run([self.report(error_message=None, message_candidates=[], user_text="it broke when I closed it"),
                     "--target-org", "demo", "--user-id", USER, "--time-utc", "2026-12-03T10:00:00Z"],
                    ReportOrg(failures=[failure("2026-12-03T09:41:07.000+0000")]))
        uf = ev["user_failures"]
        self.assertEqual(uf["picked"], 0)
        self.assertIn("only flow failure", uf["pick_basis"])
        self.assertIn("by user and time, not by record", uf["caveat"])
        self.assertEqual(ev["resolved_signature"],
                         "Opp_Closed_Won_Update_Account|Update_Account|FIELD_CUSTOM_VALIDATION_EXCEPTION")
        self.assertIn("found by user and time", ev["time_anchor_source"])

    def test_truncated_window_picks_nothing(self):
        import collect_evidence
        old = collect_evidence.USER_FAILURE_LIMIT
        collect_evidence.USER_FAILURE_LIMIT = 1
        try:
            _, ev = run([self.report(), "--target-org", "demo", "--user-id", USER, "--time-utc",
                         "2026-12-03T10:00:00Z"], ReportOrg(failures=[failure("2026-12-03T09:41:07.000+0000")]))
        finally:
            collect_evidence.USER_FAILURE_LIMIT = old
        uf = ev["user_failures"]
        self.assertIn("truncated", uf)
        self.assertNotIn("picked", uf)

    def test_validation_rule_on_another_object_is_flagged(self):
        rules = [{"Id": "03d000000000002", "ValidationName": "Industry_Needed",
                  "ErrorMessage": "Industry is required for customers.",
                  "EntityDefinition": {"QualifiedApiName": "Account"}}]
        _, ev = run([self.report(), "--target-org", "demo"], ReportOrg(rules=rules))
        self.assertIs(ev["validation_rules"]["matches"][0]["same_object_as_record"], False)

    def test_on_screen_trigger_message_resolves_the_object_from_the_trigger(self):
        class TrigOrg(ReportOrg):
            def __call__(self, org, soql, tooling=False, all_rows=False):
                if "TableEnumOrId FROM ApexTrigger WHERE Name = 'ContactTrigger'" in soql:
                    self.seen.append(soql)
                    return [{"TableEnumOrId": "Contact"}]
                return ReportOrg.__call__(self, org, soql, tooling, all_rows)
        fake = TrigOrg()
        path = self.report(kind="apex", exception_code="System.NullPointerException", apex_trigger="ContactTrigger",
                           trigger_object=None, trigger_record_id=None, stack=[], source_channel="ui")
        _, ev = run([path, "--target-org", "demo"], fake)
        self.assertEqual(ev["trigger_object"], "Contact")

    def test_user_given_by_name(self):
        fake = ReportOrg(failures=[failure("2026-12-03T09:41:07.000+0000")])
        _, ev = run([self.report(), "--target-org", "demo", "--user", "Pat Admin", "--time-utc",
                     "2026-12-03T10:00:00Z"], fake)
        self.assertEqual(ev["running_user"]["id"], USER)
        self.assertEqual(ev["user_failures"]["picked"], 0)


if __name__ == "__main__":
    unittest.main()
