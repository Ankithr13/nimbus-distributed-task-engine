import base64
import binascii
import json
import re
from urllib.parse import parse_qs
from uuid import uuid4

from .domain import (
    MAX_BODY, TERMINAL, ApiError, canonical, invalid_request, owner_hash, parse_submission,
    stamp, too_large, unavailable, valid_id,
)
from .engine import RETRYABLE, emit

JOBS = "/v1/jobs"
MONITORING = "/v1/monitoring"
STATUSES = TERMINAL | {"ACCEPTED", "RUNNING"}
JOB_ROUTE = re.compile(r"/v1/jobs/([^/]+)(/result)?")


def response(code, body, request_id, **extra):
    return code, {"Content-Type": "application/json", "Cache-Control": "no-store",
                  "X-Request-Id": request_id, **extra}, body


def error_response(exc, request_id):
    return response(exc.status, {"error": {"code": exc.code, "message": exc.message, "requestId": request_id}},
                    request_id)


def status_view(job):
    result = {key: job[key] for key in ("jobId", "operation", "status")}
    result["attemptCount"] = int(job["attemptCount"])
    for key in ("createdAt", "updatedAt", "firstClaimAt", "finishedAt"):
        if key in job:
            result[key] = stamp(job[key])
    if job["status"] == "SUCCEEDED":
        result["resultUrl"] = f"{JOBS}/{job['jobId']}/result"
    if job["status"] == "FAILED":
        result["error"] = {"code": job["errorCode"]}
    if "lastFailureCode" in job:
        result["lastFailure"] = {"code": job["lastFailureCode"], "at": stamp(job["lastFailureAt"]),
                                 "attempt": int(job["lastFailureAttempt"])}
    return result


def decode_cursor(value, owner, status):
    try:
        if len(value) > 256:
            raise ValueError
        cursor_owner, cursor_status, job_id, created = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
        if (cursor_owner != owner or cursor_status != status or not valid_id(job_id)
                or type(created) is not int or not 0 <= created <= 10**12):
            raise ValueError
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise invalid_request("The pagination cursor is invalid or belongs to another query.") from None
    return job_id, created


def job_page(engine, principal, query):
    try:
        params = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=3)
        if params.keys() - {"limit", "status", "cursor"} or any(len(values) != 1 for values in params.values()):
            raise ValueError
        raw_limit = params.get("limit", ["20"])[0]
        if not re.fullmatch(r"[0-9]{1,3}", raw_limit) or not 1 <= int(raw_limit) <= 100:
            raise ValueError
        status = params.get("status", [None])[0]
        if status is not None and status not in STATUSES:
            raise ValueError
    except ValueError:
        raise invalid_request("Use a valid status, cursor, and a limit between 1 and 100.") from None
    owner = owner_hash(principal)
    start = decode_cursor(params["cursor"][0], owner, status) if "cursor" in params else None
    now = engine.clock()
    jobs, last = engine.repo.job_page(owner, now, int(raw_limit), status, start)
    cursor = base64.urlsafe_b64encode(canonical([owner, status, *last])).decode("ascii") if last else None
    return {"items": [status_view(job) for job in jobs], "nextCursor": cursor, "asOf": stamp(now)}


def handle(engine, method, path, headers, body, principal, request_id=None, *, query=""):
    request_id = request_id or str(uuid4())
    job_id = None
    try:
        if not principal:
            raise ApiError(401, "UNAUTHORIZED", "A valid bearer token is required.")
        if method == "POST" and path == JOBS:
            key = headers.get("idempotency-key", "")
            operation, column, data, digest = parse_submission(body, headers.get("content-type", ""), key)
            job = engine.submit(principal, key, operation, column, data, digest, request_id)
            url = f"{JOBS}/{job['jobId']}"
            return response(202, {"jobId": job["jobId"], "status": job["status"], "statusUrl": url},
                            request_id, Location=url)
        if method == "GET" and path == JOBS:
            return response(200, job_page(engine, principal, query), request_id)
        if method == "GET" and path == MONITORING:
            metrics = {"observedAt": stamp(engine.clock()), **engine.queue_metrics()}
            return response(200, metrics, request_id)
        match = JOB_ROUTE.fullmatch(path)
        if method != "GET" or not match:
            raise ApiError(404, "ROUTE_NOT_FOUND", "The route was not found.")
        job_id = match[1]
        if not valid_id(job_id):
            raise invalid_request("Provide a canonical job ID.")
        job = engine.owned_job(principal, job_id)
        if match[2]:
            return response(200, {"jobId": job_id, "result": engine.result(job)}, request_id)
        return response(200, status_view(job), request_id)
    except ApiError as exc:
        return error_response(exc, request_id)
    except RETRYABLE:
        emit("api_unavailable", requestId=request_id, jobId=job_id)
        return error_response(unavailable(), request_id)


def gateway_request(engine, event):
    """Adapt an API Gateway HTTP API v2 proxy event with JWT authorizer claims."""
    context = event["requestContext"]
    request_id = context.get("requestId") or str(uuid4())
    http = context["http"]
    jwt = context.get("authorizer", {}).get("jwt", {})
    claims = jwt.get("claims", {})
    principal = (claims["iss"], claims["sub"]) if claims.get("iss") and claims.get("sub") else None
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    raw = event.get("body") or ""
    try:
        if event.get("isBase64Encoded"):
            if len(raw) > ((MAX_BODY + 2) // 3) * 4:
                raise too_large()
            raw = base64.b64decode(raw, validate=True)
        else:
            raw = raw.encode("utf-8")
        path = event["rawPath"]
        if principal and http["method"] == "GET" and path == MONITORING and "jobs:monitor" not in (jwt.get("scopes") or []):
            raise ApiError(403, "MONITOR_SCOPE_REQUIRED", "The token needs the jobs:monitor scope.")
        code, out_headers, out_body = handle(engine, http["method"], path, headers, raw, principal, request_id,
                                             query=event.get("rawQueryString", ""))
    except (UnicodeError, binascii.Error):
        code, out_headers, out_body = error_response(invalid_request("Malformed request encoding."), request_id)
    except ApiError as exc:
        code, out_headers, out_body = error_response(exc, request_id)
    return {"statusCode": code, "headers": out_headers, "body": canonical(out_body).decode("ascii")}


def sqs_batch(engine, event, *, has_time=None):
    failures = []
    for record in event["Records"]:
        message_id = record["messageId"]
        if has_time is not None and not has_time():
            failures.append({"itemIdentifier": message_id})
            continue
        receive_count = record.get("attributes", {}).get("ApproximateReceiveCount")
        if not engine.process_message(record["body"], message_id, receive_count):
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
