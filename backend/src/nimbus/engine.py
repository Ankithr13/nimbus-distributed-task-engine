import logging
import os
import random
import socket
import time
from itertools import zip_longest
from uuid import uuid4

from .domain import (
    MAX_ATTEMPTS, TERMINAL, ApiError, InvalidArtifact, InvalidCSV,
    canonical, input_key, owner_hash, profile_csv, result_key, sha, unavailable,
)
from .queue import message_job_id
from .repository import resolved
from .storage import INFRA_ERRORS, InvalidInputArtifact, StorageUnavailable

LOG = logging.getLogger("nimbus")
LOG.setLevel(logging.INFO)
RETRYABLE = (*INFRA_ERRORS, StorageUnavailable, InvalidArtifact)
RETRIES_EXHAUSTED = "RETRIES_EXHAUSTED"


def emit(event, **fields):
    LOG.info(canonical({"event": event, **fields}).decode("ascii"))


def elapsed_ms(started):
    return int((time.monotonic() - started) * 1000)


def epoch():
    return int(time.time())


class Engine:
    def __init__(self, repo, storage, queue, *, clock=epoch, deadline=3600, work_lease=45,
                 dispatch_lease=15, inline_dispatch=True, processor=profile_csv, worker_id=None, queue_monitor=None):
        self.repo, self.storage, self.queue = repo, storage, queue
        self.queue_monitor = queue_monitor
        self.clock = clock
        self.deadline, self.work_lease, self.dispatch_lease = deadline, work_lease, dispatch_lease
        self.inline_dispatch = inline_dispatch
        self.processor = processor
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"

    def _replay(self, owner, key_hash, request_hash, now):
        record = self.repo.idempotency(owner, key_hash)
        if record is None or record["expiresAt"] <= now:
            return None
        if record["requestHash"] != request_hash:
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "The idempotency key already represents another request.")
        job = self.repo.job(record["jobId"])
        if job is None or job["expiresAt"] <= now:
            raise unavailable()
        return job

    def submit(self, principal, key, operation, column, data, digest, request_id):
        owner = owner_hash(principal)
        key_hash = sha(key.encode("ascii"))
        now = self.clock()
        existing = self._replay(owner, key_hash, digest, now)
        if existing is not None:
            emit("job_replayed", jobId=existing["jobId"], requestId=request_id)
            return existing
        job_id = str(uuid4())
        self.storage.put_input(input_key(owner, job_id), data)
        now = self.clock()
        try:
            job = self.repo.create(job_id, owner, key_hash, digest, operation, column, sha(data), now, now + self.deadline)
        except INFRA_ERRORS:
            winner = self._replay(owner, key_hash, digest, self.clock())
            if winner is None:
                raise
            emit("job_replayed", jobId=winner["jobId"], requestId=request_id)
            return winner
        emit("job_accepted", jobId=job_id, requestId=request_id, stateFrom=None, stateTo="ACCEPTED", attempt=0)
        if self.inline_dispatch:
            self.dispatch(job_id)
        return job

    def owned_job(self, principal, job_id):
        job = self.repo.job(job_id)
        if job is None or job["expiresAt"] <= self.clock() or job["ownerHash"] != owner_hash(principal):
            raise ApiError(404, "JOB_NOT_FOUND", "The job was not found.")
        return job

    def queue_metrics(self):
        if self.queue_monitor is None:
            return {"work": None, "deadLetter": None}
        return self.queue_monitor.snapshot()

    def result(self, job):
        if job["status"] == "FAILED":
            raise ApiError(409, "JOB_FAILED", "The job failed.")
        if job["status"] != "SUCCEEDED":
            raise ApiError(409, "RESULT_NOT_READY", "The job is still processing.")
        existing = self.storage.read_result(job)
        if (existing is None or existing[1] != job["resultSha256"] or job["resultKey"] != result_key(job)):
            raise InvalidArtifact("Stored result differs from the committed result.")
        return existing[0]

    def dispatch(self, job_id):
        token = str(uuid4())
        trace = {"jobId": job_id, "workerId": self.worker_id}
        try:
            record = self.repo.claim_dispatch(job_id, self.clock(), token, self.dispatch_lease)
            if record is None:
                return
            trace["dispatchAttempt"] = int(record["sendAttempts"])
            job = self.repo.job(job_id)
            now = self.clock()
            if resolved(job, now) or job["deadlineAt"] <= now:
                if self.repo.finish_dispatch(job_id, token, now, "CLOSED") is not None:
                    emit("dispatch_closed", **trace, stateFrom="PENDING", stateTo="CLOSED")
                return
            if record["dispatchLeaseExpiresAt"] <= now:
                emit("dispatch_uncertain", **trace, errorCode="DISPATCH_LEASE_EXPIRED")
                return
            try:
                self.queue.send(job_id)
            except INFRA_ERRORS:
                now = self.clock()
                delay = random.randint(1, min(60, 2 ** min(trace["dispatchAttempt"], 6)))
                retry_at = min(now + delay, int(job["deadlineAt"]))
                self.repo.retry_dispatch(job_id, token, now, retry_at)
                emit("dispatch_retry", **trace, errorCode="QUEUE_SEND_UNCONFIRMED", retryAt=retry_at)
                return
            if self.repo.finish_dispatch(job_id, token, self.clock(), "SENT") is not None:
                emit("dispatch_sent", **trace, stateFrom="PENDING", stateTo="SENT")
            else:
                emit("dispatch_uncertain", **trace, errorCode="DISPATCH_LEASE_EXPIRED")
        except INFRA_ERRORS:
            emit("dispatch_uncertain", **trace, errorCode="DEPENDENCY_UNAVAILABLE")

    def _delivery_disposition(self, job, now, trace):
        if job is None or job["expiresAt"] <= now:
            emit("delivery_ignored", **trace, errorCode="JOB_ABSENT_OR_EXPIRED")
            return True
        details = {**trace, "state": job["status"], "attempt": int(job["attemptCount"])}
        if job.get("errorCode") == RETRIES_EXHAUSTED:
            # Leave all remaining source copies eligible for native SQS redrive.
            emit("delivery_deferred", **details, errorCode=RETRIES_EXHAUSTED, disposition="redrive")
            return False
        if job["status"] in TERMINAL:
            emit("duplicate_delivery", **details, errorCode="JOB_TERMINAL", disposition="acknowledge")
            return True
        if job.get("leaseExpiresAt", 0) > now:
            emit("duplicate_delivery", **details, errorCode="LEASE_ACTIVE", disposition="retry")
            return False
        emit("delivery_deferred", **details, errorCode="NO_ELIGIBLE_CLAIM", disposition="retry")
        return False

    def _finish(self, job, token, trace, started, *, recovery=False, artifact=None, error=None):
        job_id = job["jobId"]
        updated = self.repo.finish_job(job_id, token, self.clock(), recovery=recovery, artifact=artifact, error=error)
        if updated is not None:
            emit("job_finished", **trace, outcome=updated["status"], errorCode=error,
                 stateFrom=job["status"], stateTo=updated["status"], recovered=recovery,
                 attempt=int(updated["attemptCount"]), lastFailureCode=updated.get("lastFailureCode"),
                 processingDurationMs=elapsed_ms(started),
                 durationSeconds=int(updated["finishedAt"] - updated["createdAt"]))
            return True
        emit("completion_fenced", **trace, attempt=int(job["attemptCount"]), errorCode="OWNERSHIP_LOST")
        return self._delivery_disposition(self.repo.job(job_id), self.clock(), trace)

    def _work(self, job, token, trace, started):
        try:
            existing = self.storage.read_result(job)
            if existing is not None:
                emit("artifact_reused", **trace, attempt=int(job["attemptCount"]))
                artifact = (result_key(job), existing[1])
            else:
                result = self.processor(self.storage.read_input(job), job["operation"], job.get("column"))
                fresh = self.repo.job(job["jobId"])
                now = self.clock()
                if (resolved(fresh, now) or fresh.get("leaseToken") != token
                        or fresh["leaseExpiresAt"] <= now or fresh["deadlineAt"] <= now):
                    return self._delivery_disposition(fresh, now, trace)
                artifact = self.storage.put_result(job, result)
        except InvalidCSV:
            return self._finish(job, token, trace, started, error="INVALID_CSV")
        except InvalidInputArtifact:
            return self._finish(job, token, trace, started, error="INPUT_INTEGRITY_ERROR")
        except InvalidArtifact:
            return self._finish(job, token, trace, started, error="ARTIFACT_INTEGRITY_ERROR")
        return self._finish(job, token, trace, started, artifact=artifact)

    def process_message(self, body, message_id, receive_count=None):
        started = time.monotonic()
        job_id = message_job_id(body)
        trace = {"jobId": job_id, "messageId": message_id, "workerId": self.worker_id,
                 "receiveCount": int(receive_count) if receive_count is not None else None}
        if job_id is None:
            emit("invalid_message", **trace, errorCode="INVALID_ENVELOPE", disposition="redrive")
            return False
        token = str(uuid4())
        job = None
        try:
            now = self.clock()
            job = self.repo.claim_job(job_id, now, token, self.work_lease)
            if job is None:
                return self._delivery_disposition(self.repo.job(job_id), self.clock(), trace)
            attempt = int(job["attemptCount"])
            emit("job_claimed", **trace, attempt=attempt, stateFrom="ACCEPTED" if attempt == 1 else "RUNNING",
                 stateTo="RUNNING")
            return self._work(job, token, trace, started)
        except Exception as exc:
            # Isolate unexpected per-job failures so healthy records can finish the batch.
            if isinstance(exc, StorageUnavailable):
                reason = "INPUT_UNAVAILABLE"
            elif isinstance(exc, INFRA_ERRORS):
                reason = "DEPENDENCY_UNAVAILABLE"
            else:
                reason = "WORKER_ERROR"
            recorded = False
            if job is not None:
                try:
                    recorded = self.repo.record_retry(job_id, token, self.clock(), reason) is not None
                except INFRA_ERRORS:
                    # Keep the message unacknowledged even if the diagnostic write is unavailable.
                    pass
            emit("worker_retry", **trace, attempt=int(job["attemptCount"]) if job is not None else None,
                 errorCode=reason, errorType=type(exc).__name__, diagnosticsPersisted=recorded,
                 processingDurationMs=elapsed_ms(started))
            return False

    def recover(self, job_id):
        started = time.monotonic()
        token = str(uuid4())
        trace = {"jobId": job_id, "workerId": self.worker_id}
        try:
            job = self.repo.claim_recovery(job_id, self.clock(), token, self.work_lease)
            if job is None:
                return
            if job["status"] == "ACCEPTED":
                outbox = self.repo.outbox(job_id)
                error = "JOB_DEADLINE_EXCEEDED" if outbox and outbox["state"] == "SENT" else "DISPATCH_TIMEOUT"
            else:
                try:
                    existing = self.storage.read_result(job)
                except InvalidArtifact:
                    self._finish(job, token, trace, started, recovery=True, error="ARTIFACT_INTEGRITY_ERROR")
                    return
                if existing is not None:
                    emit("artifact_reused", **trace, attempt=int(job["attemptCount"]))
                    self._finish(job, token, trace, started, recovery=True, artifact=(result_key(job), existing[1]))
                    return
                error = RETRIES_EXHAUSTED if job["attemptCount"] >= MAX_ATTEMPTS else "JOB_DEADLINE_EXCEEDED"
            self._finish(job, token, trace, started, recovery=True, error=error)
        except INFRA_ERRORS:
            emit("recovery_retry", **trace, errorCode="DEPENDENCY_UNAVAILABLE")

    def tick(self, *, has_time=None, start_shard=0):
        now = self.clock()
        recoveries = self.repo.due("DEADLINE", now, start_shard=start_shard, has_time=has_time)
        dispatches = self.repo.due("DISPATCH", now, start_shard=start_shard, has_time=has_time)
        pending = zip_longest(recoveries, dispatches)
        counts = {"recoveries": 0, "dispatches": 0, "deferred": False}
        while has_time is None or has_time():
            recovery_id, dispatch_id = next(pending, (None, None))
            if recovery_id is None and dispatch_id is None:
                counts["deferred"] = has_time is not None and not has_time()
                return counts
            for job_id, action, key in ((recovery_id, self.recover, "recoveries"),
                                        (dispatch_id, self.dispatch, "dispatches")):
                if job_id is None:
                    continue
                if has_time is not None and not has_time():
                    counts["deferred"] = True
                    return counts
                action(job_id)
                counts[key] += 1
        counts["deferred"] = True
        return counts

    def poll_once(self, count=1, wait=2):
        for item in self.queue.receive(count, wait):
            receive_count = item.get("Attributes", {}).get("ApproximateReceiveCount")
            if self.process_message(item["Body"], item["MessageId"], receive_count):
                try:
                    self.queue.acknowledge(item)
                except INFRA_ERRORS:
                    emit("acknowledgement_uncertain", jobId=message_job_id(item["Body"]),
                         workerId=self.worker_id, messageId=item["MessageId"], errorCode="DEPENDENCY_UNAVAILABLE")
