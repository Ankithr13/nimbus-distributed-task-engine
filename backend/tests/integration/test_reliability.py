import json
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from nimbus.domain import MAX_ATTEMPTS, profile_csv, result_key
from nimbus.emulator import make_engine
from nimbus.http_api import sqs_batch
from nimbus.queue import envelope, message_job_id


def unavailable(*args, **kwargs):
    raise EndpointConnectionError(endpoint_url="http://127.0.0.1")


def unexpected_failure():
    raise RuntimeError("test failure detail")


def messages(engine, count=1):
    return engine.queue.receive(count=count, wait=0)


def deliver(engine, message):
    return engine.process_message(
        message["Body"], message["MessageId"], message["Attributes"]["ApproximateReceiveCount"],
    )


def logs_for(caplog, job_id, event):
    records = (json.loads(record.getMessage()) for record in caplog.records if record.name == "nimbus")
    return [entry for entry in records if entry["jobId"] == job_id and entry["event"] == event]


def artifacts(engine, job):
    return engine.storage.client.list_objects_v2(
        Bucket=engine.storage.bucket, Prefix=result_key(job),
    ).get("Contents", [])


def test_contending_workers_and_terminal_redelivery_write_one_object(pipeline, caplog):
    engine, clock = pipeline.engine, pipeline.clock
    job_id = pipeline.submit("competing-workers")
    engine.tick()
    engine.queue.send(job_id)
    first_delivery, duplicate = messages(engine, 2)
    assert first_delivery["MessageId"] != duplicate["MessageId"]

    entered, release = Event(), Event()

    def hold_first_claim(*args):
        entered.set()
        if not release.wait(10):
            pytest.fail("Expected the competing delivery within the held lease.")
        return profile_csv(*args)

    first = make_engine(pipeline.settings, clock=clock, processor=hold_first_claim, worker_id="first")
    second = make_engine(pipeline.settings, clock=clock, worker_id="second")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(deliver, first, first_delivery)
        try:
            assert entered.wait(8)
            assert pipeline.state(job_id)["attemptCount"] == 1
            assert not deliver(second, duplicate)
        finally:
            release.set()
        assert future.result(timeout=10)
    engine.queue.acknowledge(first_delivery)

    before = engine.repo.job(job_id)
    pipeline.status(engine.queue.url, duplicate, 0)
    [duplicate] = messages(engine)
    assert deliver(second, duplicate)
    engine.queue.acknowledge(duplicate)
    assert not messages(engine)
    assert pipeline.state(job_id)["status"] == "SUCCEEDED"
    assert engine.repo.job(job_id) == before
    assert [obj["Key"] for obj in artifacts(engine, before)] == [result_key(before)]
    assert [entry["errorCode"] for entry in logs_for(caplog, job_id, "duplicate_delivery")] == [
        "LEASE_ACTIVE", "JOB_TERMINAL",
    ]
    [finished] = logs_for(caplog, job_id, "job_finished")
    assert finished["workerId"] == "first" and finished["attempt"] == 1
    assert finished["stateFrom"] == "RUNNING" and finished["stateTo"] == "SUCCEEDED"
    assert finished["processingDurationMs"] >= 0


def test_expired_worker_is_fenced_while_replacement_is_running(pipeline):
    repo, clock = pipeline.engine.repo, pipeline.clock
    job_id = pipeline.submit("stale-owner")
    assert repo.claim_job(job_id, clock(), "old", 2)
    clock.advance(2)
    replacement = repo.claim_job(job_id, clock(), "replacement", 2)
    assert replacement["attemptCount"] == 2
    assert repo.record_retry(job_id, "old", clock(), "STALE_FAILURE") is None
    for change in ({"error": "INVALID_CSV"}, {"artifact": ("stale-key", "stale-digest")}):
        assert repo.finish_job(job_id, "old", clock(), **change) is None
    assert repo.job(job_id) == replacement
    result = profile_csv(pipeline.engine.storage.read_input(replacement), replacement["operation"], replacement["column"])
    artifact = pipeline.engine.storage.put_result(replacement, result)
    assert repo.finish_job(job_id, "replacement", clock(), artifact=artifact)
    assert pipeline.result(job_id)["result"] == result


