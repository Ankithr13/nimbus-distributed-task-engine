import csv
import io
import unittest

from dataset import make_case
from measure import distribution, gate
from nimbus.emulator import Settings, clients


class DatasetTests(unittest.TestCase):
    def test_seeded_csv_has_repeatable_content_and_expected_result(self):
        payload, expected = make_case(5, 32, 271828)
        self.assertEqual((payload, expected), make_case(5, 32, 271828))
        self.assertNotEqual(payload, make_case(6, 32, 271828)[0])
        rows = list(csv.DictReader(io.StringIO(payload["csv"])))
        self.assertEqual(len(rows), 32)
        self.assertEqual(expected["count"], len(rows))
        self.assertEqual(expected["mean"], "-2.25875")

    def test_padding_is_deterministic_and_csv_size_is_bounded(self):
        payload, _ = make_case(0, 4, 1, 7)
        self.assertEqual({row["notes"] for row in csv.DictReader(io.StringIO(payload["csv"]))}, {"xxxxxxx"})
        with self.assertRaises(ValueError):
            make_case(0, 2, 1, 40_000)


class LocalEndpointTests(unittest.TestCase):
    def test_only_dynamodb_client_uses_optional_loopback_endpoint(self):
        alternate = "http://127.0.0.1:19100"
        primary = "http://127.0.0.1:19101"
        dynamo, s3, sqs = clients(Settings(primary, dynamo_endpoint=alternate))
        self.assertEqual(dynamo.meta.endpoint_url, alternate)
        self.assertEqual(s3.meta.endpoint_url, primary)
        self.assertEqual(sqs.meta.endpoint_url, primary)
        with self.assertRaises(ValueError):
            Settings(primary, dynamo_endpoint="https://dynamodb.us-east-1.amazonaws.com:443")
        with self.assertRaises(ValueError):
            Settings(None, dynamo_endpoint=alternate)


class ReportingTests(unittest.TestCase):
    def test_nearest_rank_uses_only_observed_samples(self):
        self.assertEqual(distribution([5, 40, 2, 14]), {"n": 4, "p50": 5, "p95": 40, "p99": 40})
        self.assertEqual(distribution([]), {"n": 0, "p50": None, "p95": None, "p99": None})

    def test_gate_requires_full_verification_and_independent_audit(self):
        summary = {"configured_jobs": 20, "accepted_unique": 20, "verified": 20, "accepted_unfinished": 0,
                   "resource_stop": False, "test_timed_out": False, "successful_without_object": 0,
                   "objects_without_observed_success": 0, "duplicate_terminal_success_commits": 0,
                   "audit_failed": None, "http_requests": 100, "http_failed": 0}
        self.assertTrue(gate(summary))
        self.assertFalse(gate({**summary, "verified": 19}))
        self.assertFalse(gate({**summary, "resource_stop": True}))
        self.assertFalse(gate({**summary, "timing_disrupted": True}))
        self.assertFalse(gate({**summary, "objects_without_observed_success": 1}))
        self.assertFalse(gate({**summary, "http_failed": 1}))


if __name__ == "__main__":
    unittest.main()
