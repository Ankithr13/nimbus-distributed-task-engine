"""Join raw Locust events, durable results and service instrumentation."""
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path


def distribution(values):
    values = sorted(values)
    return {"n": len(values),
            **{f"p{p}": round(values[math.ceil(len(values) * p / 100) - 1], 3) if values else None
               for p in (50, 95, 99)}}


def read_csv(path):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def events(directory):
    for path in sorted(directory.glob("*.log")):
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                stamp, _, raw = line.partition(" ")
                if not raw.startswith("{"):
                    continue
                try:
                    entry = json.loads(raw)
                    entry.update(wall=float(stamp), component=path.stem)
                except (ValueError, TypeError, AttributeError):
                    continue
                yield entry


def summarize(directory, metadata, audit):
    trackers = json.loads((directory / "client.json").read_text())
    tracker = trackers.get("measured", {})
    jobs = [row for row in read_csv(directory / "jobs.csv") if row["phase"] == "measured"]
    requests = [row for row in read_csv(directory / "requests.csv") if row["phase"] == "measured"]
    warmup = [row for row in read_csv(directory / "jobs.csv") if row["phase"] == "warmup"]
    start_log, claims, finishes = {}, {}, defaultdict(list)
    delivery_keys, incoming, duplicate_keys = set(), set(), set()
    event_counts, by_worker = Counter(), Counter()
    worker_ms, successful_worker_ms = [], []
    logs = list(events(directory / "service"))
    job_ids = {job["job_id"] for job in jobs if job["job_id"]}
    warm_ids = {job["job_id"] for job in warmup if job["job_id"]}
    for event in logs:
        job_id, kind = event.get("jobId"), event.get("event")
        if job_id not in job_ids:
            continue
        event_counts[kind] += 1
        if kind == "job_accepted":
            start_log[job_id] = event["wall"]
        if kind == "job_claimed":
            if event["attempt"] == 1:
                claims[job_id] = event["wall"]
        if kind == "job_finished":
            finishes[job_id].append(event)
            if event.get("outcome") == "SUCCEEDED" and event["component"].startswith("worker-"):
                by_worker[event["component"]] += 1
                successful_worker_ms.append(event["processingDurationMs"])
        if kind in {"job_finished", "worker_retry"} and event["component"].startswith("worker-"):
            worker_ms.append(event["processingDurationMs"])
        if event.get("messageId") and event.get("receiveCount"):
            key = (event["messageId"], event["receiveCount"])
            incoming.add(event["messageId"])
            delivery_keys.add(key)
            if kind == "duplicate_delivery":
                duplicate_keys.add(key)

    first_observed = min((float(job["client_started_at"]) for job in jobs), default=None)
    last_accept = max((float(job["accepted_at"]) for job in jobs if job["accepted_at"]), default=None)
    finished = [job for job in jobs if job["terminal_observed_at"]]
    last_complete = max((float(job["terminal_observed_at"]) for job in finished), default=None)
    succeeded = [job for job in finished if job["status"] == "SUCCEEDED"]
    verified = [job for job in succeeded if job["result_verified"] == "True"]
    acceptance_window = (last_accept - first_observed) if last_accept is not None else 0
    completion_window = (last_complete - first_observed) if last_complete is not None else 0
    if tracker.get("timed_out") or len(finished) < len(job_ids):
        completion_window = max(completion_window, tracker.get("wall_seconds", 0))
    clock_gap = tracker.get("clock_gap_seconds")
    if clock_gap is None and tracker.get("wall_seconds"):
        clock_gap = max(0, completion_window - tracker["wall_seconds"])
    outcomes = Counter(job["outcome"] for job in jobs)
    route_stats = {}
    for route in ("submit", "status", "result"):
        calls = [row for row in requests if row["route"] == route]
        route_stats[route] = {"requests": len(calls), "failed": sum(row["ok"] != "True" for row in calls),
                             "response_codes": dict(Counter(row["code"] for row in calls)),
                             "latency_ms": distribution(float(row["elapsed_ms"]) for row in calls),
                             "successful_latency_ms": distribution(float(row["elapsed_ms"]) for row in calls
                                                                  if row["ok"] == "True")}
    resource = read_csv(directory / "resources.csv")
    by_role = defaultdict(list)
    for sample in resource:
        by_role[sample["role"]].append(sample)
    utilization = {
        role: {"p50_cpu_percent_of_core": distribution(float(row["cpu_percent"]) for row in samples)["p50"],
               "p95_cpu_percent_of_core": distribution(float(row["cpu_percent"]) for row in samples)["p95"],
               "peak_rss_mib": round(max(float(row["rss_mib"]) for row in samples), 2)}
        for role, samples in by_role.items()
    }
    successful_ids = {job["job_id"] for job in succeeded}
    audit_ids = set(audit["result_ids"]) - warm_ids
    result = {
        "configured_jobs": metadata["workload"]["jobs"], "configured_clients": metadata["workload"]["users"],
        "peak_inflight_logical_clients": tracker.get("peak", 0), "workers": metadata["workload"]["workers"],
        "attempted": len(jobs), "acceptance_responses": sum(bool(job["job_id"]) for job in jobs),
        "accepted_unique": len(job_ids), "rejected": outcomes["rejected"],
        "acceptance_unconfirmed": outcomes["acceptance_unconfirmed"],
        "terminal": len(finished), "succeeded": len(succeeded), "failed": len(finished) - len(succeeded),
        "verified": len(verified), "accepted_unfinished": len(job_ids) - len(finished),
        "not_started": metadata["workload"]["jobs"] - len(jobs),
        "outcomes": dict(outcomes), "errors": dict(Counter(job["error_code"] for job in jobs if job["error_code"])),
        "test_timed_out": tracker.get("timed_out", False), "resource_stop": tracker.get("resource_stop", False),
        "client_wall_seconds": round(tracker.get("wall_seconds", 0), 3),
        "clock_gap_seconds": round(clock_gap, 3) if clock_gap is not None else None,
        "timing_disrupted": clock_gap is not None and abs(clock_gap) > 3,
        "acceptance_window_seconds": round(acceptance_window, 3), "completion_window_seconds": round(completion_window, 3),
        "accepted_jobs_per_second": round(len(job_ids) / acceptance_window, 3) if acceptance_window > 0 else None,
        "completed_jobs_per_second": round(len(finished) / completion_window, 3) if completion_window > 0 else None,
        "succeeded_jobs_per_second": round(len(succeeded) / completion_window, 3) if completion_window > 0 else None,
        "http_requests_per_second": round(len(requests) / tracker["wall_seconds"], 3) if tracker.get("wall_seconds") else None,
        "http_requests": len(requests), "http_failed": sum(row["ok"] != "True" for row in requests),
        "routes": route_stats,
        "end_to_end_ms": distribution((float(job["terminal_observed_at"]) - float(job["client_started_at"])) * 1000
                                     for job in finished),
        "queue_wait_ms": distribution((claims[job_id] - start_log[job_id]) * 1000
                                      for job_id in claims.keys() & start_log.keys()
                                      if claims[job_id] >= start_log[job_id]),
        "worker_attempt_ms": distribution(worker_ms), "successful_worker_ms": distribution(successful_worker_ms),
        "logical_retries": sum(max(0, int(job["attempts"]) - 1) for job in jobs if job["attempts"]),
        "jobs_retried": sum(int(job["attempts"]) > 1 for job in jobs if job["attempts"]),
        "worker_events": dict(event_counts), "worker_successes": dict(by_worker),
        "observed_message_ids": len(incoming), "observed_deliveries": len(delivery_keys),
        "observed_redeliveries": sum(receive_count > 1 for _, receive_count in delivery_keys),
        "duplicate_delivery_dispositions": len(duplicate_keys),
        "duplicate_terminal_success_commits": sum(max(0, sum(event["outcome"] == "SUCCEEDED" for event in group) - 1)
                                                  for group in finishes.values()),
        "result_objects": len(audit_ids), "successful_without_object": len(successful_ids - audit_ids),
        "objects_without_observed_success": len(audit_ids - successful_ids),
        "jobs_found_for_unconfirmed_acceptance": audit["unconfirmed"],
        "queue_observation": audit["queues"], "audit_failed": audit.get("error"),
        "resources": utilization,
    }
    return result


def gate(summary):
    return (summary["configured_jobs"] == summary["verified"]
            and summary["accepted_unique"] == summary["verified"]
            and not summary["accepted_unfinished"] and not summary["test_timed_out"] and not summary["resource_stop"]
            and not summary.get("timing_disrupted", False)
            and not summary["successful_without_object"] and not summary["objects_without_observed_success"]
            and not summary["duplicate_terminal_success_commits"] and not summary["audit_failed"]
            and bool(summary["http_requests"]) and summary["http_failed"] / summary["http_requests"] < .01)


def write_json(path: Path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
