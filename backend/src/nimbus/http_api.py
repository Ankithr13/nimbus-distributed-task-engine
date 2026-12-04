import base64
import binascii
import re
from uuid import uuid4

from .domain import MAX_BODY, ApiError, canonical, invalid_request, parse_submission, stamp, too_large, unavailable, valid_id
from .engine import RETRYABLE, emit

JOBS = "/v1/jobs"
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
    for key in ("createdAt", "updatedAt", "finishedAt"):
        if key in job:
            result[key] = stamp(job[key])
    if job["status"] == "SUCCEEDED":
        result["resultUrl"] = f"{JOBS}/{job['jobId']}/result"
    if job["status"] == "FAILED":
        result["error"] = {"code": job["errorCode"]}
    return result


def handle(engine, method, path, headers, body, principal, request_id=None):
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
    claims = context.get("authorizer", {}).get("jwt", {}).get("claims", {})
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
        code, out_headers, out_body = handle(engine, http["method"], event["rawPath"], headers, raw,
                                             principal, request_id)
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
