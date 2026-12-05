import csv
import hashlib
import io
import json
import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from uuid import UUID

PROFILE = "csv_profile_v1"
AGGREGATE = "csv_aggregate_v1"
TERMINAL = {"SUCCEEDED", "FAILED"}
MAX_BODY = 512 * 1024
MAX_CSV = 64 * 1024
DAY = 86_400
MAX_ATTEMPTS = 5
MAX_ROWS = 10_000
MAX_COLUMNS = 64
KEY = re.compile(r"[A-Za-z0-9._-]{1,128}")
NUMBER = re.compile(r"[+-]?(?:[0-9]{1,18}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})")


class ApiError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message
        super().__init__(code)


class InvalidCSV(ValueError):
    pass


class InvalidArtifact(ValueError):
    pass


def invalid_request(message):
    return ApiError(400, "INVALID_REQUEST", message)


def too_large():
    return ApiError(413, "PAYLOAD_TOO_LARGE", "The submitted payload is too large.")


def unavailable():
    return ApiError(503, "SERVICE_UNAVAILABLE", "Please retry the request.")


def canonical(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def owner_hash(principal):
    return sha(canonical(list(principal)))


def stamp(epoch):
    return datetime.fromtimestamp(int(epoch), UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def valid_id(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value)
    ) and str(UUID(value)) == value


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Repeated JSON field.")
    return fields


def parse_submission(raw, content_type, key):
    if content_type.split(";", 1)[0].strip().lower() != "application/json":
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Use application/json.")
    if not key or not KEY.fullmatch(key):
        raise invalid_request("Provide a valid Idempotency-Key.")
    if len(raw) > MAX_BODY:
        raise too_large()
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (UnicodeError, ValueError, RecursionError):
        raise invalid_request("The request body must be valid UTF-8 JSON.") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("csv"), str) or not payload["csv"]:
        raise invalid_request("Provide nonempty CSV text.")
    operation = payload.get("operation")
    column = None
    if operation == PROFILE and payload.keys() == {"operation", "csv"}:
        pass
    elif operation == AGGREGATE and payload.keys() == {"operation", "csv", "column"}:
        column = payload["column"]
        if not isinstance(column, str) or not column.strip():
            raise invalid_request("Provide the numeric column name.")
    else:
        raise invalid_request("Provide a supported operation and its required fields.")
    try:
        data = payload["csv"].encode("utf-8")
        if column is not None:
            if len(column.encode("utf-8")) > MAX_CSV:
                raise too_large()
    except UnicodeError:
        raise invalid_request("CSV and column must be valid UTF-8.") from None
    if len(data) > MAX_CSV:
        raise too_large()
    digest = sha(canonical([operation, column, sha(data)]))
    return operation, column, data, digest


def profile_csv(data, operation, column):
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
        names = next(reader, [])
        if (not 0 < len(names) <= MAX_COLUMNS or len(set(names)) != len(names)
                or any(not name.strip() for name in names)):
            raise InvalidCSV("Invalid header.")
        aggregate = operation == AGGREGATE
        if aggregate and column not in names:
            raise InvalidCSV("Column does not exist.")
        index = names.index(column) if aggregate else None
        nonempty = [0] * len(names)
        low = high = None
        total = Decimal(0)
        count = rows = 0
        with localcontext() as ctx:
            ctx.prec = 40
            ctx.rounding = ROUND_HALF_EVEN
            for rows, row in enumerate(reader, 1):
                if rows > MAX_ROWS or len(row) != len(names):
                    raise InvalidCSV("Invalid record width or count.")
                if not aggregate:
                    for i, cell in enumerate(row):
                        nonempty[i] += bool(cell.strip())
                    continue
                value = row[index].strip()
                if not value:
                    continue
                if not NUMBER.fullmatch(value):
                    raise InvalidCSV("Numeric column contains an invalid value.")
                number = Decimal(value)
                low = number if low is None else min(low, number)
                high = number if high is None else max(high, number)
                total += number
                count += 1
            if aggregate:
                mean = (total / count).quantize(Decimal("0.000000000001")) if count else None
                return {"rowCount": rows, "column": column, "count": count, "sum": number_text(total),
                        "mean": number_text(mean), "minimum": number_text(low), "maximum": number_text(high)}
        return {"rowCount": rows, "columns": [
            {"name": name, "nonEmptyCount": count} for name, count in zip(names, nonempty, strict=True)
        ]}
    except (csv.Error, UnicodeError) as exc:
        raise InvalidCSV("Invalid CSV.") from exc


def number_text(value):
    if value is None:
        return None
    if not value:
        return "0"
    whole, dot, frac = format(value, "f").partition(".")
    frac = frac.rstrip("0")
    return f"{whole}{dot}{frac}" if frac else whole


def _count(value, upper):
    return type(value) is int and 0 <= value <= upper


def _decimal_text(value):
    return isinstance(value, str) and bool(re.fullmatch(r"-?(?:0|[1-9][0-9]{0,21})(?:\.[0-9]{0,11}[1-9])?", value)) and value != "-0"


def valid_result(result, operation, column):
    if not isinstance(result, dict) or not _count(result.get("rowCount"), MAX_ROWS):
        return False
    rows = result["rowCount"]
    if operation == PROFILE:
        columns = result.get("columns")
        if (result.keys() != {"rowCount", "columns"} or not isinstance(columns, list)
                or not 0 < len(columns) <= MAX_COLUMNS):
            return False
        names = set()
        for item in columns:
            if (not isinstance(item, dict) or item.keys() != {"name", "nonEmptyCount"}
                    or not isinstance(item["name"], str) or not item["name"].strip()
                    or item["name"] in names or not _count(item["nonEmptyCount"], rows)):
                return False
            names.add(item["name"])
        return True
    if (operation != AGGREGATE or result.keys() != {"rowCount", "column", "count", "sum", "mean", "minimum", "maximum"}
            or result["column"] != column or not _count(result["count"], rows) or not _decimal_text(result["sum"])):
        return False
    stats = [result[key] for key in ("mean", "minimum", "maximum")]
    if not result["count"]:
        return result["sum"] == "0" and all(value is None for value in stats)
    return all(_decimal_text(value) for value in stats)


def validate_artifact(data, metadata, job):
    digest = sha(data)
    if metadata != artifact_metadata(job, digest):
        raise InvalidArtifact("Artifact metadata or checksum mismatch.")
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise InvalidArtifact("Invalid artifact JSON.") from exc
    if not valid_result(result, job["operation"], job.get("column")) or canonical(result) != data:
        raise InvalidArtifact("Invalid artifact schema or encoding.")
    return result, digest


def artifact_metadata(job, digest):
    return {"jobid": job["jobId"], "operation": job["operation"],
            "inputsha256": job["inputSha256"], "resultsha256": digest}


def input_key(owner_hash, job_id):
    return f"inputs/v1/{owner_hash}/{job_id}.csv"


def result_key(job):
    return f"results/v1/{job['ownerHash']}/{job['jobId']}.json"
