from botocore.exceptions import BotoCoreError, ClientError

from .domain import MAX_BODY, MAX_CSV, InvalidArtifact, artifact_metadata, canonical, result_key, sha, valid_result, validate_artifact

INFRA_ERRORS = (BotoCoreError, ClientError)


class StorageUnavailable(Exception):
    pass


class InvalidInputArtifact(InvalidArtifact):
    pass


class Storage:
    def __init__(self, client, bucket):
        self.client = client
        self.bucket = bucket

    def _read(self, key, bound):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"NoSuchKey", "NotFound", "404"}:
                return None
            raise
        body = response["Body"]
        try:
            data = body.read(bound + 1)
            if len(data) > bound:
                raise InvalidArtifact("Object exceeded its limit.")
            return data, response.get("Metadata", {})
        finally:
            body.close()

    def _put_once(self, key, data, content_type, metadata, read_existing):
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type,
                                   Metadata=metadata, IfNoneMatch="*")
        except INFRA_ERRORS as exc:
            if isinstance(exc, ClientError) and exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 409:
                raise
            existing = read_existing()
            if existing is None:
                raise
            return existing
        return None

    def put_input(self, key, data):
        hash_value = sha(data)
        existing = self._put_once(key, data, "text/csv; charset=utf-8", {"sha256": hash_value},
                                  lambda: self._read(key, MAX_CSV))
        if existing is not None and (existing[0] != data or existing[1].get("sha256") != hash_value):
            raise InvalidArtifact("Input differs from submitted data.")

    def read_input(self, job):
        try:
            item = self._read(job["inputKey"], MAX_CSV)
        except InvalidArtifact as exc:
            raise InvalidInputArtifact("Input exceeded its limit.") from exc
        if item is None:
            raise StorageUnavailable("Input unavailable.")
        data, metadata = item
        if sha(data) != job["inputSha256"] or metadata.get("sha256") != job["inputSha256"]:
            raise InvalidInputArtifact("Input checksum mismatch.")
        return data

    def read_result(self, job):
        item = self._read(result_key(job), MAX_BODY)
        return validate_artifact(*item, job) if item is not None else None

    def put_result(self, job, result):
        if not valid_result(result, job["operation"], job.get("column")):
            raise InvalidArtifact("Computed result did not match the artifact schema.")
        data = canonical(result)
        key, digest = result_key(job), sha(data)
        existing = self._put_once(key, data, "application/json", artifact_metadata(job, digest),
                                  lambda: self.read_result(job))
        if existing is not None:
            _, digest = existing
        return key, digest
