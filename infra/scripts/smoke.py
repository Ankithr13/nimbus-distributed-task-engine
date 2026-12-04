"""Run a small authenticated smoke test against the state-owned HTTPS endpoint."""

import argparse
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4

from cloud_common import terraform

PAYLOAD = {"operation": "csv_aggregate_v1", "column": "price", "csv": "product,price\nwidget,2.5\ncable,4\n"}
EXPECTED = {"rowCount": 2, "column": "price", "count": 2, "sum": "6.5",
            "mean": "3.25", "minimum": "2.5", "maximum": "4"}
RETRYABLE = {429, 500, 502, 503, 504}


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(base, path, *, token=None, body=None, key=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers.update({"Content-Type": "application/json", "Idempotency-Key": key})
    raw = json.dumps(body).encode() if body is not None else None

    for attempt in range(4):
        try:
            opener = build_opener(RejectRedirect())
            with opener.open(Request(base + path, data=raw, headers=headers), timeout=10) as reply:
                return reply.status, json.load(reply)
        except HTTPError as exc:
            if exc.code not in RETRYABLE or attempt == 3:
                return exc.code, None
        except (URLError, TimeoutError):
            if attempt == 3:
                raise RuntimeError("Nimbus HTTPS request did not complete.") from None
        time.sleep(2 ** attempt)
    raise RuntimeError("Request retry limit reached.")


def check(status, expected, operation):
    if status != expected:
        raise RuntimeError(f"{operation} returned HTTP {status}, expected {expected}.")


def verify_job(base, token, replay_key, other_token):
    code, data = request(base, "/v1/jobs", token=token, body=PAYLOAD, key=replay_key)
    check(code, 202, "Submission")
    job_id = str(UUID(data["jobId"]))
    path = f"/v1/jobs/{job_id}"

    code, replay = request(base, "/v1/jobs", token=token, body=PAYLOAD, key=replay_key)
    check(code, 202, "Idempotency replay")
    if replay["jobId"] != job_id:
        raise RuntimeError("Submission replay changed the job ID.")

    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        code, row = request(base, path, token=token)
        check(code, 200, "Status lookup")
        if row["status"] == "FAILED":
            raise RuntimeError(f"Job {job_id} failed with {row['error']['code']}.")
        if row["status"] == "SUCCEEDED":
            break
        time.sleep(5)
    else:
        raise RuntimeError(f"Job {job_id} did not finish within the smoke test deadline.")

    code, reply = request(base, f"{path}/result", token=token)
    check(code, 200, "Result lookup")
    if reply != {"jobId": job_id, "result": EXPECTED}:
        raise RuntimeError(f"Unexpected result for {job_id}.")
    check(request(base, f"{path}/result")[0], 401, "Unauthenticated result lookup")
    if other_token:
        check(request(base, f"{path}/result", token=other_token)[0], 404, "Cross-owner result lookup")
    return {"jobId": job_id, "attempts": row["attemptCount"], "status": row["status"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    token = os.getenv("NIMBUS_SMOKE_TOKEN")
    if not token:
        raise SystemExit("Set NIMBUS_SMOKE_TOKEN to a short-lived scoped access token via your shell.")
    base = terraform("output", "-raw", "api_url", capture=True).strip()
    if not re.fullmatch(r"https://[a-z0-9]+\.execute-api\.[a-z0-9-]+\.amazonaws\.com", base):
        raise SystemExit("Expected the state-owned commercial AWS API Gateway HTTPS endpoint.")
    check(request(base, "/v1/jobs", body=PAYLOAD, key=f"unauth-{uuid4()}")[0], 401, "Unauthenticated submission")
    other = os.getenv("NIMBUS_SMOKE_OTHER_TOKEN")
    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        pending = [workers.submit(verify_job, base, token, f"smoke-{uuid4()}", other) for _ in range(args.jobs)]
        records = [item.result() for item in pending]
    if len({item["jobId"] for item in records}) != args.jobs:
        raise RuntimeError("Distinct requests shared a job ID.")
    print(json.dumps({"verified": len(records), "jobs": records}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, RuntimeError) as exc:
        raise SystemExit(f"Smoke test failed. {exc}") from None
