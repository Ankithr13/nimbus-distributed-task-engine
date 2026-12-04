"""Review a destroy plan, explicitly approve data deletion, and verify cleanup."""

import argparse
import json

from cloud_common import BUILD, Account, approval

PLAN = BUILD / "destroy.tfplan"
TARGETS = BUILD / "cleanup-targets.json"


def assert_paused(account, targets):
    if not targets["paused"]:
        raise SystemExit("Apply the reviewed pause plan before starting cleanup.")
    routes = account.aws("apigatewayv2", "get-routes", "--api-id", targets["api_id"])["Items"]
    schedule = account.aws("scheduler", "get-schedule", "--name", targets["schedule"],
                           "--group-name", targets["schedule_group"])
    mapping = account.aws("lambda", "get-event-source-mapping", "--uuid", targets["worker_mapping"])
    if routes or schedule["State"] != "DISABLED" or mapping["State"] != "Disabled":
        raise SystemExit("Wait for API routes, scheduler, and worker mapping to become inactive.")


def empty_artifacts(account, targets):
    bucket = targets["bucket"]
    selection = ["--bucket", bucket, "--expected-bucket-owner", account.account_id]
    account.aws("s3api", "head-bucket", *selection)
    if account.aws("s3api", "get-bucket-versioning", *selection).get("Status"):
        raise SystemExit("Bucket versioning changed. Review versions and delete markers before cleanup.")
    while True:
        page = account.aws("s3api", "list-objects-v2", *selection, "--no-paginate", "--max-keys", "1000")
        items = [{"Key": item["Key"]} for item in page.get("Contents", [])]
        if not items:
            return
        if any(not item["Key"].startswith(("inputs/v1/", "results/v1/")) for item in items):
            raise SystemExit("Unexpected objects in the artifact bucket. Inspect the bucket before deletion.")
        response = account.aws("s3api", "delete-objects", *selection,
                               "--delete", json.dumps({"Objects": items, "Quiet": True}))
        if response.get("Errors"):
            raise SystemExit("S3 reported per-object deletion errors. Inspect permissions and retry.")


def verify_absence(account, targets):
    checks = [
        (("apigatewayv2", "get-api", "--api-id", targets["api_id"]), ("NotFoundException",)),
        (("s3api", "head-bucket", "--bucket", targets["bucket"], "--expected-bucket-owner", account.account_id),
         ("404", "NoSuchBucket", "NotFound")),
        (("dynamodb", "describe-table", "--table-name", targets["table"]), ("ResourceNotFoundException",)),
        (("lambda", "get-event-source-mapping", "--uuid", targets["worker_mapping"]), ("ResourceNotFoundException",)),
        (("scheduler", "get-schedule", "--name", targets["schedule"], "--group-name", targets["schedule_group"]),
         ("ResourceNotFoundException",)),
        (("scheduler", "get-schedule-group", "--name", targets["schedule_group"]), ("ResourceNotFoundException",)),
        (("cloudwatch", "get-dashboard", "--dashboard-name", targets["dashboard"]), ("DashboardNotFoundError",)),
    ]
    checks.extend((("sqs", "get-queue-attributes", "--queue-url", targets[name], "--attribute-names", "QueueArn"),
                   ("AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist")) for name in ("queue", "dead_letter"))
    checks.extend((("lambda", "get-function", "--function-name", function), ("ResourceNotFoundException",))
                  for function in targets["functions"].values())
    checks.extend((("iam", "get-role", "--role-name", role), ("NoSuchEntity",)) for role in targets["roles"])
    if targets["budget"]:
        checks.append((("budgets", "describe-budget", "--account-id", account.account_id,
                        "--budget-name", targets["budget"]), ("NotFoundException",)))
    remaining = [args[-1] for args, absent in checks if account.aws(*args, absent=absent) is not None]
    for name in targets["log_groups"]:
        groups = account.aws("logs", "describe-log-groups", "--log-group-name-prefix", name)["logGroups"]
        if any(group["logGroupName"] == name for group in groups):
            remaining.append(name)
    alarms = account.aws("cloudwatch", "describe-alarms", "--alarm-names", *targets["alarms"])
    remaining.extend(alarm["AlarmName"] for alarm in alarms["MetricAlarms"])
    if remaining:
        raise SystemExit(f"Still present, or deletion is still propagating: {', '.join(remaining)}")
    print("Confirmed absence of the recorded Nimbus resources.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "apply", "verify"])
    args = parser.parse_args()
    account = Account()
    if args.action == "verify":
        targets = json.loads(TARGETS.read_text())
        account.check_target(targets["account_id"], targets["region"])
        verify_absence(account, targets)
        return

    targets = account.resources()
    assert_paused(account, targets)
    if args.action == "plan":
        BUILD.mkdir(parents=True, exist_ok=True)
        account.tf("plan", "-destroy", "-input=false", f"-out={PLAN}", *account.variables,
                   "-var=enable_api_ingress=false", "-var=enable_dispatcher=false", "-var=enable_worker=false")
        TARGETS.write_text(json.dumps(targets, indent=2) + "\n")
        print("Review terraform -chdir=infra show build/destroy.tfplan")
        return

    if targets != json.loads(TARGETS.read_text()):
        raise SystemExit("Deployment resources changed after the destroy plan. Generate and review a new plan.")
    plan = account.read_plan(PLAN)
    actions = [change["change"]["actions"] for change in plan["resource_changes"]]
    if ["delete"] not in actions or any(action not in (["delete"], ["no-op"]) for action in actions):
        raise SystemExit("Expected a destroy-only plan.")
    approval(f"Delete Nimbus data from {targets['bucket']} and destroy the paused deployment.", "destroy", PLAN)
    empty_artifacts(account, targets)
    account.tf("apply", "-input=false", str(PLAN))
    verify_absence(account, targets)


if __name__ == "__main__":
    main()