@pytest.mark.parametrize(("failure", "reason"), [
    (unavailable, "DEPENDENCY_UNAVAILABLE"),
    (unexpected_failure, "WORKER_ERROR"),
])
def test_failing_record_retries_while_healthy_record_completes(pipeline, monkeypatch, caplog, failure, reason):
    engine, clock = pipeline.engine, pipeline.clock
    flaky, healthy = pipeline.submit("flaky"), pipeline.submit("healthy")
    engine.tick()
    source = {message_job_id(item["Body"]): item for item in messages(engine, 2)}
    original = engine.storage.read_input

    def read_input(job):
        if job["jobId"] == flaky:
            failure()
        return original(job)

    def record(job_id):
        message = source[job_id]
        return {"messageId": message["MessageId"], "body": message["Body"], "attributes": message["Attributes"]}

    with monkeypatch.context() as patch:
        patch.setattr(engine.storage, "read_input", read_input)
        assert sqs_batch(engine, {"Records": [record(flaky), record(healthy)]}) == {
            "batchItemFailures": [{"itemIdentifier": source[flaky]["MessageId"]}],
        }
    engine.queue.acknowledge(source[healthy])
    assert pipeline.state(healthy)["status"] == "SUCCEEDED"
    row = engine.repo.job(flaky)
    assert (row["status"], row["attemptCount"], row["lastFailureCode"], row["lastFailureAttempt"]) == (
        "RUNNING", 1, reason, 1,
    )
    assert row["lastFailureAt"] == clock()
    assert not messages(engine)  # The unacknowledged delivery is still in flight.
    clock.advance(pipeline.settings.work_lease)
    pipeline.status(engine.queue.url, source[flaky], 0)
    engine.poll_once(wait=0)
    assert pipeline.state(flaky)["attemptCount"] == 2
    assert pipeline.result(flaky)["result"] == pipeline.result(healthy)["result"]
    [retried] = logs_for(caplog, flaky, "worker_retry")
    assert retried["attempt"] == 1 and retried["receiveCount"] == 1
    assert retried["errorCode"] == reason and retried["diagnosticsPersisted"]
    assert "test failure detail" not in caplog.text


def test_exhausted_job_reconciles_early_and_its_messages_redrive(pipeline, monkeypatch, caplog):
    engine, clock = pipeline.engine, pipeline.clock
    job_id = pipeline.submit("exhaustible")
    engine.tick()
    deadline = engine.repo.job(job_id)["deadlineAt"]
    delivery_id = None
    with monkeypatch.context() as patch:
        patch.setattr(engine.storage, "read_input", unavailable)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            [message] = messages(engine)
            delivery_id = delivery_id or message["MessageId"]
            assert message["MessageId"] == delivery_id
            assert int(message["Attributes"]["ApproximateReceiveCount"]) == attempt
            assert not deliver(engine, message)
            assert engine.repo.job(job_id)["attemptCount"] == attempt
            pipeline.status(engine.queue.url, message, 0)
            if attempt < MAX_ATTEMPTS:
                clock.advance(pipeline.settings.work_lease)

    engine.tick()
    assert pipeline.state(job_id)["status"] == "RUNNING"
    assert job_id not in list(engine.repo.due("DEADLINE", clock()))
    clock.advance(pipeline.settings.work_lease)
    assert job_id in list(engine.repo.due("DEADLINE", clock()))
    engine.tick()
    row = engine.repo.job(job_id)
    assert row["status"] == "FAILED" and row["errorCode"] == "RETRIES_EXHAUSTED"
    assert row["finishedAt"] < deadline
    assert row["attemptCount"] == row["lastFailureAttempt"] == MAX_ATTEMPTS
    assert row["lastFailureCode"] == "DEPENDENCY_UNAVAILABLE"
    assert not artifacts(engine, row)
    assert pipeline.result(job_id, 409)["error"]["code"] == "JOB_FAILED"

    assert not messages(engine)  # SQS moves the exhausted original to the DLQ.
    engine.queue.send(job_id)  # A delayed duplicate can still be in the source queue.
    for _ in range(MAX_ATTEMPTS):
        [duplicate] = messages(engine)
        assert not deliver(engine, duplicate)
        pipeline.status(engine.queue.url, duplicate, 0)
    assert not messages(engine)
    sqs = engine.queue.client
    dlq = sqs.get_queue_url(QueueName=pipeline.settings.dlq)["QueueUrl"]
    isolated = sqs.receive_message(QueueUrl=dlq, MaxNumberOfMessages=2, WaitTimeSeconds=0)["Messages"]
    assert {msg["MessageId"] for msg in isolated} == {delivery_id, duplicate["MessageId"]}
    assert {message_job_id(msg["Body"]) for msg in isolated} == {job_id}
    assert engine.repo.job(job_id) == row
    [finished] = logs_for(caplog, job_id, "job_finished")
    assert finished["recovered"] and finished["stateTo"] == "FAILED"
    assert finished["errorCode"] == "RETRIES_EXHAUSTED" and finished["lastFailureCode"] == "DEPENDENCY_UNAVAILABLE"


