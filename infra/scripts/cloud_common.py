"""Account and plan checks shared by the operator scripts."""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
BUILD = INFRA / "build"


def terraform(*args, capture=False, env=None):
    return subprocess.run(["terraform", f"-chdir={INFRA}", *args], check=True, text=True,
                          stdout=subprocess.PIPE if capture else None, env=env).stdout


def approval(prompt, word, plan):
    digest = hashlib.sha256(plan.read_bytes()).hexdigest()
    expected = f"{word} {digest[:16]}"
    print(f"Plan SHA-256 {digest}")
    if not sys.stdin.isatty() or input(f"{prompt}\nType '{expected}' to continue: ") != expected:
        raise SystemExit("Approval was not entered. No changes were made.")


class Account:
    def __init__(self):
        if not shutil.which("aws") or not shutil.which("terraform"):
            raise SystemExit("Install AWS CLI v2 and Terraform on PATH first.")
        self.account_id = os.getenv("NIMBUS_AWS_ACCOUNT_ID", "")
        self.region = os.getenv("NIMBUS_AWS_REGION", "us-east-1")
        self.profile = os.getenv("AWS_PROFILE", "")
        if not re.fullmatch(r"\d{12}", self.account_id) or not self.profile:
            raise SystemExit("Set NIMBUS_AWS_ACCOUNT_ID and an already authenticated AWS_PROFILE.")
        if not re.fullmatch(r"(us|eu|ap|sa|ca|me|af|il|mx)-[a-z]+-\d+", self.region):
            raise SystemExit("Set a commercial AWS region.")
        if any(os.getenv(key) for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                                          "AWS_WEB_IDENTITY_TOKEN_FILE")):
            raise SystemExit("Clear credential overrides before using the selected AWS CLI profile.")
        self.env = {**os.environ, "AWS_DEFAULT_PROFILE": self.profile, "AWS_EC2_METADATA_DISABLED": "true",
                    "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true"}
        if self.aws("sts", "get-caller-identity")["Account"] != self.account_id:
            raise SystemExit("The AWS profile resolves to a different account.")
        self.variables = [f"-var=expected_account_id={self.account_id}", f"-var=region={self.region}"]

    def aws(self, *args, absent=()):
        env = {**self.env, "AWS_MAX_ATTEMPTS": "3"}
        result = subprocess.run(
            ["aws", "--profile", self.profile, "--region", self.region, "--no-cli-pager",
             "--output", "json", *args], text=True, capture_output=True, env=env,
        )
        if result.returncode:
            match = re.search(r"An error occurred \(([^)]+)\)", result.stderr)
            if match and match[1] in absent:
                return None
            raise SystemExit(f"AWS {args[0]} {args[1]} failed. {result.stderr.strip()}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def tf(self, *args, capture=False):
        return terraform(*args, capture=capture, env=self.env)

    def resources(self):
        resources = json.loads(self.tf("output", "-json", "deployment_resources", capture=True))
        self.check_target(resources["account_id"], resources["region"])
        return resources

    def check_target(self, account_id, region):
        if (account_id, region) != (self.account_id, self.region):
            raise SystemExit("Saved deployment or plan does not match the approved account and region.")

    def read_plan(self, path):
        plan = json.loads(self.tf("show", "-json", str(path), capture=True))
        variables = plan["variables"]
        self.check_target(variables["expected_account_id"]["value"], variables["region"]["value"])
        return plan


def verify_artifact(plan):
    bundle_hash = base64.b64encode(hashlib.sha256((BUILD / "nimbus.zip").read_bytes()).digest()).decode()
    planned = [resource["values"].get("source_code_hash")
               for resource in plan["planned_values"]["root_module"]["resources"]
               if resource["type"] == "aws_lambda_function"]
    if planned != [bundle_hash] * 3:
        raise SystemExit("The packaged Lambda artifact differs from the one in the saved plan.")
