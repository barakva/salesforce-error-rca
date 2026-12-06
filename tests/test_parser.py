"""parse_error_email.py against real demo-org messages (tests/fixtures) and synthetic shapes. No org needed.

Add a fixture and a case here whenever a new message shape shows up.
"""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import parse_error_email as p  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
VR_SIG = "RCA_Demo_Opp_Closed_Won_Update_Account|Update_Account_to_Customer|FIELD_CUSTOM_VALIDATION_EXCEPTION"
NULL_SIG = "RCA_Demo_Case_New_Notify_Account_Owner|Create_Task_for_Account_Owner|INVALID_CROSS_REFERENCE_KEY"


def parse_file(name, **kw):
    return p.parse(p.load(os.path.join(FIX, name)), **kw)


def read(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


class FlowEmailTest(unittest.TestCase):
    def test_single_interview(self):
        d = parse_file("flow-validation-email.txt")
        self.assertEqual(d["kind"], "flow")
        self.assertEqual(d["signature"], VR_SIG)
        self.assertEqual(d["interview_count"], 1)
        self.assertEqual(d["trigger_record_ids"], ["006fj00000RNwVCAA1"])
        self.assertEqual(d["trigger_object"], "Opportunity")
        self.assertEqual(d["running_user_id"], "005fj00000Tqgs5")
        self.assertEqual(d["org_id"], "00Dfj00000rDpXe")
        self.assertEqual(d["error_element_type"], "FlowRecordUpdate")
        self.assertEqual(d["error_message"], "Industry is required for direct customers")
        self.assertEqual(d["start_time_local"], "3.12.2026, 19:57")  # the user's locale, not US format

    def test_bulk_email_counts_every_interview(self):
        d = parse_file("flow-validation-bulk-email.txt")
        self.assertEqual(d["signature"], VR_SIG)
        self.assertEqual(d["interview_count"], 2)
        self.assertEqual(d["message_count"], 1)
        self.assertEqual(d["trigger_record_ids"], ["006fj00000RO7DhAAL", "006fj00000RO7FJAA1"])
        self.assertEqual(len({i["interview_guid"] for i in d["interviews"]}), 2)

    def test_null_lookup_fails_at_the_dml(self):
        d = parse_file("flow-null-email.txt")
        self.assertEqual(d["signature"], NULL_SIG)
        self.assertEqual(d["error_message"], "Assigned To ID: owner cannot be blank")
        self.assertEqual(d["salesforce_error_id"], "1696231860-635982 (-1912703564)")

    def test_html_email_matches_plain_text(self):
        plain, html_ = parse_file("flow-null-email.txt"), parse_file("flow-null-email.html")
        for k in ("signature", "trigger_record_id", "running_user_id", "interview_label", "error_message"):
            self.assertEqual(html_[k], plain[k], k)
        self.assertEqual(html_["flow_version_id"], "301fj00002M52y1")  # only in the link's href

    def test_mail_connector_json_keeps_received_time_and_sandbox_hint(self):
        d = parse_file("flow-null-email.json")
        self.assertEqual(d["signature"], NULL_SIG)
        self.assertEqual(d["received_utc"], "2026-12-03T18:05:02Z")
        self.assertTrue(d["is_sandbox_hint"])

    def test_us_format_and_curly_quotes(self):
        text = read("flow-validation-email.txt").replace('"Opportunity | Closed Won | Update Account" Flow',
                                                          "“Opportunity | Closed Won | Update Account” Flow")
        text = text.replace("3.12.2026, 19:57", "12/3/2026, 7:57 PM")
        d = p.parse(p.load_text(text))
        self.assertEqual(d["flow_label"], "Opportunity | Closed Won | Update Account")
        self.assertEqual(d["start_time_local"], "12/3/2026, 7:57 PM")


class OtherShapesTest(unittest.TestCase):
    def test_ui_message_unwraps_the_flow_trigger_code(self):
        d = parse_file("flow-validation-ui-message.txt")
        self.assertEqual(d["kind"], "ui_message")
        self.assertEqual(d["exception_code"], "FIELD_CUSTOM_VALIDATION_EXCEPTION")
        self.assertEqual(d["wrapper_code"], "CANNOT_EXECUTE_FLOW_TRIGGER")
        self.assertEqual(d["signature"], "Opportunity | Closed Won | Update Account|?|FIELD_CUSTOM_VALIDATION_EXCEPTION")
        self.assertEqual(d["element_type_hint"], "recordUpdates")
        self.assertEqual(d["error_message"], "Industry is required for direct customers")

    def test_ui_message_with_error_id_and_straight_quotes(self):
        d = p.parse(p.load_text(
            'We can\'t save this record because the "Case | New | Notify Account Owner" process failed. Give your '
            "Salesforce admin these details. This error occurred when the flow tried to create records: "
            "INVALID_CROSS_REFERENCE_KEY: Assigned To ID: owner cannot be blank. You can look up ExceptionCode values "
            "in the SOAP API Developer Guide. Error ID: 1696231860-635982 (-1912703564)"))
        self.assertEqual(d["signature"], "Case | New | Notify Account Owner|?|INVALID_CROSS_REFERENCE_KEY")
        self.assertEqual(d["element_type_hint"], "recordCreates")
        self.assertEqual(d["salesforce_error_id"], "1696231860-635982 (-1912703564)")
        self.assertIsNone(d["wrapper_code"])

    def test_apex_trigger_exception(self):
        d = parse_file("apex-npe-email.txt")
        self.assertEqual(d["kind"], "apex")
        self.assertEqual(d["signature"],
                         "RcaDemoContactTrigger: execution of BeforeInsert|Class.RcaDemoContactHandler.stamp|"
                         "System.NullPointerException")
        self.assertEqual(d["stack"], ["Class.RcaDemoContactHandler.stamp: line 7, column 1",
                                      "Trigger.RcaDemoContactTrigger: line 2, column 1"])
        self.assertEqual(d["apex_trigger"], "RcaDemoContactTrigger")
        self.assertEqual(d["trigger_event"], "BeforeInsert")
        self.assertEqual((d["running_user_id"], d["org_id"]), ("005fj00000Tqgs5", "00Dfj00000rDpXe"))

    def test_apex_dml_exception_exposes_the_inner_status_code(self):
        d = parse_file("apex-dml-email.txt")
        self.assertEqual(d["apex_entry"], "RcaDemoAccountSync")
        self.assertEqual(d["exception_code"], "System.DmlException")
        self.assertEqual(d["dml_status_code"], "FIELD_CUSTOM_VALIDATION_EXCEPTION")
        self.assertIn("001fj00002M5zDFAAZ", d["error_record_ids"])

    def test_fault_alert(self):
        d = parse_file("fault-alert.txt")
        self.assertEqual(d["kind"], "fault_alert")
        self.assertEqual(d["signature"], VR_SIG + "_FAULT_HANDLED")
        self.assertEqual((d["trigger_object_label"], d["trigger_record_id"]), ("Opportunity", "006fj00000RNwVCAA1"))
        self.assertEqual(d["error_record_ids"], ["001fj00002M5zDFAAZ"])

    def test_unrecognized_text_is_a_user_report_not_dropped(self):
        d = p.parse(p.load_text("Something went wrong, please try again later."))
        self.assertEqual((d["kind"], d["exception_code"]), ("user_report", "USER_REPORTED"))
        self.assertIn("Something went wrong", d["error_message"])


class MultiMessageTest(unittest.TestCase):
    def test_several_pasted_messages_group_by_signature(self):
        paste = "\n\n".join([read("flow-validation-email.txt"), read("flow-null-email.txt"),
                             read("flow-validation-bulk-email.txt")])
        d = p.parse(p.load_text(paste))
        self.assertEqual(d["pasted_message_count"], 3)
        self.assertEqual(d["signature"], VR_SIG)  # the largest group
        self.assertEqual(d["interview_count"], 3)
        self.assertEqual(d["message_count"], 2)
        self.assertEqual([(o["signature"], o["interviews"]) for o in d["other_signatures"]], [(NULL_SIG, 1)])
        self.assertNotIn("mixed_orgs_note", d)
        other = p.parse(p.load_text(paste), signature=NULL_SIG)
        self.assertEqual(other["trigger_record_ids"], ["500fj00002uAanRAAS"])
        with self.assertRaises(SystemExit):
            p.parse(p.load_text(paste), signature="nope|?|X")




class ReviewRegressionTest(unittest.TestCase):
    def test_ui_message_quoting_a_trigger_error_stays_a_ui_message(self):
        text = ('We can\'t save this record because the "Case | New | Notify" process failed. Give your Salesforce '
                'admin these details. CANNOT_INSERT_UPDATE_ACTIVATE_ENTITY: RcaDemoContactTrigger: execution of '
                'BeforeInsert\ncaused by: System.NullPointerException: Attempt to de-reference a null object\n'
                'Error ID: 123456789-12345 (-987654321)')
        self.assertEqual(p.parse(p.load_text(text))["kind"], "ui_message")

    def test_fault_alert_quoting_a_trigger_error_stays_a_fault_alert(self):
        text = ("Flow: Case New Notify\nFlow API Name: Case_New_Notify\nElement: Create_Task\n"
                "Case: 500000000000001AAA\nError: CANNOT_INSERT_UPDATE_ACTIVATE_ENTITY: T: execution of "
                "AfterInsert caused by: System.NullPointerException: x")
        self.assertEqual(p.parse(p.load_text(text))["kind"], "fault_alert")

    def test_two_fault_alerts_with_subjects_are_split(self):
        one = read("fault-alert.txt")
        d = p.parse(p.load_text(one + "\n\n" + one))
        self.assertEqual(d["pasted_message_count"], 2)

    def test_two_bare_fault_alerts_are_split(self):
        bare = "\n".join(x for x in read("fault-alert.txt").splitlines() if not x.lower().startswith("subject:"))
        self.assertNotIn("Flow error:", bare)
        d = p.parse(p.load_text(bare + "\n\n" + bare))
        self.assertEqual((d["kind"], d["pasted_message_count"], d["interview_count"]), ("fault_alert", 2, 2))

    def test_mixed_org_paste_is_grouped_per_org(self):
        a = read("flow-validation-email.txt")
        b = a.replace("00Dfj00000rDpXe", "00D000000000009")
        d = p.parse(p.load_text(a + "\n\n" + b))
        self.assertEqual(d["interview_count"], 1)
        self.assertIn("mixed_orgs_note", d)
        self.assertEqual(len(d["other_signatures"]), 1)
        other = p.parse(p.load_text(a + "\n\n" + b), org_id="00D000000000009")
        self.assertEqual(other["org_id"][:15], "00D000000000009")

    def test_apex_dml_signature_names_the_status_code(self):
        d = p.parse(p.load(os.path.join(FIX, "apex-dml-email.txt")))
        self.assertTrue(d["signature"].endswith("System.DmlException:" + d["dml_status_code"]), d["signature"])

    def test_non_ascii_output_survives_a_cp1252_console(self):
        src = os.path.join(os.path.dirname(FIX), "..", "scripts", "parse_error_email.py")
        text = read("flow-validation-email.txt").replace("Demo Admin", "Zoë 日本 Admin")
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        r = subprocess.run([sys.executable, src, "-"], input=text.encode("utf-8"), capture_output=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("日本", json.loads(r.stdout.decode("utf-8"))["running_user_name"])

    def test_apex_email_wrapping_a_flow_failure_stays_apex(self):
        d = parse_file("apex-wraps-flow-email.txt")
        self.assertEqual(d["kind"], "apex")
        self.assertEqual(d["org_id"], "00Dfj00000rDpXe")
        self.assertEqual(d["dml_status_code"], "FIELD_CUSTOM_VALIDATION_EXCEPTION")
        self.assertEqual(d["dml_wrapper_code"], "CANNOT_EXECUTE_FLOW_TRIGGER")
        self.assertEqual(d["wrapped_flow_label"], "Opportunity | Closed Won | Update Account")

    def test_subject_line_and_mail_headers_stay_with_their_message(self):
        body = read("flow-validation-email.txt")
        subj = 'Subject: Sandbox: An error occurred with your "Opportunity | Closed Won | Update Account" flow\n\n'
        outlook = "From: Salesforce <noreply@example.com>\nSent: Thursday, December 3, 2026 7:58 PM\nTo: Demo Admin\n"
        for paste in (subj + body, outlook + subj + body):
            d = p.parse(p.load_text(paste))
            self.assertEqual((d["signature"], d["pasted_message_count"], d["other_signatures"]), (VR_SIG, 1, []))

    def test_last_error_block_wins(self):
        text = ("Error Occurred: FIELD_CUSTOM_VALIDATION_EXCEPTION: handled earlier\n"
                "Error Occurred: REQUIRED_FIELD_MISSING: Required fields are missing: [Name]")
        self.assertEqual(p.find_exception(text)[0], "REQUIRED_FIELD_MISSING")

    def test_wrapper_only_code_falls_back_to_the_flow_error(self):
        text = ("CANNOT_EXECUTE_FLOW_TRIGGER: The flow failed to access the value for "
                "Get_Account.Owner.Email because it hasn't been set or assigned.")
        self.assertEqual(p.find_exception(text)[0], "FLOW_NULL_REFERENCE")

    def test_record_prior_marks_an_update_run(self):
        self.assertTrue(parse_file("flow-validation-email.txt")["record_prior"])
        self.assertFalse(parse_file("flow-null-email.txt")["record_prior"])



class ReviewV02RegressionTest(unittest.TestCase):
    """Cases a critical review of 0.2.0 found: each one once gave a wrong signature, record, user or message."""

    def test_email_pasted_with_its_bare_subject_line_stays_a_flow_email(self):
        text = 'Sandbox: An Error Occurred with Your "Opportunity | Closed Won | Update Account" Flow\nInbox\n\n' + \
            read("flow-validation-email.txt")
        d = p.parse(p.load_text(text))
        self.assertEqual(d["kind"], "flow")
        self.assertEqual(d["signature"], p.parse(p.load_text(read("flow-validation-email.txt")))["signature"])

    def test_forwarded_email_keeps_its_signature(self):
        body = read("flow-validation-email.txt")
        text = ("---------- Forwarded message ---------\nFrom: Salesforce <noreply@example.com>\n"
                "Date: Thu, Dec 3, 2026 at 7:57 PM\nSubject: An Error Occurred with Your Flow\n"
                "To: <admin@example.com>\n\n" + body)
        self.assertEqual(p.parse(p.load_text(text))["signature"], p.parse(p.load_text(body))["signature"])

    def test_trigger_inside_a_queueable_dml_keeps_the_queueable_as_entry(self):
        d = p.parse(p.load_text(
            "Apex script unhandled exception by user/organization: 005000000000001/00D000000000001\n\n"
            "Failed to process Queueable job for class 'AccountSync' for job ID 707000000000001.\n\n"
            "caused by: System.DmlException: Update failed. First exception on row 0 with id 001000000000001AAA; "
            "first error: CANNOT_INSERT_UPDATE_ACTIVATE_ENTITY, AccountTrigger: execution of AfterUpdate caused by: "
            "System.NullPointerException: Attempt to de-reference a null object: Class.AccountHandler.run: line 4, "
            "column 1: []\n\nClass.AccountSync.execute: line 12, column 1\n"))
        self.assertEqual((d["kind"], d["apex_entry"]), ("apex", "AccountSync"))
        self.assertNotEqual(d.get("source_channel"), "ui")

    def test_queueable_without_user_line_is_not_an_on_screen_error(self):
        d = p.parse(p.load_text(
            "Failed to process Queueable job for class 'AccountSync' for job ID 707000000000001.\n\n"
            "caused by: System.DmlException: Update failed. First exception on row 0 with id 001000000000001AAA; "
            "first error: FIELD_CUSTOM_VALIDATION_EXCEPTION, Industry is required.: [Industry]\n\n"
            "Class.AccountSync.execute: line 12, column 1\n"))
        self.assertEqual(d["kind"], "apex")
        self.assertNotEqual(d.get("source_channel"), "ui")

    def test_curly_and_single_quotes_give_the_message(self):
        for text in ("Hi, I can\u2019t close this deal, it\u2019s been failing. The error says \u201cIndustry is "
                     "required for direct customers.\u201d on 006fj00000RNwVCAA1",
                     "I got an error saying 'Industry is required for direct customers.' when closing "
                     "006fj00000RNwVCAA1"):
            d = p.parse(p.load_text(text))
            self.assertEqual(d["error_message"], "Industry is required for direct customers.", text)
            self.assertEqual(d["trigger_record_id"], "006fj00000RNwVCAA1")

    def test_id_like_words_are_not_records(self):
        d = p.parse(p.load_text("Closing the Q3Renewal2026Promo deal for AcmeCorp2026Q4 failed with an error "
                                "saying Industry is required for direct customers."))
        self.assertIsNone(d["trigger_record_id"])
        self.assertEqual(d["error_message"], "Industry is required for direct customers.")

    def test_cross_reference_id_is_not_the_reporter_and_not_an_access_flag(self):
        d = p.parse(p.load_text('Dana says: when I change the owner I get "insufficient access rights on '
                                'cross-reference id: 005fj00000TuReM"'))
        self.assertIsNone(d["running_user_id"])
        self.assertFalse(d["access_issue"])

    def test_bare_code_typed_by_a_user(self):
        d = p.parse(p.load_text("It said INSUFFICIENT_ACCESS_ON_CROSS_REFERENCE_ENTITY, insufficient access rights "
                                "on cross-reference id"))
        self.assertEqual(d["exception_code"], "INSUFFICIENT_ACCESS_ON_CROSS_REFERENCE_ENTITY")
        self.assertEqual(d["error_message"], "insufficient access rights on cross-reference id")

    def test_admin_note_before_a_ui_message_gives_the_record(self):
        d = p.parse(p.load_text("Dana got this on 006fj00000RNwVCAA1 at 18:00 UTC:\n\n" + read("flow-validation-ui-message.txt")))
        self.assertEqual(d["kind"], "ui_message")
        self.assertEqual(d["trigger_record_id"], "006fj00000RNwVCAA1")

    def test_invalid_18_char_checksum_is_not_an_id(self):
        self.assertTrue(p.valid_sf_id("006fj00000RNwVCAA1"))
        self.assertFalse(p.valid_sf_id("006fj00000RNwVCAAA"))
        self.assertTrue(p.valid_sf_id("006fj00000RNwVC"))


class UserReportTest(unittest.TestCase):
    """What users send: their own words, the trigger message they see, a screen flow's fault screen."""

    def test_user_description_yields_record_message_and_no_fake_flow(self):
        d = parse_file("user-report.txt")
        self.assertEqual((d["kind"], d["exception_code"]), ("user_report", "USER_REPORTED"))
        self.assertEqual((d["trigger_object"], d["trigger_record_id"]), ("Opportunity", "006fj00000RNwVCAA1"))
        self.assertEqual(d["error_message"], "Industry is required for direct customers.")
        self.assertIsNone(d["flow_api_name"])
        self.assertFalse(d["access_issue"])

    def test_access_wording_is_flagged(self):
        d = p.parse(p.load_text('Dana: I can\'t open 006fj00000RNwVCAA1, it says "Insufficient Privileges"'))
        self.assertEqual((d["exception_code"], d["access_issue"]), ("INSUFFICIENT_ACCESS", True))
        self.assertEqual(d["trigger_record_id"], "006fj00000RNwVCAA1")

    def test_a_user_id_is_not_taken_for_the_record(self):
        d = p.parse(p.load_text("User 005fj00000Tqgs5 got an error on 006fj00000RNwVCAA1"))
        self.assertEqual((d["running_user_id"], d["trigger_record_id"]), ("005fj00000Tqgs5", "006fj00000RNwVCAA1"))

    def test_on_screen_trigger_error_is_apex(self):
        d = parse_file("apex-ui-message.txt")
        self.assertEqual((d["kind"], d["source_channel"]), ("apex", "ui"))
        self.assertEqual(d["apex_trigger"], "RcaDemoContactTrigger")
        self.assertEqual(d["trigger_event"], "BeforeInsert")
        self.assertEqual(d["error_message"], "Attempt to de-reference a null object")
        self.assertEqual(d["stack_top"], "Class.RcaDemoContactHandler.stamp: line 7, column 1")
        self.assertIsNone(d["org_id"])

    def test_screen_flow_fault(self):
        d = parse_file("screen-flow-fault.txt")
        self.assertEqual((d["kind"], d["exception_code"], d["flow_label"]), ("ui_message", "FLOW_UNHANDLED_FAULT", None))

    def test_users_note_before_a_message_is_kept_as_context(self):
        d = p.parse(p.load_text("Dana says she got this when closing the deal:\n\n" + read("flow-validation-ui-message.txt")))
        self.assertEqual(d["kind"], "ui_message")
        self.assertEqual(d["pasted_message_count"], 1)
        self.assertIn("Dana says", d["user_note"])
        self.assertEqual(d["other_signatures"], [])


if __name__ == "__main__":
    unittest.main()
