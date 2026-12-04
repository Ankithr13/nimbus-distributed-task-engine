"""Submit and verify several distinct jobs against the local Compose API."""
import json
import os
import time
from http.client import HTTPException
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4

API = f"http://127.0.0.1:{int(os.getenv('NIMBUS_HTTP_PORT', '8765'))}"
PAYLOAD = {"operation": "csv_aggregate_v1", "column": "price",
           "csv": "product,price\nwidget,2.5\ncable,4\nmissing, \n"}
EXPECTED = {"rowCount": 3, "column": "price", "count": 2, "sum": "6.5",
            "mean": "3.25", "minimum": "2.5", "maximum": "4"}


def request(path, token, payload=None):
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if payload is not None:
        headers.update({"Content-Type": "application/json", "Idempotency-Key": f"demo-{uuid4()}"})
        data = json.dumps(payload).encode("utf-8")
    with urlopen(Request(API + path, data=data, headers=headers), timeout=5) as response:
        return response.status, json.load(response)


def main():
    token = os.environ["NIMBUS_LOCAL_TOKEN"]
    jobs = {}
    for _ in range(12):
        status, accepted = request("/v1/jobs", token, PAYLOAD)
        if status != 202 or accepted["jobId"] in jobs:
            raise RuntimeError("Expected a uniquely accepted job.")
        jobs[accepted["jobId"]] = accepted["statusUrl"]
    pending = jobs.copy()
    deadline = time.monotonic() + 30
    while pending and time.monotonic() < deadline:
        for job_id, path in tuple(pending.items()):
            status, job = request(path, token)
            if status != 200 or job["status"] == "FAILED":
                raise RuntimeError(f"Job {job_id} failed.")
            if job["status"] == "SUCCEEDED":
                status, result = request(job["resultUrl"], token)
                if status != 200 or result != {"jobId": job_id, "result": EXPECTED}:
                    raise RuntimeError(f"Unexpected result for job {job_id}.")
                del pending[job_id]
        if pending:
            time.sleep(0.25)
    if pending:
        raise RuntimeError(f"{len(pending)} jobs did not reach terminal status before the demo deadline.")
    print(json.dumps({"accepted": len(jobs), "verifiedResults": len(jobs), "sample": EXPECTED}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, HTTPException, URLError, RuntimeError) as exc:
        raise SystemExit(f"Demo failed: {exc}") from exc
