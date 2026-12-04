import json
from uuid import uuid4

import pytest

from nimbus.domain import (
    AGGREGATE, PROFILE, ApiError, InvalidArtifact, InvalidCSV, artifact_metadata, canonical,
    parse_submission, profile_csv, sha, valid_result, validate_artifact,
)
from nimbus.emulator import Settings
from nimbus.queue import envelope, message_job_id


def test_profile_and_numeric_summary():
    assert profile_csv(b'name,qty\n"two\nlines",1.25\ncat,-2\nblank, \nfox,.25\n', PROFILE, None) == {
        "rowCount": 4, "columns": [{"name": "name", "nonEmptyCount": 4}, {"name": "qty", "nonEmptyCount": 3}]
    }
    assert profile_csv(b"name,qty\na,1.25\nb,-2\nc, \nd,.25\n", AGGREGATE, "qty") == {
        "rowCount": 4, "column": "qty", "count": 3, "sum": "-0.5",
        "mean": "-0.166666666667", "minimum": "-2", "maximum": "1.25",
    }
    assert profile_csv(b"qty\n", AGGREGATE, "qty") == {
        "rowCount": 0, "column": "qty", "count": 0, "sum": "0", "mean": None, "minimum": None, "maximum": None,
    }
    assert profile_csv(b"qty\n-0.000\n", AGGREGATE, "qty")["minimum"] == "0"
    assert profile_csv(b"qty\n999999999999999999\n888888888888888888\n", AGGREGATE, "qty")["sum"] == "1888888888888888887"


@pytest.mark.parametrize("data,operation,column", [
    (b"", PROFILE, None), (b" \n", PROFILE, None), (b"x,x\n", PROFILE, None),
    (b"x,y\n1\n", PROFILE, None), (b'x\n"broken\n', PROFILE, None), (b"x\n\xff\n", PROFILE, None),
    (b"x\n" + b"1\n" * 10_001, PROFILE, None), (b"x\n1\n", AGGREGATE, "y"), (b"x\nNaN\n", AGGREGATE, "x"),
    (b"x\n1e7\n", AGGREGATE, "x"), (b"x\n0.0000000000001\n", AGGREGATE, "x"),
])
def test_invalid_csv(data, operation, column):
    with pytest.raises(InvalidCSV):
        profile_csv(data, operation, column)


@pytest.mark.parametrize("raw,media,key,code", [
    (b"{}", "text/plain", "valid", 415), (b"{}", "application/json", "", 400),
    (b"{}", "application/json", "bad key", 400), (b"{\xff", "application/json", "valid", 400),
    (b"[]", "application/json", "valid", 400), (b'{ "csv": "x" }', "application/json", "valid", 400),
    (b'{"operation":"csv_profile_v1","csv":"a","csv":"b"}', "application/json", "valid", 400),
    (b" " * 524_289, "application/json", "valid", 413),
    (canonical({"operation": PROFILE, "csv": "x" * 65_537}), "application/json", "valid", 413),
    (canonical({"operation": PROFILE, "csv": "\ud800"}), "application/json", "valid", 400),
    (canonical({"operation": AGGREGATE, "column": " ", "csv": "x\n"}), "application/json", "valid", 400),
    (canonical({"operation": AGGREGATE, "column": "c" * 65_537, "csv": "x\n"}), "application/json", "valid", 413),
])
def test_invalid_submission(raw, media, key, code):
    with pytest.raises(ApiError) as error:
        parse_submission(raw, media, key)
    assert error.value.status == code


def test_request_hash_is_canonical_and_includes_operation_options():
    payload = {"operation": AGGREGATE, "column": "a", "csv": "a,b\n1,2\n"}
    one = parse_submission(canonical(payload), "application/json", "same")
    two = parse_submission(json.dumps(payload, indent=2).encode(), "application/json; charset=utf-8", "other")
    assert one == two
    assert parse_submission(canonical({**payload, "column": "b"}), "application/json", "same")[-1] != one[-1]


def test_artifact_requires_checksum_metadata_schema_and_canonical_bytes():
    job = {"jobId": str(uuid4()), "operation": PROFILE, "inputSha256": sha(b"a\n")}
    value = {"rowCount": 0, "columns": [{"name": "a", "nonEmptyCount": 0}]}
    data = canonical(value)
    assert validate_artifact(data, artifact_metadata(job, sha(data)), job) == (value, sha(data))
    with pytest.raises(InvalidArtifact, match="checksum"):
        validate_artifact(data, artifact_metadata(job, "wrong"), job)
    for invalid in (b"!", json.dumps(value, indent=2).encode(), canonical({**value, "rowCount": True})):
        with pytest.raises(InvalidArtifact):
            validate_artifact(invalid, artifact_metadata(job, sha(invalid)), job)
    assert not valid_result({**value, "columns": value["columns"] * 2}, PROFILE, None)
    assert not valid_result({**value, "bad": 2}, PROFILE, None)
    assert not valid_result({**value, "columns": [{"name": "a", "nonEmptyCount": 1}]}, PROFILE, None)
    assert not valid_result({"rowCount": 1}, AGGREGATE, "x")
    empty = profile_csv(b"x\n", AGGREGATE, "x")
    assert valid_result(empty, AGGREGATE, "x")
    assert not valid_result({**empty, "sum": "1"}, AGGREGATE, "x")
    assert not valid_result({**empty, "count": 1}, AGGREGATE, "x")


def test_sqs_envelope_and_endpoint_guard(monkeypatch):
    job_id = str(uuid4())
    assert message_job_id(envelope(job_id)) == job_id
    for body in ("{", "[]", '{"version":true,"jobId":"' + job_id + '"}', '{"version":1,"jobId":"no"}'):
        assert message_job_id(body) is None
    monkeypatch.delenv("NIMBUS_ENDPOINT", raising=False)
    with pytest.raises(ValueError, match="required"):
        Settings.from_env()
    with pytest.raises(ValueError, match="local Moto"):
        Settings("https://sqs.us-east-1.amazonaws.com:443")
