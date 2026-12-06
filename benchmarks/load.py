"""Run a bounded Locust workload with one outstanding logical job per user."""
import argparse
import csv
import json
import logging
import os
import time
from pathlib import Path
from uuid import UUID

from locust import HttpUser, task
from locust.env import Environment
from locust.exception import StopUser

import gevent
from gevent.event import Event

from dataset import make_case


JOB_COLUMNS = ("phase", "index", "logical_key", "csv_bytes", "client_started_at", "accepted_at",
               "job_id", "terminal_observed_at", "created_at", "first_claim_at", "finished_at",
               "attempts", "status", "result_verified", "outcome", "error_code")


def writer(path, columns):
    stream = path.open("w", newline="", encoding="utf-8")
    output = csv.DictWriter(stream, fieldnames=columns)
    output.writeheader()
    return stream, output


def run(args):
    token = os.environ["NIMBUS_BENCH_TOKEN"]
    phases = {"warmup": args.warmup, "measured": args.jobs}
    request_file, requests = writer(args.out / "requests.csv",
        ("phase", "index", "route", "method", "elapsed_ms", "code", "ok", "reason", "wall"))
    jobs_file, jobs = writer(args.out / "jobs.csv", JOB_COLUMNS)
    rows = {}
    trackers = {}
    ready = Event()
    phase = "warmup"
    stop = False

    def payload(reply):
        try:
            result = reply.json()
            return result if isinstance(result, dict) else {}
        except ValueError:
            return {}

    def get_id(candidate):
        if not isinstance(candidate, str):
            return None
        try:
            return candidate if str(UUID(candidate)) == candidate else None
        except ValueError:
            return None

    class Workload(HttpUser):
        def on_start(self):
            self.client.headers.update({"Authorization": f"Bearer {token}"})
            self.client.trust_env = False

        @task
        def one_job(self):
            nonlocal stop
            if stop or len(rows) >= phases[phase]:
                raise StopUser()
            index = len(rows)
            data, expected = make_case(index, args.rows, args.seed, args.padding)
            key = f"bench-{phase}-{index}"
            row = {"phase": phase, "index": index, "logical_key": key,
                   "csv_bytes": len(data["csv"].encode("ascii")), "client_started_at": time.time()}
            rows[index] = row
            counters = trackers[phase]
            counters["active"] += 1
            counters["peak"] = max(counters["active"], counters["peak"])
            try:
                self.lifecycle(index, key, row, data, expected)
            finally:
                counters["active"] -= 1
                counters["finished"] += 1
                jobs.writerow(row)
                if counters["finished"] % 250 == 0:
                    jobs_file.flush()
                    request_file.flush()
                    print(f"{phase} {counters['finished']}/{phases[phase]} clients finished", flush=True)
                if counters["finished"] == phases[phase] or (stop and counters["active"] == 0):
                    ready.set()

        def call(self, method, route, path, index, code=200, **options):
            with self.client.request(method, path, name=route, timeout=args.http_timeout,
                                     catch_response=True, context={"index": index, "phase": phase},
                                     allow_redirects=False, **options) as reply:
                body = payload(reply)
                if reply.status_code != code:
                    response_error = body.get("error")
                    reason = response_error.get("code") if isinstance(response_error, dict) else None
                    reply.failure(reason or f"HTTP_{reply.status_code}")
                elif not body:
                    reply.failure("RESPONSE_SCHEMA")
                return reply.status_code, body

        def lifecycle(self, index, key, row, data, expected):
            nonlocal stop
            row["outcome"] = "acceptance_unconfirmed"
            last_code = 0
            for attempt in range(3):
                last_code, body = self.call("POST", "submit", "/v1/jobs", index, code=202,
                                           json=data, headers={"Idempotency-Key": key})
                job_id = get_id(body.get("jobId"))
                if last_code == 202 and job_id:
                    row.update(job_id=job_id, accepted_at=time.time(), outcome="terminal_unobserved")
                    break
                if 400 <= last_code < 500 and last_code != 429:
                    row.update(outcome="rejected", error_code=f"HTTP_{last_code}")
                    return
                if attempt < 2:
                    gevent.sleep(0.25 * (attempt + 1))
            else:
                row["error_code"] = f"HTTP_{last_code}"
                return

            until = time.monotonic() + args.job_timeout
            while time.monotonic() < until:
                code, state = self.call("GET", "status", f"/v1/jobs/{job_id}", index)
                if code == 200 and state.get("jobId") == job_id:
                    row.update(status=state.get("status"), created_at=state.get("createdAt"),
                               first_claim_at=state.get("firstClaimAt"), finished_at=state.get("finishedAt"),
                               attempts=state.get("attemptCount"))
                    if row["status"] in {"SUCCEEDED", "FAILED"}:
                        row["terminal_observed_at"] = time.time()
                        break
                gevent.sleep(args.poll)
            else:
                row["error_code"] = "TERMINAL_OBSERVATION_TIMEOUT"
                return
            if row["status"] == "FAILED":
                row.update(outcome="failed", error_code=state.get("error", {}).get("code"))
                return
            row["outcome"] = "result_unverified"
            for attempt in range(3):
                code, body = self.call("GET", "result", f"/v1/jobs/{job_id}/result", index)
                if code != 200:
                    row["error_code"] = f"HTTP_{code}"
                    if attempt < 2:
                        gevent.sleep(0.25 * (attempt + 1))
                    continue
                if body != {"jobId": job_id, "result": expected}:
                    row["error_code"] = "INCORRECT_RESULT"
                    stop = True
                else:
                    row.update(outcome="verified", result_verified=True, error_code="")
                return

    def event(request_type, name, response_time, response, context, exception, **_):
        reason = str(exception) if exception else ""
        # The network library can include request metadata in exceptions. Only
        # our caller-generated codes are suitable for publishing as evidence.
        if reason and (not reason.isascii() or not reason.replace("_", "").isalnum() or len(reason) > 48):
            reason = "REQUEST_ERROR"
        requests.writerow({"phase": context["phase"], "index": context["index"], "route": name,
                           "method": request_type, "elapsed_ms": round(response_time, 3),
                           "code": getattr(response, "status_code", 0), "ok": not exception,
                           "reason": reason, "wall": time.time()})

    def write_locust(environment, phase):
        csv_fields = ("phase", "name", "method", "requests", "failures", "p50_ms", "p95_ms", "p99_ms")
        with (args.out / f"locust-{phase}.csv").open("w", newline="", encoding="utf-8") as stream:
            csv_stats = csv.DictWriter(stream, fieldnames=csv_fields)
            csv_stats.writeheader()
            entries = [environment.stats.total, *environment.stats.entries.values()]
            for entry in entries:
                csv_stats.writerow({"phase": phase, "name": entry.name, "method": entry.method,
                    "requests": entry.num_requests, "failures": entry.num_failures,
                    **{f"p{p}_ms": entry.get_response_time_percentile(p / 100) for p in (50, 95, 99)}})

    try:
        for phase, count in phases.items():
            if not count:
                continue
            ready.clear()
            rows.clear()
            stop = False
            trackers[phase] = {"active": 0, "peak": 0, "finished": 0}
            environment = Environment(user_classes=[Workload], host=args.host)
            environment.events.request.add_listener(event)
            runner = environment.create_local_runner()
            start = time.monotonic()
            utc_start = time.time()
            users = min(args.users, count)
            runner.start(users, spawn_rate=users)
            budget = args.timeout if phase == "measured" else min(180, args.timeout)
            deadline = start + budget
            resource_stop = False
            terminated = ready.is_set()
            while not terminated and time.monotonic() < deadline:
                terminated = ready.wait(timeout=max(0, min(1, deadline - time.monotonic())))
                if (args.out / "resource-stop.json").exists():
                    resource_stop = True
                    stop = True
                    if trackers[phase]["active"]:
                        terminated = ready.wait(timeout=12)
                    break
            elapsed = time.monotonic() - start
            utc_elapsed = time.time() - utc_start
            runner.quit()
            write_locust(environment, phase)
            tracker = trackers[phase]
            tracker.update(requested=count, started=len(rows), wall_seconds=elapsed,
                           utc_elapsed_seconds=utc_elapsed, clock_gap_seconds=utc_elapsed - elapsed,
                           timed_out=not terminated and not resource_stop, stop_requested=stop, resource_stop=resource_stop,
                           runner_errors=sum(item["count"] for item in runner.exceptions.values()))
            request_file.flush()
            jobs_file.flush()
            if phase == "warmup" and (abs(utc_elapsed - elapsed) > 3 or len(rows) != count
                                      or any(row["outcome"] != "verified" for row in rows.values())):
                break
    finally:
        request_file.close()
        jobs_file.close()
        (args.out / "client.json").write_text(json.dumps(trackers, indent=2) + "\n")
    print(json.dumps(trackers), flush=True)
    return int("measured" not in trackers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--out", required=True, type=Path)
    for name in ("jobs", "users", "rows", "seed", "padding", "warmup"):
        parser.add_argument(f"--{name}", required=True, type=int)
    for name in ("poll", "timeout", "http-timeout", "job-timeout"):
        parser.add_argument(f"--{name}", required=True, type=float)
    logging.basicConfig(level=logging.WARNING)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
