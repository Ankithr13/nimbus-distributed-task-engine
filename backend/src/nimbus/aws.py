"""Lambda entry points. Clients use only the Lambda execution role's credentials."""

import logging
import os
import sys
from functools import lru_cache

import boto3
from botocore.config import Config

from .engine import LOG, Engine, emit
from .http_api import gateway_request, sqs_batch
from .queue import Queue, QueueMonitor
from .repository import SHARDS, Repository
from .storage import Storage

WORKER_START_MARGIN_MS = 20_000
MAINTENANCE_START_MARGIN_MS = 12_000


@lru_cache(maxsize=3)
def engine_for(role):
    session = boto3.session.Session(region_name=os.environ["AWS_REGION"])
    config = Config(connect_timeout=1, read_timeout=1.5, retries={"total_max_attempts": 1},
                    ignore_configured_endpoint_urls=True)
    repo = Repository(session.client("dynamodb", config=config), os.environ["NIMBUS_JOB_TABLE"])
    storage = Storage(session.client("s3", config=config), os.environ["NIMBUS_BUCKET"])
    queue = monitor = None
    if role == "dispatcher":
        queue = Queue(session.client("sqs", config=config), os.environ["NIMBUS_QUEUE_URL"])
    elif role == "api":
        monitor = QueueMonitor(session.client("sqs", config=config), os.environ["NIMBUS_QUEUE_URL"],
                               os.environ["NIMBUS_DLQ_URL"])

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    LOG.handlers = [handler]
    LOG.propagate = False

    return Engine(
        repo, storage, queue, inline_dispatch=False, queue_monitor=monitor,
        work_lease=int(os.environ["NIMBUS_WORK_LEASE_SECONDS"]),
        dispatch_lease=int(os.environ["NIMBUS_DISPATCH_LEASE_SECONDS"]),
        deadline=int(os.environ["NIMBUS_DEADLINE_SECONDS"]),
    )


def api_handler(event, context):
    return gateway_request(engine_for("api"), event)


def worker_handler(event, context):
    engine = engine_for("worker")
    return sqs_batch(engine, event, has_time=lambda: context.get_remaining_time_in_millis() > WORKER_START_MARGIN_MS)


def dispatcher_handler(event, context):
    engine = engine_for("dispatcher")
    shard = (engine.clock() // 60) % SHARDS
    counts = engine.tick(
        has_time=lambda: context.get_remaining_time_in_millis() > MAINTENANCE_START_MARGIN_MS,
        start_shard=shard,
    )
    emit("maintenance_tick", requestId=context.aws_request_id, startShard=shard, **counts)
    return counts
