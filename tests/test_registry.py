"""Known-error registry and run log. No org access needed."""
import argparse
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import registry  # noqa: E402

SIG = "Opp_Closed_Won_Update_Account|Update_Account|FIELD_CUSTOM_VALIDATION_EXCEPTION"


def upsert_args(**kw):
    base = dict(signature=SIG, code=None, source=None, root_cause=None, fix_class=None, link=None, status=None,
                fixed_on=None, verified_on=None, seen_utc=None, add_occurrences=0)
    base.update(kw)
    return argparse.Namespace(**base)


def log_args(**kw):
    base = dict(mode="single", signature=SIG, known="no", decisive="x", misled=None, confidence="high",
                tool_calls=None, correction=None)
    base.update(kw)
    return argparse.Namespace(**base)


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["SF_RCA_DATA"] = os.path.join(self.tmp, "data")

    def tearDown(self):
        os.environ.pop("SF_RCA_DATA", None)
        shutil.rmtree(self.tmp)

    def test_missing_registry_is_not_found(self):
        self.assertFalse(registry.lookup(SIG)["found"])

    def test_upsert_then_lookup_round_trips_pipes(self):
        registry.upsert(upsert_args(code="FIELD_CUSTOM_VALIDATION_EXCEPTION", source="Opp | Closed Won",
                                    root_cause="rule | blocks", seen_utc=["2026-12-03T09:41:00.000+0000"],
                                    add_occurrences=2))
        row = registry.lookup(SIG)
        self.assertTrue(row["found"])
        self.assertEqual(row["Flow / Apex"], "Opp | Closed Won")
        self.assertEqual(row["Root cause"], "rule | blocks")
        self.assertEqual(row["Occurrences"], "2")
        self.assertEqual(row["First seen"], "2026-12-03T09:41:00Z")
        self.assertEqual(row["Status"], "Open")

    def test_seen_times_normalize_before_min_max(self):
        registry.upsert(upsert_args(seen_utc=["2026-12-03T10:00:00Z"]))
        registry.upsert(upsert_args(seen_utc=["2026-12-03T09:00:00.000+0000", "2026-12-03T11:00:00+00:00"],
                                    add_occurrences=1))
        row = registry.lookup(SIG)
        self.assertEqual((row["First seen"], row["Last seen"]), ("2026-12-03T09:00:00Z", "2026-12-03T11:00:00Z"))
        self.assertEqual(row["Occurrences"], "1")

    def test_bad_status_is_refused(self):
        with self.assertRaises(SystemExit):
            registry.upsert(upsert_args(status="Done"))

    def test_label_only_signature_matches_one_row(self):
        registry.upsert(upsert_args(signature="My_Flow|Create_Member|UNABLE_TO_LOCK_ROW_FAULT_HANDLED",
                                    source="My Flow Label"))
        hit = registry.lookup("My Flow Label|?|UNABLE_TO_LOCK_ROW_FAULT_HANDLED")
        self.assertTrue(hit["found"])
        self.assertIn("matched_by", hit)
        self.assertFalse(registry.lookup("My Flow Label|?|DUPLICATE_VALUE")["found"])

    def test_log_reports_self_review_every_ten_runs(self):
        for i in range(9):
            self.assertFalse(registry.log(log_args())["self_review_due"])
        self.assertTrue(registry.log(log_args())["self_review_due"])
        self.assertEqual(len(registry.read_table(registry.log_path(), registry.LOG_COLS)), 10)


class ConcurrencyTest(unittest.TestCase):
    def test_parallel_upserts_keep_every_row(self):
        import subprocess
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "registry.py")
            env = dict(os.environ, SF_RCA_DATA=tmp)
            procs = [subprocess.Popen([sys.executable, script, "upsert", "--signature", "F%d|E|CODE" % n, "--code",
                                       "CODE", "--status", "Open"], env=env, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE) for n in range(12)]
            errs = [pr.communicate()[1] for pr in procs]
            self.assertEqual([pr.returncode for pr in procs], [0] * 12, errs)
            r = subprocess.run([sys.executable, script, "list"], env=env, capture_output=True)
            self.assertEqual(len(json.loads(r.stdout.decode("utf-8"))), 12)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
