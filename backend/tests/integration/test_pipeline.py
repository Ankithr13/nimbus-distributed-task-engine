import base64
import json
import multiprocessing
import os
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from nimbus.domain import DAY, PROFILE, artifact_metadata, canonical, profile_csv, result_key, sha
from nimbus.emulator import bootstrap, make_engine
from nimbus.http_api import gateway_request, sqs_batch
from nimbus.queue import envelope

SUMMARY = {"rowCount": 3, "column": "price", "count": 2, "sum": "6.5",
           "mean": "3.25", "minimum": "2.5", "maximum": "4"}


def fail_call(*args, **kwargs):
    raise EndpointConnectionError(endpoint_url="http://127.0.0.1")


def test_http_end_to_end_and_ownership(pipeline):
    engine = pipeline.engine
    bootstrap(pipeline.settings)
    job = pipeline.submit()
    accepted = pipeline.state(job)
    assert accepted["status"] == "ACCEPTED" and accepted["attemptCount"] == 0
    assert accepted["createdAt"].endswith("Z") and accepted["updatedAt"] == accepted["createdAt"]
    assert pipeline.result(job, 409)["error"]["code"] == "RESULT_NOT_READY"
    assert pipeline.result(job, 404, token=pipeline.observer)["error"]["code"] == "JOB_NOT_FOUND"
    assert pipeline.request("GET", f"/v1/jobs/{job}", token=False)[0] == 401
    assert engine.queue.receive(wait=0) == []

    engine.tick()
    assert engine.repo.outbox(job)["state"] == "SENT"
    engine.poll_once(wait=0)
    finished = pipeline.state(job)
    assert finished["status"] == "SUCCEEDED" and finished["attemptCount"] == 1
    assert finished["finishedAt"].endswith("Z") and finished["resultUrl"].endswith("/result")
    assert pipeline.result(job) == {"jobId": job, "result": SUMMARY}
    row = engine.repo.job(job)
    assert row["resultKey"] == result_key(row)
    assert row["resultSha256"] == sha(canonical(SUMMARY))
    with pytest.raises(ClientError) as rejected:
        engine.storage.client.put_object(
            Bucket=pipeline.settings.bucket, Key=result_key(row), Body=b"overwrite", IfNoneMatch="*",
        )
    assert rejected.value.response["ResponseMetadata"]["HTTPStatusCode"] == 412
    engine.queue.send(job)
    engine.poll_once(wait=0)
    assert pipeline.state(job) == finished
    assert pipeline.result(job)["result"] == SUMMARY
    engine.storage.client.delete_object(Bucket=pipeline.settings.bucket, Key=result_key(row))
    assert pipeline.result(job, 503)["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert pipeline.submit() == job
    pipeline.clock.advance(7 * DAY)
    assert pipeline.request("GET", f"/v1/jobs/{job}")[0] == 404


def test_http_rejects_invalid_requests_and_invalid_csv_fails_asynchronously(pipeline):
    request = pipeline.request
    for options, expected in (
        ({"raw": b"{}"}, 400), ({"raw": b"{}", "key": "key", "media": "text/plain"}, 415),
        ({"raw": b"!", "key": "key"}, 400), ({"raw": b" " * 524_289, "key": "key"}, 413),
        ({"data": {"operation": PROFILE, "csv": "x" * 65_537}, "key": "key"}, 413),
        ({"data": {"operation": PROFILE, "csv": "x\n"}, "key": "key", "token": False}, 401),
    ):
        status, headers, error = request("POST", "/v1/jobs", **options)
        assert status == expected
        assert error["error"]["requestId"] == headers["X-Request-Id"]
    assert request("GET", "/v1/jobs/invalid")[0] == 400
    assert request("GET", f"/v1/jobs/{uuid4()}")[0] == 404
    assert request("GET", "/unknown")[0] == 404
    assert pipeline.engine.repo.client.scan(TableName=pipeline.settings.table)["Count"] == 0
    job = pipeline.submit(data={"operation": PROFILE, "csv": 'x,y\n"unclosed\n'})
    pipeline.engine.tick()
    pipeline.engine.poll_once(wait=0)
    assert pipeline.state(job)["error"] == {"code": "INVALID_CSV"}
    assert pipeline.result(job, 409)["error"]["code"] == "JOB_FAILED"


def test_replay_concurrent_conflict_unknown_commit_and_logical_expiry(pipeline, monkeypatch):
    engine = pipeline.engine
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = list(pool.map(lambda _: pipeline.submit(), range(4)))
    assert len(set(jobs)) == 1
    assert engine.repo.client.scan(TableName=pipeline.settings.table)["Count"] == 3
    job = jobs[0]
    another = {"operation": PROFILE, "csv": "a,b\none,2\n"}
    code, _, body = pipeline.request("POST", "/v1/jobs", data=another, key="submission")
    assert code == 409 and body["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert pipeline.submit(token=pipeline.observer) != job
    commit = engine.repo.create

    def commit_then_lose_response(*args):
        commit(*args)
        fail_call()

    with monkeypatch.context() as patch:
        patch.setattr(engine.repo, "create", commit_then_lose_response)
        accepted = pipeline.submit("commit-response-lost")
    assert accepted == pipeline.submit("commit-response-lost")
    pipeline.clock.advance(DAY)
    assert pipeline.submit(data=another) != job
    assert pipeline.state(job)["status"] == "ACCEPTED"


def test_publish_failure_and_publish_succeeded_marker_failure(pipeline, monkeypatch):
    engine = pipeline.engine
    engine.inline_dispatch = True
    with monkeypatch.context() as patch:
        patch.setattr(engine.queue, "send", fail_call)
        blocked = pipeline.submit("publish-failed")
    assert pipeline.state(blocked)["status"] == "ACCEPTED"
    retry_at = engine.repo.outbox(blocked)["nextAttemptAt"]
    assert retry_at > pipeline.clock()
    pipeline.clock.advance(int(retry_at) - pipeline.clock())
    engine.tick()
    engine.poll_once(wait=0)
    assert pipeline.state(blocked)["status"] == "SUCCEEDED"

    with monkeypatch.context() as patch:
        patch.setattr(engine.repo, "finish_dispatch", fail_call)
        duplicate = pipeline.submit("publish-uncertain")
    assert engine.repo.outbox(duplicate)["state"] == "PENDING"
    pipeline.clock.advance(pipeline.settings.dispatch_lease)
    engine.tick()
    copies = engine.queue.receive(count=5, wait=0)
    assert len(copies) == 2
    assert len({item["MessageId"] for item in copies}) == 2
    for item in copies:
        assert engine.process_message(item["Body"], item["MessageId"])
        engine.queue.acknowledge(item)
    assert pipeline.state(duplicate)["attemptCount"] == 1
    assert pipeline.result(duplicate)["result"] == SUMMARY


def crashing_worker(settings, clock, sender):
    def crash_after_claim(*args):
        os._exit(70)

    engine = make_engine(settings, clock=lambda: clock, processor=crash_after_claim)
    [original] = engine.queue.receive(wait=2)
    sender.send(original["MessageId"])
    sender.close()
    engine.process_message(original["Body"], original["MessageId"])


def test_visibility_recovers_abandoned_work_and_fences_old_tokens(pipeline):
    engine = pipeline.engine
    job = pipeline.submit()
    engine.tick()
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    worker = ctx.Process(target=crashing_worker, args=(pipeline.settings, pipeline.clock(), sender))
    worker.start()
    sender.close()
    try:
        assert receiver.poll(8)
        original_id = receiver.recv()
        worker.join(8)
        assert worker.exitcode == 70
    finally:
        receiver.close()
        if worker.is_alive():
            worker.terminate()
            worker.join(3)
    stale = engine.repo.job(job)
    assert stale["status"] == "RUNNING" and stale["attemptCount"] == 1
    assert not engine.process_message(envelope(job), "competing-delivery")
    assert not engine.queue.receive(wait=0)
    pipeline.clock.advance(pipeline.settings.work_lease)
    elapsed = time.monotonic() + pipeline.settings.visibility + 4
    copies = []
    while time.monotonic() < elapsed and not copies:
        copies = engine.queue.receive(wait=1)
    [redelivery] = copies
    assert redelivery["MessageId"] == original_id
    assert int(redelivery["Attributes"]["ApproximateReceiveCount"]) == 2
    assert engine.process_message(redelivery["Body"], redelivery["MessageId"])
    engine.queue.acknowledge(redelivery)
    for outcome in ({"error": "INVALID_CSV"}, {"artifact": ("key", "checksum")}):
        assert engine.repo.finish_job(job, stale["leaseToken"], pipeline.clock(), **outcome) is None
    assert pipeline.state(job)["attemptCount"] == 2
    assert pipeline.result(job)["result"] == SUMMARY


def test_recovers_written_result_and_ambiguous_s3_put(pipeline, monkeypatch):
    engine = pipeline.engine
    job = pipeline.submit()
    engine.tick()
    [delivery] = engine.queue.receive(wait=0)
    s3_put = engine.storage.client.put_object

    def put_then_lose_response(**kwargs):
        s3_put(**kwargs)
        fail_call()

    with monkeypatch.context() as patch:
        patch.setattr(engine.storage.client, "put_object", put_then_lose_response)
        patch.setattr(engine.repo, "finish_job", fail_call)
        assert not engine.process_message(delivery["Body"], delivery["MessageId"])
    row = engine.repo.job(job)
    assert row["status"] == "RUNNING"
    assert engine.storage.read_result(row)[0] == SUMMARY
    assert pipeline.result(job, 409)["error"]["code"] == "RESULT_NOT_READY"
    pipeline.clock.advance(pipeline.settings.work_lease)
    pipeline.status(engine.queue.url, delivery, 0)
    with monkeypatch.context() as patch:
        patch.setattr(engine, "processor", lambda *_: pytest.fail("A persisted result must be reused."))
        engine.poll_once(wait=0)
    assert pipeline.state(job)["attemptCount"] == 2
    assert pipeline.result(job)["result"] == SUMMARY


def test_deadline_recovers_valid_result_and_failed_states(pipeline, monkeypatch):
    engine = pipeline.engine
    unpublished = pipeline.submit("never-published")
    with monkeypatch.context() as patch:
        patch.setattr(engine, "dispatch", lambda job_id: None)
        engine.tick()
    engine.recover(unpublished)
    assert pipeline.state(unpublished)["status"] == "ACCEPTED"

    sent = pipeline.submit("published-only")
    engine.dispatch(sent)
    corrupt = pipeline.submit("corrupt")
    saved = pipeline.submit("recoverable")
    for job in (corrupt, saved):
        row = engine.repo.claim_job(job, pipeline.clock(), "old", 2)
        if job == corrupt:
            data = canonical({"bad": "bad"})
            engine.storage.client.put_object(Bucket=pipeline.settings.bucket, Key=result_key(row), Body=data,
                                             Metadata=artifact_metadata(row, sha(data)))
        else:
            engine.storage.put_result(row, SUMMARY)

    pipeline.clock.advance(pipeline.settings.deadline)
    with monkeypatch.context() as patch:
        patch.setattr(engine.storage, "read_result", fail_call)
        engine.recover(saved)
    assert pipeline.state(saved)["status"] == "RUNNING"
    engine.recover(saved)
    assert pipeline.state(saved)["status"] == "RUNNING"

    pipeline.clock.advance(pipeline.settings.work_lease)
    engine.tick()
    assert pipeline.state(unpublished)["error"]["code"] == "DISPATCH_TIMEOUT"
    assert pipeline.state(sent)["error"]["code"] == "JOB_DEADLINE_EXCEEDED"
    assert pipeline.state(corrupt)["error"]["code"] == "ARTIFACT_INTEGRITY_ERROR"
    assert pipeline.result(saved)["result"] == SUMMARY
    assert pipeline.state(saved)["attemptCount"] == 1


def test_retry_cap_and_poison_dlq_leave_other_job_lease_intact(pipeline):
    engine = pipeline.engine
    stuck = pipeline.submit("never-runs")
    for attempt in range(5):
        assert engine.repo.claim_job(stuck, pipeline.clock(), f"worker-{attempt}", 2)
        pipeline.clock.advance(2)
    assert not engine.process_message(envelope(stuck), "extra")
    assert pipeline.state(stuck)["attemptCount"] == 5
    live = pipeline.submit("live")
    assert engine.repo.claim_job(live, pipeline.clock(), "valid", 25)
    engine.queue.client.send_message(QueueUrl=engine.queue.url, MessageBody="poison")
    for receive in range(1, 6):
        [message] = engine.queue.receive(wait=0)
        assert message["Body"] == "poison"
        assert int(message["Attributes"]["ApproximateReceiveCount"]) == receive
        assert not engine.process_message(message["Body"], message["MessageId"])
        pipeline.status(engine.queue.url, message, 0)
    assert engine.queue.receive(wait=0) == []
    sqs = engine.queue.client
    dlq = sqs.get_queue_url(QueueName=pipeline.settings.dlq)["QueueUrl"]
    [poison] = sqs.receive_message(QueueUrl=dlq, WaitTimeSeconds=0)["Messages"]
    assert poison["Body"] == "poison"
    assert pipeline.state(live)["status"] == "RUNNING"
    pipeline.clock.advance(pipeline.settings.deadline)
    engine.tick()
    assert pipeline.state(stuck)["error"]["code"] == "RETRIES_EXHAUSTED"
    assert pipeline.state(live)["status"] == "RUNNING"


def test_gateway_auth_and_partial_batch(pipeline):
    engine = pipeline.engine
    body = canonical({"operation": PROFILE, "csv": "x\n1\n"})
    event = {
        "requestContext": {"requestId": "gateway-request", "http": {"method": "POST"}},
        "rawPath": "/v1/jobs", "headers": {"Content-Type": "application/json", "Idempotency-Key": "gateway"},
        "body": base64.b64encode(body).decode(), "isBase64Encoded": True,
    }
    assert gateway_request(engine, event)["statusCode"] == 401
    event["requestContext"]["authorizer"] = {"jwt": {"claims": {"iss": "nimbus-local", "sub": "owner"}}}
    reply = gateway_request(engine, event)
    assert reply["statusCode"] == 202
    assert reply["headers"]["X-Request-Id"] == "gateway-request"
    job = json.loads(reply["body"])["jobId"]
    records = [{"messageId": "good", "body": envelope(job)}, {"messageId": "bad", "body": "malformed"},
               {"messageId": "missing", "body": envelope(str(uuid4()))}]
    assert sqs_batch(engine, {"Records": records}) == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
    assert pipeline.result(job)["result"] == {"rowCount": 1, "columns": [{"name": "x", "nonEmptyCount": 1}]}
    assert gateway_request(engine, {**event, "body": "invalid$"})["statusCode"] == 400
    assert gateway_request(engine, {**event, "body": "a" * 700_000})["statusCode"] == 413
    assert gateway_request(engine, {**event, "body": body.decode(), "isBase64Encoded": False})["statusCode"] == 202


def parallel_worker(settings, clock, barrier, timings):
    def compute(*args):
        start = time.monotonic_ns()
        barrier.wait(timeout=12)
        end = time.monotonic_ns()
        timings.put((os.getpid(), start, end))
        return profile_csv(*args)

    engine = make_engine(settings, clock=lambda: clock, processor=compute)
    engine.poll_once(wait=2)


def test_two_worker_processes_overlap_independent_jobs(pipeline):
    ids = {pipeline.submit("parallel-a"), pipeline.submit("parallel-b")}
    assert len(ids) == 2
    pipeline.engine.tick()
    ctx = multiprocessing.get_context("spawn")
    barrier, timings = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=parallel_worker, args=(pipeline.settings, pipeline.clock(), barrier, timings))
               for _ in range(2)]
    for worker in workers:
        worker.start()
    try:
        events = [timings.get(timeout=15), timings.get(timeout=15)]
        for worker in workers:
            worker.join(10)
            assert worker.exitcode == 0
        first, second = events
        assert first[0] != second[0]
        assert max(first[1], second[1]) < min(first[2], second[2])
        for job in ids:
            assert pipeline.state(job)["attemptCount"] == 1
            assert pipeline.result(job)["result"] == SUMMARY
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
            worker.join(3)
        timings.close()
