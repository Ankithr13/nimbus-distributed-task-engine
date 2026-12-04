import json
import os
import secrets
import time
from dataclasses import dataclass, field
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from moto.server import ThreadedMotoServer

from nimbus.domain import AGGREGATE, canonical
from nimbus.emulator import Settings, bootstrap, clients, make_engine
from nimbus.local import make_server

DATA = {"operation": AGGREGATE, "csv": "product,price\nwidget,2.5\ncable,4\nmissing, \n", "column": "price"}


class Clock:
    def __init__(self):
        self.now = int(time.time())

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@dataclass
class Pipeline:
    engine: object
    settings: Settings
    clock: Clock
    base: str
    token: str = field(repr=False)
    observer: str = field(repr=False)

    def request(self, method, path, *, data=None, raw=None, key=None, token=None, media="application/json"):
        headers = {}
        if token is not False:
            headers["Authorization"] = f"Bearer {token or self.token}"
        if key is not None:
            headers["Idempotency-Key"] = key
        if data is not None or raw is not None:
            headers["Content-Type"] = media
        raw = canonical(data) if data is not None else raw
        try:
            res = urlopen(Request(self.base + path, data=raw, headers=headers, method=method), timeout=10)
        except HTTPError as exc:
            res = exc
        with res:
            return res.status, res.headers, json.load(res)

    def submit(self, key="submission", data=DATA, **options):
        code, headers, job = self.request("POST", "/v1/jobs", data=data, key=key, **options)
        assert code == 202, job
        assert headers["Location"] == job["statusUrl"]
        assert headers["Cache-Control"] == "no-store"
        return job["jobId"]

    def state(self, job_id):
        code, _, state = self.request("GET", f"/v1/jobs/{job_id}")
        assert code == 200, state
        return state

    def result(self, job_id, code=200, **options):
        actual, _, result = self.request("GET", f"/v1/jobs/{job_id}/result", **options)
        assert actual == code, result
        return result

    def status(self, queue_url, msg, seconds):
        self.engine.queue.client.change_message_visibility(
            QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"], VisibilityTimeout=seconds,
        )


@pytest.fixture(scope="session")
def endpoint():
    external = os.getenv("NIMBUS_TEST_ENDPOINT")
    if external:
        Settings(external)
        yield external
        return
    emulator = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    emulator.start()
    try:
        host, port = emulator.get_host_and_port()
        yield f"http://{host}:{port}"
    finally:
        emulator.stop()


@pytest.fixture
def pipeline(endpoint):
    settings = Settings(endpoint, prefix=f"nimbus-test-{uuid4().hex[:12]}", visibility=4, work_lease=2,
                        dispatch_lease=2, deadline=20)
    clock = Clock()
    bootstrap(settings)
    engine = make_engine(settings, clock=clock)
    token, observer = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
    with make_server(engine, "127.0.0.1", 0, {token: "owner", observer: "observer"}) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield Pipeline(engine, settings, clock, f"http://127.0.0.1:{server.server_port}", token, observer)
        finally:
            server.shutdown()
            thread.join()
    dynamo, s3, sqs = clients(settings)
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.bucket):
        for obj in page.get("Contents", []):
            s3.delete_object(Bucket=settings.bucket, Key=obj["Key"])
    s3.delete_bucket(Bucket=settings.bucket)
    for name in (settings.source, settings.dlq):
        sqs.delete_queue(QueueUrl=sqs.get_queue_url(QueueName=name)["QueueUrl"])
    dynamo.delete_table(TableName=settings.table)
