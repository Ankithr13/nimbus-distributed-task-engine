import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from .domain import DAY
from .engine import Engine
from .queue import Queue, QueueMonitor
from .repository import INDEX, OWNER_FIELDS, OWNER_INDEX, Repository
from .storage import Storage


@dataclass(frozen=True)
class Settings:
    endpoint: str
    prefix: str = "nimbus-local"
    visibility: int = 20
    work_lease: int = 15
    dispatch_lease: int = 8
    deadline: int = 3600
    inline_dispatch: bool = False
    dynamo_endpoint: str | None = None

    def __post_init__(self):
        loopback = {"localhost", "127.0.0.1", "::1"}
        endpoints = [(self.endpoint, loopback | {"moto"},
                      "NIMBUS_ENDPOINT must specify a local Moto HTTP endpoint.")]
        if self.dynamo_endpoint is not None:
            endpoints.append((self.dynamo_endpoint, loopback,
                              "NIMBUS_LOCAL_DYNAMO_ENDPOINT must specify a loopback HTTP endpoint."))
        for endpoint, hosts, error in endpoints:
            url = urlsplit(endpoint or "")
            if (url.scheme != "http" or url.hostname not in hosts
                    or not url.port or url.username or url.password or url.path not in {"", "/"}
                    or url.query or url.fragment):
                raise ValueError(error)
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,38}[a-z0-9]", self.prefix):
            raise ValueError("NIMBUS_PREFIX must be 3–40 lowercase letters, digits, or hyphens.")
        if not (0 < self.dispatch_lease <= self.visibility and 0 < self.work_lease < self.visibility <= 43_200
                and self.deadline > self.work_lease):
            raise ValueError("Set positive lease times below visibility, and a deadline above the work lease.")

    @classmethod
    def from_env(cls):
        if not os.getenv("NIMBUS_ENDPOINT"):
            raise ValueError("NIMBUS_ENDPOINT is required in local mode.")
        return cls(
            endpoint=os.environ["NIMBUS_ENDPOINT"],
            prefix=os.getenv("NIMBUS_PREFIX", "nimbus-local"),
            visibility=int(os.getenv("NIMBUS_VISIBILITY_SECONDS", "20")),
            work_lease=int(os.getenv("NIMBUS_WORK_LEASE_SECONDS", "15")),
            dispatch_lease=int(os.getenv("NIMBUS_DISPATCH_LEASE_SECONDS", "8")),
            deadline=int(os.getenv("NIMBUS_DEADLINE_SECONDS", "3600")),
            inline_dispatch=os.getenv("NIMBUS_INLINE_DISPATCH") == "1",
            dynamo_endpoint=os.getenv("NIMBUS_LOCAL_DYNAMO_ENDPOINT") or None,
        )

    @property
    def table(self):
        return f"{self.prefix}-jobs"

    @property
    def bucket(self):
        return f"{self.prefix}-artifacts"

    @property
    def source(self):
        return f"{self.prefix}-work"

    @property
    def dlq(self):
        return f"{self.prefix}-dead"


def clients(settings):
    session = boto3.session.Session(aws_access_key_id="local", aws_secret_access_key="local", region_name="us-east-1")
    cfg = Config(connect_timeout=1, read_timeout=5, retries={"total_max_attempts": 1},
                 proxies={}, s3={"addressing_style": "path"})
    endpoints = {"dynamodb": settings.dynamo_endpoint or settings.endpoint,
                 "s3": settings.endpoint, "sqs": settings.endpoint}
    return tuple(session.client(name, endpoint_url=url, config=cfg) for name, url in endpoints.items())


def bootstrap(settings):
    dynamo, s3, sqs = clients(settings)
    try:
        dynamo.describe_table(TableName=settings.table)
    except dynamo.exceptions.ResourceNotFoundException:
        dynamo.create_table(
            TableName=settings.table, BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": name, "AttributeType": kind} for name, kind in
                                  (("PK", "S"), ("SK", "S"), ("duePk", "S"), ("dueSk", "S"),
                                   ("ownerHash", "S"), ("createdAt", "N"))],
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            GlobalSecondaryIndexes=[
                {"IndexName": INDEX, "Projection": {"ProjectionType": "KEYS_ONLY"},
                 "KeySchema": [{"AttributeName": "duePk", "KeyType": "HASH"},
                               {"AttributeName": "dueSk", "KeyType": "RANGE"}]},
                {"IndexName": OWNER_INDEX, "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": list(OWNER_FIELDS)},
                 "KeySchema": [{"AttributeName": "ownerHash", "KeyType": "HASH"},
                               {"AttributeName": "createdAt", "KeyType": "RANGE"}]},
            ],
        )
    ttl = dynamo.describe_time_to_live(TableName=settings.table)["TimeToLiveDescription"]["TimeToLiveStatus"]
    if ttl == "DISABLED":
        dynamo.update_time_to_live(TableName=settings.table,
                                   TimeToLiveSpecification={"Enabled": True, "AttributeName": "expiresAt"})
    try:
        s3.head_bucket(Bucket=settings.bucket)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        s3.create_bucket(Bucket=settings.bucket)
    s3.put_public_access_block(Bucket=settings.bucket, PublicAccessBlockConfiguration={
        "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True,
    })
    s3.put_bucket_lifecycle_configuration(Bucket=settings.bucket, LifecycleConfiguration={"Rules": [
        {"ID": "expire-artifacts", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": 8}},
    ]})
    dlq = sqs.create_queue(QueueName=settings.dlq, Attributes={"MessageRetentionPeriod": str(4 * DAY)})["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sqs.create_queue(QueueName=settings.source, Attributes={
        "MessageRetentionPeriod": str(DAY), "VisibilityTimeout": str(settings.visibility),
        "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn, "maxReceiveCount": 5}),
    })


def make_engine(settings, **options):
    dynamo, s3, sqs = clients(settings)
    source = sqs.get_queue_url(QueueName=settings.source)["QueueUrl"]
    dead_letter = sqs.get_queue_url(QueueName=settings.dlq)["QueueUrl"]
    return Engine(
        Repository(dynamo, settings.table),
        Storage(s3, settings.bucket),
        Queue(sqs, source),
        queue_monitor=QueueMonitor(sqs, source, dead_letter),
        work_lease=settings.work_lease,
        dispatch_lease=settings.dispatch_lease,
        deadline=settings.deadline,
        inline_dispatch=settings.inline_dispatch,
        **options,
    )
