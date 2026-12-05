from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nimbus import aws
from nimbus.engine import Engine
from nimbus.repository import Repository


@pytest.mark.parametrize("role", ["api", "dispatcher", "worker"])
def test_cloud_engine_default_credentials_and_role_dependencies(monkeypatch, role, capsys):
    for name, value in {
        "AWS_REGION": "us-east-1", "NIMBUS_JOB_TABLE": "jobs", "NIMBUS_BUCKET": "artifacts",
        "NIMBUS_WORK_LEASE_SECONDS": "45", "NIMBUS_DISPATCH_LEASE_SECONDS": "15",
        "NIMBUS_DEADLINE_SECONDS": "3600",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("NIMBUS_QUEUE_URL", raising=False)
    if role in {"api", "dispatcher"}:
        monkeypatch.setenv("NIMBUS_QUEUE_URL", "queue")
    if role == "api":
        monkeypatch.setenv("NIMBUS_DLQ_URL", "dead-letter")
    session = Mock()
    session_factory = Mock(return_value=session)
    monkeypatch.setattr(aws.boto3.session, "Session", session_factory)
    monkeypatch.setattr(aws.LOG, "handlers", [])
    monkeypatch.setattr(aws.LOG, "propagate", True)
    aws.engine_for.cache_clear()
    try:
        engine = aws.engine_for(role)
        assert aws.engine_for(role) is engine
        session_factory.assert_called_once_with(region_name="us-east-1")
        assert [call.args[0] for call in session.client.call_args_list] == (
            ["dynamodb", "s3", "sqs"] if role != "worker" else ["dynamodb", "s3"]
        )
        assert all(call.kwargs["config"].ignore_configured_endpoint_urls for call in session.client.call_args_list)
        assert engine.work_lease == 45 and engine.deadline == 3600 and not engine.inline_dispatch
        aws.emit("verify_cloud_log", jobId="example")
        assert capsys.readouterr().out.strip() == '{"event":"verify_cloud_log","jobId":"example"}'
    finally:
        aws.engine_for.cache_clear()


def test_api_uses_gateway_jwt_context(monkeypatch):
    engine = Mock()
    monkeypatch.setattr(aws, "engine_for", lambda _: engine)
    event = {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/v1/jobs/id"}
    assert aws.api_handler(event, None)["statusCode"] == 401
    engine.owned_job.assert_not_called()


def test_worker_reports_unstarted_batch_records_when_time_runs_low(monkeypatch):
    engine = Mock()
    engine.process_message.return_value = True
    monkeypatch.setattr(aws, "engine_for", lambda _: engine)
    context = Mock()
    context.get_remaining_time_in_millis.side_effect = [30_000, 19_000, 18_000]
    event = {"Records": [{"messageId": str(i), "body": "payload"} for i in range(3)]}
    assert aws.worker_handler(event, context) == {
        "batchItemFailures": [{"itemIdentifier": "1"}, {"itemIdentifier": "2"}],
    }
    engine.process_message.assert_called_once_with("payload", "0", None)


def test_due_index_stops_before_querying_another_shard_as_time_runs_low():
    client = Mock()
    client.query.return_value = {"Items": []}
    repo = Repository(client, "jobs")
    budget = iter([True, False])
    assert list(repo.due("DEADLINE", 0, start_shard=2, has_time=lambda: next(budget))) == []
    client.query.assert_called_once()
    values = client.query.call_args.kwargs["ExpressionAttributeValues"]
    assert values[":partition"] == {"S": "DEADLINE#2"}


def test_dispatcher_rotates_shards_and_defers_unstarted_records(monkeypatch):
    repo = Mock()
    repo.due.side_effect = lambda kind, *args, **options: iter({
        "DEADLINE": ["recovery"], "DISPATCH": ["dispatch", "later"],
    }[kind])
    engine = Engine(repo, None, None, clock=lambda: 180)
    monkeypatch.setattr(engine, "recover", Mock())
    monkeypatch.setattr(engine, "dispatch", Mock())
    monkeypatch.setattr(aws, "engine_for", lambda _: engine)
    remaining = iter([40_000, 20_000, 12_000])
    context = SimpleNamespace(aws_request_id="request", get_remaining_time_in_millis=lambda: next(remaining))

    assert aws.dispatcher_handler({}, context) == {"recoveries": 1, "dispatches": 0, "deferred": True}
    assert [call.kwargs["start_shard"] for call in repo.due.call_args_list] == [3, 3]
    engine.recover.assert_called_once_with("recovery")
    engine.dispatch.assert_not_called()
