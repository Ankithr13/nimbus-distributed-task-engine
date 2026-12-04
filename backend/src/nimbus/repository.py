from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from .domain import DAY, MAX_ATTEMPTS, TERMINAL, input_key, sha

INDEX = "DueIndex"
SHARDS = 4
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
        return self._update(
            _key(job_id),
            "SET #status=:running, updatedAt=:now, leaseToken=:token, leaseExpiresAt=:until, leaseMode=:work, "
            "firstClaimAt=if_not_exists(firstClaimAt, :now) ADD attemptCount :one",
            "expiresAt>:now AND deadlineAt>:now AND attemptCount<:max "
            "AND (#status=:accepted OR #status=:running) "
            "AND (attribute_not_exists(leaseExpiresAt) OR leaseExpiresAt<=:now)",
            {":running": "RUNNING", ":accepted": "ACCEPTED", ":now": now, ":token": token,
             ":until": now + lease, ":work": "WORK", ":one": 1, ":max": MAX_ATTEMPTS},
            {"#status": "status"},
        )

    def claim_recovery(self, job_id, now, token, lease):
        until = now + lease
        return self._update(
            _key(job_id),
            "SET leaseToken=:token, leaseExpiresAt=:until, leaseMode=:recovery, dueSk=:due",
            "expiresAt>:now AND deadlineAt<=:now AND (#status=:accepted OR #status=:running) "
            "AND (attribute_not_exists(leaseExpiresAt) OR leaseExpiresAt<=:now)",
            {":recovery": "RECOVERY", ":running": "RUNNING", ":accepted": "ACCEPTED", ":now": now,
             ":token": token, ":until": until, ":due": _sort(until, job_id)}, {"#status": "status"},
        )

    def finish_job(self, job_id, token, now, *, recovery=False, artifact=None, error=None):
        if (artifact is None) == (error is None):
            raise ValueError("Provide exactly one outcome.")
        mode = "RECOVERY" if recovery else "WORK"
        state = "SUCCEEDED" if artifact is not None else "FAILED"
        condition = "leaseToken=:token AND leaseMode=:mode AND leaseExpiresAt>:now AND expiresAt>:now"
        values = {":token": token, ":mode": mode, ":now": now, ":state": state, ":running": "RUNNING"}
        if recovery and error is not None:
            condition += " AND (#status=:running OR #status=:accepted) AND deadlineAt<=:now"
            values[":accepted"] = "ACCEPTED"
        else:
            condition += " AND #status=:running AND deadlineAt" + ("<=:now" if recovery else ">:now")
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

    def due(self, kind, now, per_shard=25):
        for shard in range(SHARDS):
            values = _encode({":partition": _partition(kind, shard), ":before": _sort(now, "~")})
            options = {}
            remaining = per_shard
            while remaining:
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