def test_final_claim_is_recoverable_without_followup_diagnostic(pipeline):
    engine, clock = pipeline.engine, pipeline.clock
    job_id = pipeline.submit("final-crash")
    engine.tick()

    for attempt in range(1, MAX_ATTEMPTS + 1):
        row = engine.repo.claim_job(job_id, clock(), f"abandoned-{attempt}", pipeline.settings.work_lease)
        assert row["attemptCount"] == attempt
        clock.advance(pipeline.settings.work_lease)

    # No worker recorded an outcome or scheduled a second write after its claim.
    assert "lastFailureCode" not in row
    assert clock() < row["deadlineAt"]
    assert job_id in list(engine.repo.due("DEADLINE", clock()))
    engine.tick()
    failed = engine.repo.job(job_id)
    assert failed["status"] == "FAILED" and failed["errorCode"] == "RETRIES_EXHAUSTED"
    assert failed["attemptCount"] == MAX_ATTEMPTS


def test_final_attempt_recovers_result_without_recomputing(pipeline, monkeypatch):
    engine, clock = pipeline.engine, pipeline.clock
    job_id = pipeline.submit("late-commit")
    engine.tick()
    for attempt in range(1, MAX_ATTEMPTS):
        assert engine.repo.claim_job(job_id, clock(), f"fixture-{attempt}", 2)["attemptCount"] == attempt
        clock.advance(2)
    [delivery] = messages(engine)
    with monkeypatch.context() as patch:
        patch.setattr(engine.repo, "finish_job", unavailable)
        assert not deliver(engine, delivery)
    row = engine.repo.job(job_id)
    result, checksum = engine.storage.read_result(row)
    assert row["status"] == "RUNNING"
    assert row["attemptCount"] == MAX_ATTEMPTS
    clock.advance(pipeline.settings.work_lease)
    with monkeypatch.context() as patch:
        patch.setattr(engine, "processor", lambda *_: pytest.fail("Recovery must reuse the artifact."))
        engine.tick()
    done = engine.repo.job(job_id)
    assert done["status"] == "SUCCEEDED" and done["finishedAt"] < row["deadlineAt"]
    assert done["attemptCount"] == MAX_ATTEMPTS and done["resultSha256"] == checksum
    assert pipeline.result(job_id)["result"] == result
    assert len(artifacts(engine, done)) == 1


def dispatcher_exit_before_send(settings, clock, job_id):
    def stop(_):
        os._exit(71)

    engine = make_engine(settings, clock=lambda: clock)
    engine.queue.send = stop
    engine.dispatch(job_id)


def test_dispatcher_exit_before_send_preserves_accepted_job(pipeline):
    engine, clock = pipeline.engine, pipeline.clock
    job_id = pipeline.submit("dispatch-crash")
    ctx = multiprocessing.get_context("spawn")
    child = ctx.Process(target=dispatcher_exit_before_send, args=(pipeline.settings, clock(), job_id))
    child.start()
    try:
        child.join(12)
        assert child.exitcode == 71
    finally:
        if child.is_alive():
            child.terminate()
            child.join(3)
    pending = engine.repo.outbox(job_id)
    assert pending["state"] == "PENDING" and pending["sendAttempts"] == 1
    assert pipeline.state(job_id)["status"] == "ACCEPTED"
    engine.tick()
    assert not messages(engine)
    clock.advance(pipeline.settings.dispatch_lease)
    engine.tick()
    assert engine.repo.outbox(job_id)["sendAttempts"] == 2
    assert engine.repo.outbox(job_id)["state"] == "SENT"
    assert engine.repo.finish_dispatch(job_id, pending["dispatchToken"], clock(), "CLOSED") is None
    engine.poll_once(wait=0)
    assert pipeline.state(job_id)["status"] == "SUCCEEDED"


