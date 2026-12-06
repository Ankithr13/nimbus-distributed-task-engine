"""Measure targeted crash windows against real local HTTP and emulator adapters."""
import argparse
import json
import logging
import multiprocessing
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from urllib.request import ProxyHandler, Request, build_opener

from botocore.exceptions import EndpointConnectionError

from nimbus.domain import MAX_ATTEMPTS, profile_csv, result_key
from nimbus.emulator import make_engine
from nimbus.queue import message_job_id

from dataset import make_case
from measure import write_json
from run import metadata, stack

POLL_SECONDS = .1
PROBE_TIMEOUT = 30
LOG = logging.getLogger("nimbus")


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 3)


def wait_for(probe, seconds=PROBE_TIMEOUT):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"No expected signal after {seconds} seconds.")


def fault():
    raise EndpointConnectionError(endpoint_url="http://127.0.0.1")


def abrupt_exit(settings, job_id, scenario, logfile):
    logging.basicConfig(filename=logfile, level=logging.INFO, format="%(created).6f %(message)s")
    engine = make_engine(settings, worker_id=f"fault-{scenario}")
    if scenario == "dispatcher":
        def crash_send(target):
            assert target == job_id
            os._exit(77)

        engine.queue.send = crash_send
        engine.dispatch(job_id)
    else:
        if scenario == "worker":
            def crash_processor(*_):
                os._exit(77)

            engine.processor = crash_processor
        elif scenario == "result":
            def crash_finish(target, token, now, **kwargs):
                assert target == job_id and kwargs["artifact"]
                os._exit(77)

            engine.repo.finish_job = crash_finish
        engine.poll_once(wait=0)


