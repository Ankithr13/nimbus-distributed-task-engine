from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from .domain import DAY, MAX_ATTEMPTS, TERMINAL, input_key, sha

INDEX = "DueIndex"
OWNER_INDEX = "OwnerJobsIndex"
OWNER_FIELDS = (
    "jobId", "operation", "status", "attemptCount", "updatedAt", "firstClaimAt", "finishedAt",
    "errorCode", "lastFailureCode", "lastFailureAt", "lastFailureAttempt",
)
SHARDS = 4
LEASE_AVAILABLE = "(attribute_not_exists(leaseExpiresAt) OR leaseExpiresAt<=:now)"
RECOVERY_DUE = "(deadlineAt<=:now OR (#status=:running AND attemptCount>=:max))"
LEASE_FENCE = "leaseToken=:token AND leaseMode=:mode AND leaseExpiresAt>:now AND expiresAt>:now"
_serializer = TypeSerializer()
_deserializer = TypeDeserializer()


def _encode(values):
    return {name: _serializer.serialize(value) for name, value in values.items()}


def _decode(values):
    return {name: _deserializer.deserialize(value) for name, value in values.items()}


def _key(job_id, kind="META"):
    return {"PK": f"JOB#{job_id}", "SK": kind}


def _idem_key(owner_hash, key_hash):
    return {"PK": f"OWNER#{owner_hash}", "SK": f"IDEMP#{key_hash}"}


def _partition(kind, shard):
    return f"{kind}#{shard}"


def _sort(when, job_id):
    return f"{when:012d}#{job_id}"


def _due_fields(kind, job_id, when):
    shard = int(sha(job_id.encode("ascii"))[:8], 16) % SHARDS
    return {"duePk": _partition(kind, shard), "dueSk": _sort(when, job_id)}


