"""Offline checks for operator safeguards and the smoke flow."""

import base64
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cleanup
import cloud_common
import deploy
import smoke


class PlanTests(unittest.TestCase):
    def test_saved_artifact_hash_must_cover_all_three_functions(self):
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory)
            bundle = build / "nimbus.zip"
            bundle.write_bytes(b"reviewed zip")
            digest = base64.b64encode(hashlib.sha256(bundle.read_bytes()).digest()).decode()
            plan = {"planned_values": {"root_module": {"resources": [
                {"type": "aws_lambda_function", "values": {"source_code_hash": digest}} for _ in range(3)
            ]}}}
            with patch.object(cloud_common, "BUILD", build):
                cloud_common.verify_artifact(plan)
                bundle.write_bytes(b"changed zip")
                with self.assertRaisesRegex(SystemExit, "differs"):
                    cloud_common.verify_artifact(plan)

    def test_pause_rejects_an_unrelated_resource_change(self):
        plan = {"resource_changes": [
            {"address": 'aws_apigatewayv2_route.jobs["Status"]', "change": {"actions": ["delete"]}},
            {"address": "aws_scheduler_schedule.sweep", "change": {"actions": ["update"]}},
        ]}
        deploy.verify_pause(plan)
        plan["resource_changes"].append(
            {"address": "aws_s3_bucket.artifacts", "change": {"actions": ["delete", "create"]}},
        )
        with self.assertRaisesRegex(SystemExit, "unrelated change"):
            deploy.verify_pause(plan)

    def test_apply_approval_requires_an_interactive_terminal(self):
        with patch("sys.stdin.isatty", return_value=False), patch("builtins.input") as prompt, patch("builtins.print"):
            with self.assertRaisesRegex(SystemExit, "Approval"):
                cloud_common.approval("Apply the reviewed plan", "apply", Mock(read_bytes=lambda: b"plan"))
        prompt.assert_not_called()


class CleanupTests(unittest.TestCase):
    def test_bucket_cleanup_stops_at_unexpected_content(self):
        account = Mock(account_id="123456789012")
        account.aws.side_effect = [{}, {}, {"Contents": [{"Key": "unrelated.txt"}]}]
        with self.assertRaisesRegex(SystemExit, "Unexpected objects"):
            cleanup.empty_artifacts(account, {"bucket": "expected-bucket"})
        calls = [call.args for call in account.aws.call_args_list]
        self.assertTrue(all("--expected-bucket-owner" in call for call in calls))
        self.assertNotIn("delete-objects", [call[1] for call in calls])

    def test_cleanup_uses_only_the_expected_bucket_and_prefixes(self):
        account = Mock(account_id="123456789012")
        account.aws.side_effect = [{}, {}, {"Contents": [{"Key": "inputs/v1/a"}, {"Key": "results/v1/b"}]}, {}, {}]
        cleanup.empty_artifacts(account, {"bucket": "expected-bucket"})
        delete = account.aws.call_args_list[3].args
        self.assertEqual(delete[:6], ("s3api", "delete-objects", "--bucket", "expected-bucket",
                                     "--expected-bucket-owner", "123456789012"))
        self.assertIn("inputs/v1/a", delete[-1])
        self.assertIn("results/v1/b", delete[-1])


class SmokeTests(unittest.TestCase):
    def test_smoke_compares_replay_owner_and_result(self):
        job_id = "8b9d5527-f4cc-4ca8-8e77-9ec8a050b8bf"
        accepted = {"jobId": job_id}
        with patch.object(smoke, "request", side_effect=[
            (202, accepted), (202, accepted),
            (200, {"status": "SUCCEEDED", "attemptCount": 1}),
            (200, {"jobId": job_id, "result": smoke.EXPECTED}), (401, None), (404, None),
        ]) as request:
            self.assertEqual(smoke.verify_job("https://example.invalid", "scoped", "same-key", "other"),
                             {"jobId": job_id, "attempts": 1, "status": "SUCCEEDED"})
        self.assertEqual([call.kwargs["key"] for call in request.call_args_list[:2]], ["same-key", "same-key"])


if __name__ == "__main__":
    unittest.main()
