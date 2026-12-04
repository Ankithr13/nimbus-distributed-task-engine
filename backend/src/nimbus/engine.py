import logging
import os
import random
import socket
import time
from uuid import uuid4

from .domain import (
    MAX_ATTEMPTS, ApiError, InvalidArtifact, InvalidCSV,
    canonical, input_key, profile_csv, result_key, sha, unavailable,
)
from .queue import message_job_id
from .repository import resolved
from .storage import INFRA_ERRORS, StorageUnavailable

LOG = logging.getLogger("nimbus")
LOG.setLevel(logging.INFO)
RETRYABLE = (*INFRA_ERRORS, StorageUnavailable, InvalidArtifact)


def emit(event, **fields):
    LOG.info(canonical({"event": event, **fields}).decode("ascii"))


def epoch():
    return int(time.time())


class Engine:
    def __init__(self, repo, storage, queue, *, clock=epoch, deadline=3600, work_lease=45,
                 dispatch_lease=15, inline_dispatch=True, processor=profile_csv, worker_id=None):
        self.repo, self.storage, self.queue = repo, storage, queue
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
        owner = sha(canonical(list(principal)))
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
        emit("job_accepted", jobId=job_id, requestId=request_id)
        if self.inline_dispatch:
            self.dispatch(job_id)
        return job

    def owned_job(self, principal, job_id):
        job = self.repo.job(job_id)
        if job is None or job["expiresAt"] <= self.clock() or job["ownerHash"] != sha(canonical(list(principal))):
            raise ApiError(404, "JOB_NOT_FOUND", "The job was not found.")
        return job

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
        try:
            record = self.repo.claim_dispatch(job_id, self.clock(), token, self.dispatch_lease)
            if record is None:
                return
            job = self.repo.job(job_id)
            now = self.clock()
            if resolved(job, now) or job["deadlineAt"] <= now:
                self.repo.finish_dispatch(job_id, token, now, "CLOSED")
                return
            if record["dispatchLeaseExpiresAt"] <= now:
                return
            try:
                self.queue.send(job_id)
            except INFRA_ERRORS:
                now = self.clock()
                delay = random.randint(1, min(60, 2 ** min(int(record["sendAttempts"]), 6)))
                self.repo.retry_dispatch(job_id, token, now, min(now + delay, int(job["deadlineAt"])))
                emit("dispatch_retry", jobId=job_id, sendAttempts=int(record["sendAttempts"]))
                return
            updated = self.repo.finish_dispatch(job_id, token, self.clock(), "SENT")
            emit("dispatch_sent" if updated else "dispatch_uncertain", jobId=job_id)
        except INFRA_ERRORS:
            emit("dispatch_uncertain", jobId=job_id)

    def _finish(self, job, token, *, recovery=False, artifact=None, error=None):
        job_id = job["jobId"]
        updated = self.repo.finish_job(job_id, token, self.clock(), recovery=recovery, artifact=artifact, error=error)
        if updated is not None:
            emit("job_finished", jobId=job_id, outcome=updated["status"], errorCode=error,
                 attempt=int(updated["attemptCount"]), workerId=self.worker_id, recovered=recovery,
                 durationSeconds=int(updated["finishedAt"] - updated["createdAt"]))
            return True
        return resolved(self.repo.job(job_id), self.clock())

    def process_message(self, body, message_id):
        job_id = message_job_id(body)
        if job_id is None:
            emit("invalid_message", messageId=message_id, workerId=self.worker_id)
            return False
        try:
            now = self.clock()
            token = str(uuid4())
            job = self.repo.claim_job(job_id, now, token, self.work_lease)
            if job is None:
                return resolved(self.repo.job(job_id), self.clock())
            emit("job_claimed", jobId=job_id, messageId=message_id, attempt=int(job["attemptCount"]),
                 workerId=self.worker_id)
            existing = self.storage.read_result(job)
            if existing is not None:
                emit("artifact_reused", jobId=job_id, messageId=message_id)
                return self._finish(job, token, artifact=(result_key(job), existing[1]))
            try:
                result = self.processor(self.storage.read_input(job), job["operation"], job.get("column"))
            except InvalidCSV:
                return self._finish(job, token, error="INVALID_CSV")
            fresh = self.repo.job(job_id)
            now = self.clock()
            if resolved(fresh, now):
                return True
            if (fresh.get("leaseToken") != token or fresh["leaseExpiresAt"] <= now or fresh["deadlineAt"] <= now):
                return False
            artifact = self.storage.put_result(job, result)
            return self._finish(job, token, artifact=artifact)
        except RETRYABLE:
            emit("worker_retry", jobId=job_id, messageId=message_id, workerId=self.worker_id)
            return False

    def recover(self, job_id):
        token = str(uuid4())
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
                    self._finish(job, token, recovery=True, error="ARTIFACT_INTEGRITY_ERROR")
                    return
                if existing is not None:
                    self._finish(job, token, recovery=True, artifact=(result_key(job), existing[1]))
                    return
                error = "RETRIES_EXHAUSTED" if job["attemptCount"] >= MAX_ATTEMPTS else "JOB_DEADLINE_EXCEEDED"
            self._finish(job, token, recovery=True, error=error)
        except RETRYABLE:
            emit("deadline_recovery_retry", jobId=job_id)

    def tick(self):
        now = self.clock()
        for job_id in self.repo.due("DISPATCH", now):
            self.dispatch(job_id)
        for job_id in self.repo.due("DEADLINE", now):
            self.recover(job_id)

    def poll_once(self, count=1, wait=2):
        for item in self.queue.receive(count, wait):
            if self.process_message(item["Body"], item["MessageId"]):
                self.queue.acknowledge(item)