def test_input_is_immutable_and_corrupt_input_fails_permanently(pipeline):
    engine = pipeline.engine
    job_id = pipeline.submit("immutable-input")
    job = engine.repo.job(job_id)
    s3, bucket = engine.storage.client, engine.storage.bucket
    with pytest.raises(ClientError) as conflict:
        s3.put_object(Bucket=bucket, Key=job["inputKey"], Body=b"modified", IfNoneMatch="*")
    assert conflict.value.response["ResponseMetadata"]["HTTPStatusCode"] == 412
    original = engine.storage.read_input(job)
    assert b"product,price" in original
    code, _, body = pipeline.request("POST", "/v1/jobs", key="immutable-input", data={
        "operation": job["operation"], "column": "product", "csv": original.decode(),
    })
    assert code == 409 and body["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    s3.put_object(Bucket=bucket, Key=job["inputKey"], Body=b"out-of-band corruption")
    engine.tick()
    engine.poll_once(wait=0)
    failed = engine.repo.job(job_id)
    assert failed["attemptCount"] == 1 and failed["errorCode"] == "INPUT_INTEGRITY_ERROR"
    assert all(failed[name] == job[name] for name in ("inputKey", "inputSha256", "operation", "column", "requestHash"))
    assert not artifacts(engine, failed)
    assert not messages(engine)


def test_corrupt_result_never_commits_as_success_or_gets_overwritten(pipeline):
    engine = pipeline.engine
    job_id = pipeline.submit("corrupt-result")
    job = engine.repo.job(job_id)
    s3, bucket, key = engine.storage.client, engine.storage.bucket, result_key(job)
    s3.put_object(Bucket=bucket, Key=key, Body=b"out-of-band corruption")
    engine.tick()
    engine.poll_once(wait=0)
    failed = engine.repo.job(job_id)
    assert failed["attemptCount"] == 1 and failed["errorCode"] == "ARTIFACT_INTEGRITY_ERROR"
    assert "resultSha256" not in failed
    assert s3.get_object(Bucket=bucket, Key=key)["Body"].read() == b"out-of-band corruption"
    assert not messages(engine)


def test_acknowledgement_failure_does_not_undo_completion_or_block_batch(pipeline, monkeypatch, caplog):
    engine = pipeline.engine
    jobs = {pipeline.submit("ack-a"), pipeline.submit("ack-b")}
    engine.tick()
    acknowledge = engine.queue.acknowledge
    failed = []

    def drop_first_ack(message):
        if not failed:
            failed.append(message)
            unavailable()
        acknowledge(message)

    with monkeypatch.context() as patch:
        patch.setattr(engine.queue, "acknowledge", drop_first_ack)
        engine.poll_once(count=2, wait=0)
    assert {pipeline.state(job)["status"] for job in jobs} == {"SUCCEEDED"}
    pipeline.status(engine.queue.url, failed[0], 0)
    engine.poll_once(wait=0)
    assert not messages(engine)
    assert {pipeline.state(job)["attemptCount"] for job in jobs} == {1}
    assert len(logs_for(caplog, message_job_id(failed[0]["Body"]), "acknowledgement_uncertain")) == 1


def test_valid_duplicate_in_dlq_does_not_fail_active_job(pipeline):
    engine, clock = pipeline.engine, pipeline.clock
    job_id = pipeline.submit("dlq-duplicate")
    engine.tick()
    [primary] = messages(engine)
    row = engine.repo.claim_job(job_id, clock(), "in-progress", pipeline.settings.work_lease)
    engine.queue.send(job_id)
    for _ in range(MAX_ATTEMPTS):
        [duplicate] = messages(engine)
        assert duplicate["MessageId"] != primary["MessageId"] and not deliver(engine, duplicate)
        pipeline.status(engine.queue.url, duplicate, 0)
    assert not messages(engine)
    sqs = engine.queue.client
    dlq = sqs.get_queue_url(QueueName=pipeline.settings.dlq)["QueueUrl"]
    [isolated] = sqs.receive_message(QueueUrl=dlq, WaitTimeSeconds=0)["Messages"]
    assert message_job_id(isolated["Body"]) == job_id
    engine.tick()
    assert engine.repo.job(job_id) == row
    result = profile_csv(engine.storage.read_input(row), row["operation"], row["column"])
    assert engine.repo.finish_job(job_id, "in-progress", clock(), artifact=engine.storage.put_result(row, result))
    engine.queue.acknowledge(primary)
    assert pipeline.result(job_id)["result"] == result
