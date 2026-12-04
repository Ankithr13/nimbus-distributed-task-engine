"""Prepare and, after an interactive approval, apply a saved Nimbus plan."""

import argparse
import hashlib
import json

from cloud_common import BUILD, Account, approval, verify_artifact

PAUSE_CHANGES = {
    "aws_apigatewayv2_route.jobs", "aws_lambda_permission.gateway",
    "aws_scheduler_schedule.sweep", "aws_lambda_event_source_mapping.jobs",
}


def verify_pause(plan):
    for change in plan.get("resource_changes", []):
        if change["change"]["actions"] == ["no-op"]:
            continue
        address = change["address"].split("[", 1)[0]
        if address not in PAUSE_CHANGES:
            raise SystemExit(f"Pause plan includes an unrelated change to {address}. Review the checkout and variables.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "apply", "pause-plan", "pause-apply"])
    args = parser.parse_args()
    account = Account()
    pause = args.action.startswith("pause-")
    plan_path = BUILD / ("pause.tfplan" if pause else "deploy.tfplan")
    if args.action.endswith("plan"):
        if not (BUILD / "nimbus.zip").is_file():
            raise SystemExit("Build the Lambda zip first with python3.12 infra/scripts/package.py.")
        account.tf("init", "-input=false", "-lockfile=readonly")
        if account.tf("workspace", "show", capture=True).strip() != "default":
            raise SystemExit("Use the default Terraform workspace and one state directory per deployment.")
        if pause:
            old = account.resources()
            if old["paused"]:
                raise SystemExit("The deployment is already paused.")
        else:
            outputs = json.loads(account.tf("output", "-json", capture=True))
            if "deployment_resources" not in outputs:
                limit = account.aws("lambda", "get-account-settings")["AccountLimit"]["UnreservedConcurrentExecutions"]
                if limit < 111:
                    raise SystemExit(f"Insufficient unreserved Lambda concurrency for this plan (available {limit}, need 111).")
        flags = ["-var=enable_api_ingress=false", "-var=enable_dispatcher=false", "-var=enable_worker=false"] if pause else []
        account.tf("plan", "-input=false", f"-out={plan_path}", *account.variables, *flags)
        if pause:
            verify_pause(account.read_plan(plan_path))
        print(f"Review terraform -chdir=infra show build/{plan_path.name}")
        print(f"Plan SHA-256 {hashlib.sha256(plan_path.read_bytes()).hexdigest()}")
        return
    plan = account.read_plan(plan_path)
    verify_artifact(plan)
    if pause:
        verify_pause(plan)
    approval(f"Apply the saved {'pause' if pause else 'deployment'} plan to {account.account_id} in {account.region}.",
             "pause" if pause else "apply", plan_path)
    account.tf("apply", "-input=false", str(plan_path))


if __name__ == "__main__":
    main()