class Trial:
    def __init__(self, settings, host, token, directory):
        self.settings, self.host, self.token, self.directory = settings, host, token, directory
        self.engine = self.worker("observer")
        self.opener = build_opener(ProxyHandler({}))
        self.payload, self.expected = make_case(0, 32, 271828)
        self.terminal_observed = {}

    def worker(self, name, processor=profile_csv):
        return make_engine(self.settings, worker_id=name, processor=processor)

    def call(self, path, *, key=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        body = None
        if key:
            headers.update({"Idempotency-Key": key, "Content-Type": "application/json"})
            body = json.dumps(self.payload).encode()
        with self.opener.open(Request(self.host + path, headers=headers, data=body), timeout=6) as response:
            assert response.status == (202 if key else 200)
            return json.load(response)

    def submit(self, key):
        return self.call("/v1/jobs", key=key)["jobId"]

    def status(self, job_id):
        return self.call(f"/v1/jobs/{job_id}")

    def verify(self, job_id):
        state = self.status(job_id)
        assert state["status"] == "SUCCEEDED"
        self.terminal_observed[job_id] = time.monotonic()
        assert self.call(state["resultUrl"]) == {"jobId": job_id, "result": self.expected}
        job = self.engine.repo.job(job_id)
        keys = self.engine.storage.client.list_objects_v2(
            Bucket=self.settings.bucket, Prefix=f"results/v1/{job['ownerHash']}/").get("Contents", [])
        assert [item["Key"] for item in keys if Path(item["Key"]).stem == job_id] == [result_key(job)]
        return job

    def terminal_ms(self, job_id, started):
        return round((self.terminal_observed[job_id] - started) * 1000, 3)

    def receive(self, count=1):
        return self.engine.queue.receive(count, wait=0)

    def deliver(self, worker, message, *, acknowledge=True):
        ok = worker.process_message(message["Body"], message["MessageId"],
                                    message["Attributes"]["ApproximateReceiveCount"])
        if ok and acknowledge:
            self.engine.queue.acknowledge(message)
        return ok

    def dispatch(self, job_id):
        self.engine.dispatch(job_id)

    def crash(self, job_id, at):
        start = time.monotonic()
        process = multiprocessing.get_context("spawn").Process(
            target=abrupt_exit, args=(self.settings, job_id, at, self.directory / f"crash-{at}.log"))
        process.start()
        try:
            process.join(12)
            assert process.exitcode == 77, process.exitcode
        finally:
            if process.is_alive():
                process.kill()
                process.join()
        return start, time.monotonic()

    def next_for(self, job_id):
        message, = wait_for(self.receive)
        assert message_job_id(message["Body"]) == job_id
        return message

    def result_key_count(self, job):
        return self.engine.storage.client.list_objects_v2(
            Bucket=self.settings.bucket, Prefix=result_key(job)).get("KeyCount", 0)


def dispatcher_exit(trial):
    job = trial.submit("dispatch-lease")
    spawn_started, exited = trial.crash(job, "dispatcher")
    outbox = trial.engine.repo.outbox(job)
    assert outbox["state"] == "PENDING" and outbox["sendAttempts"] == 1 and not trial.receive()

    def sent():
        trial.engine.tick()
        return trial.engine.repo.outbox(job)["state"] == "SENT"

    wait_for(sent)
    sent_ms = elapsed(exited)
    assert trial.deliver(trial.worker("replacement"), trial.next_for(job))
    assert trial.verify(job)["attemptCount"] == 1
    observed = trial.terminal_ms(job, exited)
    return {"job_id": job, "exit_observed_ms_from_spawn": round((exited - spawn_started) * 1000, 3),
            "outbox_republished_ms": sent_ms, "recovery_ms": observed, "dispatch_attempts": 2,
            "attempts": 1, "verified": True}


def worker_exit_and_stale(trial):
    job = trial.submit("worker-exit")
    trial.dispatch(job)
    _, exited = trial.crash(job, "worker")
    old = trial.engine.repo.job(job)
    assert old["attemptCount"] == 1 and old["status"] == "RUNNING"
    message = trial.next_for(job)
    redelivery = elapsed(exited)
    entered, release = Event(), Event()

    def held_processor(*args):
        entered.set()
        assert release.wait(2)
        return profile_csv(*args)

    replacement = trial.worker("replacement", held_processor)
    with ThreadPoolExecutor(max_workers=1) as pool:
        outcome = pool.submit(trial.deliver, replacement, message)
        try:
            assert entered.wait(2)
            live = trial.engine.repo.job(job)
            assert live["attemptCount"] == 2 and live["status"] == "RUNNING"
            now = trial.engine.clock()
            repo = trial.engine.repo
            assert repo.finish_job(job, old["leaseToken"], now, artifact=("stale", "stale")) is None
            assert repo.finish_job(job, old["leaseToken"], now, error="INVALID_CSV") is None
            assert repo.record_retry(job, old["leaseToken"], now, "STALE") is None
            assert repo.job(job) == live
        finally:
            release.set()
        assert outcome.result(timeout=8)
    assert trial.verify(job)["attemptCount"] == 2
    recovery = trial.terminal_ms(job, exited)
    return {"job_id": job, "recovery_ms": recovery, "redelivery_ms": redelivery,
            "original_job_attempt": 1, "attempts": 2, "receive_count": int(message["Attributes"]["ApproximateReceiveCount"]),
            "stale_writes_rejected": 3, "verified": True}


def duplicate(trial):
    job = trial.submit("duplicates")
    trial.dispatch(job)
    trial.engine.queue.send(job)
    first, copy = wait_for(lambda: trial.receive(2))
    assert first["MessageId"] != copy["MessageId"]
    entered, release = Event(), Event()

    def held_processor(*args):
        entered.set()
        assert release.wait(2)
        return profile_csv(*args)

    owner = trial.worker("first", held_processor)
    other = trial.worker("duplicate")
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        outcome = pool.submit(trial.deliver, owner, first)
        try:
            assert entered.wait(2)
            assert not trial.deliver(other, copy)
            assert trial.status(job)["attemptCount"] == 1
        finally:
            release.set()
        assert outcome.result(timeout=8)
    before = trial.verify(job)
    post = trial.next_for(job)
    assert post["MessageId"] == copy["MessageId"]
    assert trial.deliver(other, post)
    observed = elapsed(start)
    assert trial.submit("duplicates") == job and trial.verify(job) == before
    return {"job_id": job, "recovery_ms": observed, "attempts": 1, "physical_messages": 2, "deliveries": 3,
            "explicit_duplicate_messages": 1, "result_objects": 1, "duplicate_success_commits": 0,
            "active_duplicate_deferred": True, "terminal_duplicate_acknowledged": True, "verified": True}


def transient(trial):
    flaky = trial.submit("transient")
    healthy = trial.submit("healthy-sibling")
    for job in (flaky, healthy):
        trial.dispatch(job)
    initial = wait_for(lambda: trial.receive(2))
    delivery = {message_job_id(item["Body"]): item for item in initial}
    assert set(delivery) == {flaky, healthy}
    first = trial.worker("fault", lambda *_: fault())
    normal = trial.worker("normal")
    start = time.monotonic()
    assert not trial.deliver(first, delivery[flaky])
    assert trial.deliver(normal, delivery[healthy])
    assert trial.status(flaky)["status"] == "RUNNING"
    assert trial.verify(healthy)["attemptCount"] == 1
    healthy_ms = elapsed(start)
    assert trial.deliver(normal, trial.next_for(flaky))
    row = trial.verify(flaky)
    recovered = trial.terminal_ms(flaky, start)
    assert row["attemptCount"] == 2 and row["lastFailureCode"] == "DEPENDENCY_UNAVAILABLE"
    return {"job_id": flaky, "healthy_job_id": healthy, "recovery_ms": recovered,
            "healthy_verification_ms": healthy_ms, "attempts": 2, "healthy_attempts": 1,
            "last_failure": row["lastFailureCode"], "verified": True}


def persisted_result(trial):
    job_id = trial.submit("result-written")
    trial.dispatch(job_id)
    _, exited = trial.crash(job_id, "result")
    row = trial.engine.repo.job(job_id)
    assert row["status"] == "RUNNING" and row["attemptCount"] == 1
    original = trial.engine.storage.read_result(row)
    assert original[0] == trial.expected and trial.result_key_count(row) == 1
    duplicate_compute = False

    def unexpected_work(*_):
        nonlocal duplicate_compute
        duplicate_compute = True
        raise AssertionError("A stored result should be reused.")

    assert trial.deliver(trial.worker("artifact-repair", unexpected_work), trial.next_for(job_id))
    finished = trial.verify(job_id)
    recovered = trial.terminal_ms(job_id, exited)
    assert not duplicate_compute and finished["attemptCount"] == 2
    assert trial.engine.storage.read_result(finished) == original
    return {"job_id": job_id, "recovery_ms": recovered, "attempts": 2, "artifact_reused": True,
            "result_checksum": original[1], "result_objects": 1, "duplicate_computations": 0, "verified": True}


def exhaustion(trial):
    job_id = trial.submit("exhaustion")
    trial.dispatch(job_id)
    fails = trial.worker("always-unavailable", lambda *_: fault())
    start = time.monotonic()
    counts = []
    message_ids = set()
    for _ in range(MAX_ATTEMPTS):
        delivery = trial.next_for(job_id)
        counts.append(int(delivery["Attributes"]["ApproximateReceiveCount"]))
        message_ids.add(delivery["MessageId"])
        assert not trial.deliver(fails, delivery)
    assert counts == list(range(1, MAX_ATTEMPTS + 1)) and len(message_ids) == 1

    def terminal():
        trial.engine.tick()
        return trial.status(job_id)["status"] == "FAILED"

    wait_for(terminal)
    terminal_ms = elapsed(start)
    failed = trial.status(job_id)
    row = trial.engine.repo.job(job_id)
    assert failed["error"]["code"] == "RETRIES_EXHAUSTED" and failed["attemptCount"] == MAX_ATTEMPTS
    assert row["finishedAt"] < row["deadlineAt"] and trial.result_key_count(row) == 0
    queue = trial.engine.queue.client
    dead_url = queue.get_queue_url(QueueName=trial.settings.dlq)["QueueUrl"]

    def redriven():
        assert not trial.receive()
        received = queue.receive_message(QueueUrl=dead_url, WaitTimeSeconds=0).get("Messages", [])
        return received[0] if received else None

    dead = wait_for(redriven)
    assert dead["MessageId"] in message_ids and message_job_id(dead["Body"]) == job_id
    return {"job_id": job_id, "terminal_ms": terminal_ms, "dlq_ms": elapsed(start),
            "attempts": MAX_ATTEMPTS, "observed_receive_counts": counts, "dlq_messages": 1,
            "result_objects": 0, "final_error": failed["error"]["code"], "verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=2, choices=range(1, 6))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    meta = metadata(args)
    meta["local_profile"] = {"visibility_s": 4, "worker_lease_s": 3, "dispatch_lease_s": 2,
                             "deadline_s": 90, "observation_interval_s": POLL_SECONDS}
    write_json(args.out / "metadata.json", meta)
    results = []
    for repetition in range(1, args.repeat + 1):
        for scenario in (dispatcher_exit, worker_exit_and_stale, duplicate, transient, persisted_result, exhaustion):
            sub = args.out / f"{scenario.__name__}-{repetition}"
            sub.mkdir()
            handler = logging.FileHandler(sub / "fault-events.log")
            handler.setFormatter(logging.Formatter("%(created).6f %(message)s"))
            LOG.addHandler(handler)
            try:
                with stack(sub, 0, visibility=4, work_lease=3, dispatch_lease=2, deadline=90) as handles:
                    fixture = Trial(*handles[:3], sub)
                    observed = scenario(fixture)
            finally:
                LOG.removeHandler(handler)
                handler.close()
            record = {"scenario": scenario.__name__, "repetition": repetition, **observed}
            results.append(record)
            write_json(args.out / "results.json", results)
            print(json.dumps(record), flush=True)


if __name__ == "__main__":
    main()
