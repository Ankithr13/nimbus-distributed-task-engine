import json
from urllib.parse import urlencode

from botocore.exceptions import EndpointConnectionError

from nimbus.domain import DAY
from nimbus.http_api import gateway_request


def test_owner_history_pages_filter_and_expiry(pipeline, monkeypatch):
    def forbidden_scan(**kwargs):
        raise AssertionError("dashboard must not scan")

    monkeypatch.setattr(pipeline.engine.repo.client, "scan", forbidden_scan)
    first = pipeline.submit("oldest")
    pipeline.clock.advance(1)
    second = pipeline.submit("newest")
    outsider = pipeline.submit("private", token=pipeline.observer)

    code, _, page = pipeline.request("GET", "/v1/jobs?limit=1")
    assert code == 200 and [item["jobId"] for item in page["items"]] == [second]
    query = urlencode({"limit": 1, "cursor": page["nextCursor"]})
    assert pipeline.request("GET", f"/v1/jobs?{query}", token=pipeline.observer)[0] == 400
    assert pipeline.request("GET", f"/v1/jobs?{query}&status=ACCEPTED")[0] == 400
    assert [item["jobId"] for item in pipeline.request("GET", f"/v1/jobs?{query}")[2]["items"]] == [first]
    assert [item["jobId"] for item in pipeline.request("GET", "/v1/jobs", token=pipeline.observer)[2]["items"]] == [outsider]
    assert pipeline.request("GET", "/v1/jobs", token=False)[0] == 401

    pipeline.clock.advance(7 * DAY - 1)
    assert [item["jobId"] for item in pipeline.request("GET", "/v1/jobs?status=ACCEPTED")[2]["items"]] == [second]
    assert pipeline.request("GET", "/v1/jobs?status=FAILED")[2]["items"] == []
    for invalid in ("limit=101", "limit=1&limit=2", "status=QUEUED", "cursor=garbage", "unknown=value"):
        assert pipeline.request("GET", f"/v1/jobs?{invalid}")[0] == 400


def test_monitor_has_measured_zero_positive_and_unavailable(pipeline, monkeypatch):
    path = "/v1/monitoring"
    engine = pipeline.engine
    assert pipeline.request("GET", path, token=False)[0] == 401
    code, _, snapshot = pipeline.request("GET", path)
    assert code == 200 and snapshot["work"]["visible"] == 0 and snapshot["deadLetter"]["visible"] == 0
    engine.dispatch(pipeline.submit())
    assert pipeline.request("GET", path)[2]["work"]["visible"] == 1

    original = engine.queue_monitor.client.get_queue_attributes

    def read_depth(**kwargs):
        if kwargs["QueueUrl"] == engine.queue_monitor.dead_letter_url:
            raise EndpointConnectionError(endpoint_url="http://127.0.0.1")
        return original(**kwargs)

    monkeypatch.setattr(engine.queue_monitor.client, "get_queue_attributes", read_depth)
    snapshot = pipeline.request("GET", path)[2]
    assert snapshot["work"]["visible"] == 1
    assert snapshot["deadLetter"] is None


def test_cloud_monitor_scope_and_additive_job_diagnostics(pipeline):
    jwt = {"claims": {"iss": "nimbus-local", "sub": "owner"}, "scopes": ["jobs:read"]}
    event = {"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": jwt}},
             "rawPath": "/v1/monitoring"}
    assert gateway_request(pipeline.engine, event)["statusCode"] == 403
    jwt["scopes"].append("jobs:monitor")
    assert gateway_request(pipeline.engine, event)["statusCode"] == 200

    job_id = pipeline.submit("diagnostics")
    repo, now = pipeline.engine.repo, pipeline.clock()
    repo.claim_job(job_id, now, "fixture", 10)
    repo.record_retry(job_id, "fixture", now, "DEPENDENCY_UNAVAILABLE")
    reply = gateway_request(pipeline.engine, {**event, "rawPath": "/v1/jobs", "rawQueryString": "limit=1&status=RUNNING"})
    [job] = json.loads(reply["body"])["items"]
    assert job["jobId"] == job_id
    assert job["firstClaimAt"] == job["createdAt"]
    assert job["lastFailure"] == {"code": "DEPENDENCY_UNAVAILABLE", "at": job["createdAt"], "attempt": 1}
