import unittest

from transcriber.background import prepared_id
from transcriber.supersession_qualification import qualify_supersession
from transcriber.transcript_retirement import PlanUnavailable


class SupersessionQualificationTests(unittest.TestCase):
    def setUp(self):
        self.identity = {"source_id": "home", "item_id": "book", "audio_revision": "a" * 64}
        self.parent_id = "b" * 64
        self.profile = "large-v3"
        self.old_id = "c" * 64
        self.new_id = prepared_id(self.parent_id, 0, 300000)
        self.plan = {**self.identity, "plan_digest": "d" * 64,
                     "replacement": {"parent_id": self.parent_id, "profile": self.profile},
                     "live_jobs": {"candidates": [
                         {"job_id": self.old_id, "state": "ready", "assessment": "review_only",
                          "start_ms": 0, "end_ms": 300000}]}}
        self.calls = []
        self.expected = {**self.identity, "job_id": self.new_id, "profile": self.profile,
                         "start_ms": 0, "end_ms": 300000, "prepared": True,
                         "state": "ready", "dispatch": "idle"}

    def request(self, path, authorized):
        self.calls.append((path, authorized))
        if not authorized:
            return 401, {"error": "source_credential_required"}
        if path == "/v1/jobs/" + self.new_id:
            return 200, self.expected
        return 409, {"error": "superior_transcript_available"}

    def test_all_four_server_boundary_checks(self):
        result = qualify_supersession(self.plan, self.request)
        self.assertEqual(result["verdict"], "SERVER_BOUNDARY_PASS")
        self.assertEqual(result["checks"], 4)
        self.assertEqual(result["failed_checks"], 0)
        self.assertEqual(self.calls, [
            ("/v1/jobs/" + self.old_id, True),
            ("/v1/jobs/" + self.old_id + "/transcript", True),
            ("/v1/jobs/" + self.old_id, False),
            ("/v1/jobs/" + self.new_id, True),
        ])
        self.assertFalse(result["submission_exercised"])
        self.assertFalse(result["physical_trainer_exercised"])
        self.assertFalse(result["deletion_authorized"])

    def test_wrong_prepared_binding_or_conflict_fails(self):
        for field, value in (("audio_revision", "f" * 64), ("prepared", 1),
                             ("job_id", self.old_id), ("end_ms", 299999),
                             ("state", "queued"), ("profile", "tiny")):
            with self.subTest(field=field):
                saved = self.expected[field]
                self.expected[field] = value
                result = qualify_supersession(self.plan, self.request)
                self.assertEqual(result["verdict"], "FAIL")
                self.assertEqual(result["failed_checks"], 1)
                self.expected[field] = saved
        result = qualify_supersession(self.plan, lambda path, auth: (
            (409, {"error": "job_not_ready"}) if path.endswith("/transcript")
            else self.request(path, auth)))
        self.assertEqual(result["verdict"], "FAIL")

    def test_no_comparable_windows_cannot_pass(self):
        self.plan["live_jobs"]["candidates"][0]["assessment"] = "blocked"
        result = qualify_supersession(self.plan, self.request)
        self.assertEqual(result["verdict"], "NOT_QUALIFIED_NO_COMPARABLE_WINDOWS")
        self.assertEqual(self.calls, [])

    def test_limit_is_explicitly_sampled(self):
        self.plan["live_jobs"]["candidates"].append(
            {"job_id": "e" * 64, "state": "ready", "assessment": "review_only",
             "start_ms": 300000, "end_ms": 600000})
        result = qualify_supersession(self.plan, self.request, limit=1)
        self.assertEqual(result["verdict"], "SAMPLED_SERVER_BOUNDARY_PASS")
        self.assertEqual(result["eligible_windows"], 2)
        self.assertEqual(len(result["windows"]), 1)

    def test_deadline_aborts_before_network_and_invalid_limit_rejected(self):
        with self.assertRaises(PlanUnavailable):
            qualify_supersession(self.plan, self.request, timeout=0)
        self.assertEqual(self.calls, [])
        with self.assertRaises(ValueError):
            qualify_supersession(self.plan, self.request, limit=0)