class Repository:
    def __init__(self, client, table):
        self.client = client
        self.table = table

    def _get(self, key):
        response = self.client.get_item(TableName=self.table, Key=_encode(key), ConsistentRead=True)
        return _decode(response["Item"]) if "Item" in response else None

    def job(self, job_id):
        return self._get(_key(job_id))

    def job_page(self, owner, now, limit, status=None, start=None):
        values = {":owner": owner, ":cutoff": now - 7 * DAY}
        options = {}
        if status is not None:
            values[":status"] = status
            options.update(FilterExpression="#status = :status", ExpressionAttributeNames={"#status": "status"})
        if start is not None:
            job_id, created_at = start
            options["ExclusiveStartKey"] = _encode({**_key(job_id), "ownerHash": owner, "createdAt": created_at})
        response = self.client.query(
            TableName=self.table, IndexName=OWNER_INDEX, Limit=limit, ScanIndexForward=False,
            KeyConditionExpression="ownerHash = :owner AND createdAt > :cutoff",
            ExpressionAttributeValues=_encode(values), **options,
        )
        cursor = None
        if "LastEvaluatedKey" in response:
            key = _decode(response["LastEvaluatedKey"])
            cursor = (key["PK"].removeprefix("JOB#"), int(key["createdAt"]))
        return [_decode(item) for item in response["Items"]], cursor

    def outbox(self, job_id):
        return self._get(_key(job_id, "DISPATCH"))

    def idempotency(self, owner_hash, key_hash):
        return self._get(_idem_key(owner_hash, key_hash))

    def create(self, job_id, owner_hash, key_hash, request_hash, operation, column, input_sha, now, deadline):
        expires = now + 7 * DAY
        job = {
            **_key(job_id), **_due_fields("DEADLINE", job_id, deadline),
            "jobId": job_id, "ownerHash": owner_hash, "requestHash": request_hash,
            "operation": operation, "inputKey": input_key(owner_hash, job_id), "inputSha256": input_sha,
            "status": "ACCEPTED", "attemptCount": 0, "createdAt": now, "updatedAt": now,
            "deadlineAt": deadline, "expiresAt": expires,
        }
        if column is not None:
            job["column"] = column
        dispatch = {
            **_key(job_id, "DISPATCH"), **_due_fields("DISPATCH", job_id, now), "state": "PENDING",
            "nextAttemptAt": now, "sendAttempts": 0, "expiresAt": expires,
        }
        idem = {**_idem_key(owner_hash, key_hash), "jobId": job_id, "requestHash": request_hash,
                "expiresAt": now + DAY}

        def put(item, condition, **options):
            return {"Put": {"TableName": self.table, "Item": _encode(item),
                            "ConditionExpression": condition, **options}}

        self.client.transact_write_items(ClientRequestToken=job_id, TransactItems=[
            put(job, "attribute_not_exists(PK)"),
            put(dispatch, "attribute_not_exists(PK)"),
            put(idem, "attribute_not_exists(PK) OR expiresAt <= :now", ExpressionAttributeValues=_encode({":now": now})),
        ])
        return job

    def _update(self, key, update, condition, values, names=None):
        options = {"ExpressionAttributeNames": names} if names else {}
        try:
            response = self.client.update_item(
                TableName=self.table, Key=_encode(key), UpdateExpression=update,
                ConditionExpression=condition, ExpressionAttributeValues=_encode(values),
                ReturnValues="ALL_NEW", **options,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return _decode(response["Attributes"])

    def claim_dispatch(self, job_id, now, token, lease):
        until = now + lease
        return self._update(
            _key(job_id, "DISPATCH"),
            "SET dispatchToken=:token, dispatchLeaseExpiresAt=:until, dueSk=:due ADD sendAttempts :one",
            "#state=:pending AND expiresAt>:now AND nextAttemptAt<=:now "
            "AND (attribute_not_exists(dispatchLeaseExpiresAt) OR dispatchLeaseExpiresAt<=:now)",
            {":token": token, ":until": until, ":due": _sort(until, job_id), ":one": 1,
             ":pending": "PENDING", ":now": now}, {"#state": "state"},
        )

    def finish_dispatch(self, job_id, token, now, state):
        return self._update(
            _key(job_id, "DISPATCH"),
            "SET #state=:state REMOVE duePk, dueSk, dispatchToken, dispatchLeaseExpiresAt",
            "#state=:pending AND dispatchToken=:token AND dispatchLeaseExpiresAt>:now",
            {":state": state, ":pending": "PENDING", ":token": token, ":now": now}, {"#state": "state"},
        )

    def retry_dispatch(self, job_id, token, now, retry_at):
        return self._update(
            _key(job_id, "DISPATCH"),
            "SET nextAttemptAt=:retry, dueSk=:due REMOVE dispatchToken, dispatchLeaseExpiresAt",
            "#state=:pending AND dispatchToken=:token AND dispatchLeaseExpiresAt>:now",
            {":retry": retry_at, ":due": _sort(retry_at, job_id), ":pending": "PENDING",
             ":token": token, ":now": now}, {"#state": "state"},
        )

    def claim_job(self, job_id, now, token, lease):
        until = now + lease
        assignments = ("#status=:running, updatedAt=:now, leaseToken=:token, leaseExpiresAt=:until, "
                       "leaseMode=:work, firstClaimAt=if_not_exists(firstClaimAt, :now)")
        eligible = ("expiresAt>:now AND deadlineAt>:now AND (#status=:accepted OR #status=:running) "
                    f"AND {LEASE_AVAILABLE}")
        values = {":running": "RUNNING", ":accepted": "ACCEPTED", ":now": now, ":token": token,
                  ":until": until, ":work": "WORK", ":one": 1, ":last": MAX_ATTEMPTS - 1}
        names = {"#status": "status"}
        key = _key(job_id)
        claimed = self._update(key, f"SET {assignments} ADD attemptCount :one",
                               f"{eligible} AND attemptCount<:last", values, names)
        if claimed is not None:
            return claimed
        # A hard crash on the final claim must leave a due row without a second write.
        return self._update(key, f"SET {assignments}, dueSk=:due ADD attemptCount :one",
                            f"{eligible} AND attemptCount=:last",
                            {**values, ":due": _sort(until, job_id)}, names)

    def record_retry(self, job_id, token, now, reason):
        return self._update(
            _key(job_id),
            "SET lastFailureCode=:reason, lastFailureAt=:now, lastFailureAttempt=attemptCount, updatedAt=:now",
            f"{LEASE_FENCE} AND #status=:running AND deadlineAt>:now",
            {":token": token, ":mode": "WORK", ":now": now, ":reason": reason, ":running": "RUNNING"},
            {"#status": "status"},
        )

    def claim_recovery(self, job_id, now, token, lease):
        until = now + lease
        return self._update(
            _key(job_id),
            "SET leaseToken=:token, leaseExpiresAt=:until, leaseMode=:recovery, dueSk=:due",
            f"expiresAt>:now AND (#status=:accepted OR #status=:running) AND {RECOVERY_DUE} "
            f"AND {LEASE_AVAILABLE}",
            {":recovery": "RECOVERY", ":running": "RUNNING", ":accepted": "ACCEPTED", ":now": now,
             ":max": MAX_ATTEMPTS, ":token": token, ":until": until, ":due": _sort(until, job_id)},
            {"#status": "status"},
        )

    def finish_job(self, job_id, token, now, *, recovery=False, artifact=None, error=None):
        if (artifact is None) == (error is None):
            raise ValueError("Provide exactly one outcome.")
        mode = "RECOVERY" if recovery else "WORK"
        state = "SUCCEEDED" if artifact is not None else "FAILED"
        values = {":token": token, ":mode": mode, ":now": now, ":state": state, ":running": "RUNNING"}
        states = "#status=:running"
        if recovery and error is not None:
            states = "(#status=:running OR #status=:accepted)"
            values[":accepted"] = "ACCEPTED"
        if recovery:
            values[":max"] = MAX_ATTEMPTS
        eligibility = RECOVERY_DUE if recovery else "deadlineAt>:now"
        condition = f"{LEASE_FENCE} AND {states} AND {eligibility}"
        assignments = "#status=:state, updatedAt=:now, finishedAt=:now"
        if artifact is None:
            assignments += ", errorCode=:error"
            values[":error"] = error
        else:
            assignments += ", resultKey=:key, resultSha256=:checksum"
            values[":key"], values[":checksum"] = artifact
        return self._update(
            _key(job_id),
            f"SET {assignments} REMOVE leaseToken, leaseExpiresAt, leaseMode, duePk, dueSk",
            condition, values, {"#status": "status"},
        )

    def due(self, kind, now, per_shard=25, *, start_shard=0, has_time=None):
        for offset in range(SHARDS):
            shard = (start_shard + offset) % SHARDS
            values = _encode({":partition": _partition(kind, shard), ":before": _sort(now, "~")})
            options = {}
            remaining = per_shard
            while remaining:
                if has_time is not None and not has_time():
                    return
                response = self.client.query(
                    TableName=self.table, IndexName=INDEX, Limit=remaining,
                    KeyConditionExpression="duePk=:partition AND dueSk<=:before",
                    ExpressionAttributeValues=values, **options,
                )
                for item in response["Items"]:
                    yield _decode(item)["PK"].removeprefix("JOB#")
                remaining -= len(response["Items"])
                if "LastEvaluatedKey" not in response:
                    break
                options = {"ExclusiveStartKey": response["LastEvaluatedKey"]}


def resolved(job, now):
    return job is None or job["expiresAt"] <= now or job["status"] in TERMINAL
