"""Run one repeatable, credential-free Nimbus benchmark on fresh loopback services."""
import argparse
import csv
import importlib.metadata
import json
import os
import platform
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import psutil
from botocore.exceptions import BotoCoreError, ClientError

from nimbus.domain import owner_hash, sha
from nimbus.emulator import Settings, bootstrap, clients
from nimbus.repository import Repository

from dataset import make_case
from measure import gate, read_csv, summarize, write_json

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PYTHON = sys.executable
DYNAMO_IMAGE = "amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86"


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def local_env(settings, token):
    return {**os.environ, "PYTHONUNBUFFERED": "1", "AWS_EC2_METADATA_DISABLED": "true",
            "NIMBUS_ENDPOINT": settings.endpoint, "NIMBUS_PREFIX": settings.prefix,
            "NIMBUS_LOCAL_DYNAMO_ENDPOINT": settings.dynamo_endpoint or "",
            "NIMBUS_INLINE_DISPATCH": "0", "NIMBUS_LOCAL_TOKEN": token, "NIMBUS_LOCAL_OBSERVER_TOKEN": "",
            "NIMBUS_VISIBILITY_SECONDS": str(settings.visibility),
            "NIMBUS_WORK_LEASE_SECONDS": str(settings.work_lease),
            "NIMBUS_DISPATCH_LEASE_SECONDS": str(settings.dispatch_lease),
            "NIMBUS_DEADLINE_SECONDS": str(settings.deadline)}


def wait_port(number, process):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Loopback process exited with {process.returncode} before port {number} opened.")
        try:
            with socket.create_connection(("127.0.0.1", number), timeout=.3):
                return
        except OSError:
            time.sleep(.1)
    raise RuntimeError(f"Timed out starting loopback port {number}.")


def wait_dynamo(settings, process):
    dynamo, _, _ = clients(settings)
    until = time.monotonic() + 25
    while time.monotonic() < until and process.poll() is None:
        try:
            dynamo.list_tables(Limit=1)
            return
        except (BotoCoreError, ClientError):
            time.sleep(.25)
    raise RuntimeError("DynamoDB Local did not accept a loopback SDK request. See dynamodb.log.")


@contextmanager
def stack(directory, workers, *, visibility=20, work_lease=15, dispatch_lease=8, deadline=3600,
          dynamodb_local=False):
    service_dir = directory / "service"
    service_dir.mkdir()
    moto_port, api_port = port(), port()
    while moto_port == api_port:
        api_port = port()
    dynamo_port = port()
    while dynamo_port in {moto_port, api_port}:
        dynamo_port = port()
    settings = Settings(f"http://127.0.0.1:{moto_port}", prefix=f"nimbus-bench-{uuid4().hex[:12]}",
                        visibility=visibility, work_lease=work_lease, dispatch_lease=dispatch_lease,
                        deadline=deadline, dynamo_endpoint=f"http://127.0.0.1:{dynamo_port}" if dynamodb_local else None)
    container = settings.prefix + "-dynamodb" if dynamodb_local else None
    token = secrets.token_urlsafe(24)
    environment = local_env(settings, token)
    processes = {}

    def start(role, *args, executable=None):
        command = [*executable, *args] if executable else [PYTHON, str(HERE / "component.py"), *args]
        with (service_dir / f"{role}.log").open("wb") as log:
            process = subprocess.Popen(command,
                cwd=ROOT, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        processes[role] = process
        return process

    try:
        wait_port(moto_port, start("moto", "moto", str(moto_port)))
        if container:
            dynamo = start("dynamodb", "run", "--pull", "never", "--rm", "--name", container,
                           "--memory", "1024m", "-e", "JAVA_TOOL_OPTIONS=-Xmx512m",
                           "-p", f"127.0.0.1:{dynamo_port}:8000", DYNAMO_IMAGE,
                           "-jar", "DynamoDBLocal.jar", "-inMemory", "-sharedDb", "-disableTelemetry",
                           executable=["docker"])
            wait_dynamo(settings, dynamo)
        bootstrap(settings)
        wait_port(api_port, start("api", "api", "--port", str(api_port)))
        if workers:
            start("dispatcher", "dispatcher")
            for index in range(1, workers + 1):
                start(f"worker-{index}", "worker")
        yield settings, f"http://127.0.0.1:{api_port}", token, processes
    finally:
        for process in reversed(list(processes.values())):
            if process.poll() is None:
                process.terminate()
        for process in reversed(list(processes.values())):
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if container:
            subprocess.run(["docker", "rm", "-f", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=False)


def hardware():
    model = platform.processor()
    if platform.system() == "Darwin":
        output = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True)
        if output.returncode == 0:
            model = output.stdout.strip()
    return {"os": platform.platform(), "cpu_model": model, "architecture": platform.machine(),
            "physical_cores": psutil.cpu_count(logical=False), "logical_cores": psutil.cpu_count(),
            "memory_bytes": psutil.virtual_memory().total}


def metadata(args):
    git = lambda *parts: subprocess.check_output(["git", *parts], cwd=ROOT, text=True).strip()
    return {
        "environment": ("local DynamoDB Local in Docker plus Moto SQS/S3 on the Nimbus and Locust host"
                        if getattr(args, "dynamodb_local", False)
                        else "local Moto HTTP on the same host as Nimbus and Locust"),
        "dynamodb_local_image": DYNAMO_IMAGE if getattr(args, "dynamodb_local", False) else None,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "commit": git("rev-parse", "HEAD"), "git_status": git("status", "--short"),
        "command": [sys.executable, *sys.argv], "hardware": hardware(),
        "software": {"python": platform.python_version(), **{name: importlib.metadata.version(name)
            for name in ("locust", "moto", "boto3", "botocore", "psutil", "gevent", "werkzeug")}},
        "workload": {name: value for name, value in vars(args).items() if name != "out"},
        "local_profile": {"visibility_s": 20, "worker_lease_s": 15, "dispatch_lease_s": 8,
                          "deadline_s": 3600, "dispatchers": 1, "dispatch_sleep_s": 1,
                          "worker_receive_batch": 1, "inline_dispatch": False},
    }


def collect(args, host, token, processes, container=None):
    command = [PYTHON, str(HERE / "load.py"), "--host", host, "--out", str(args.out)]
    for name in ("jobs", "users", "rows", "seed", "padding", "warmup", "poll", "timeout", "http_timeout", "job_timeout"):
        command.extend([f"--{name.replace('_', '-')}", str(getattr(args, name))])
    load = subprocess.Popen(command, cwd=ROOT, env={**os.environ, "NIMBUS_BENCH_TOKEN": token},
                            stdin=subprocess.DEVNULL)
    tracked = {name: psutil.Process(process.pid) for name, process in {**processes, "locust": load}.items()
               if name != "dynamodb"}
    docker_stats = None
    if container:
        with (args.out / "dynamodb-docker-stats.jsonl").open("wb") as log:
            docker_stats = subprocess.Popen(["docker", "stats", "--format", "{{json .}}", container],
                                            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.DEVNULL)
    for process in tracked.values():
        process.cpu_percent()
    psutil.cpu_percent()
    try:
        with (args.out / "resources.csv").open("w", newline="", encoding="utf-8") as stream:
            output = csv.writer(stream)
            output.writerow(("wall", "role", "cpu_percent", "rss_mib", "host_cpu_percent",
                             "host_memory_percent", "host_available_mib"))
            resource_stop = args.out / "resource-stop.json"
            consecutive = 0
            while load.poll() is None:
                time.sleep(2)
                host_cpu = psutil.cpu_percent()
                memory = psutil.virtual_memory()
                available = round(memory.available / 2**20, 3)
                moto_rss = 0
                for role, process in tracked.items():
                    try:
                        rss = round(process.memory_info().rss / 2**20, 3)
                        output.writerow((time.time(), role, process.cpu_percent(), rss,
                                         host_cpu, memory.percent, available))
                    except psutil.NoSuchProcess:
                        continue
                    if role == "moto":
                        moto_rss = rss
                stream.flush()
                pressured = moto_rss >= args.moto_rss_limit_mib or available <= args.min_available_mib
                consecutive = consecutive + 1 if pressured else 0
                if consecutive >= 2 and not resource_stop.exists():
                    observation = {"wall": time.time(), "moto_rss_mib": moto_rss, "host_available_mib": available,
                                   "moto_rss_limit_mib": args.moto_rss_limit_mib,
                                   "min_available_mib": args.min_available_mib}
                    write_json(resource_stop, observation)
                    print("Stopped new submissions after sustained resource pressure: " + json.dumps(observation),
                          flush=True)
                if any(process.poll() is not None for process in processes.values()):
                    dead = [role for role, process in processes.items() if process.poll() is not None]
                    write_json(args.out / "crashed-components.json", dead)
                    load.terminate()
                    break
    finally:
        if docker_stats is not None and docker_stats.poll() is None:
            docker_stats.terminate()
            docker_stats.wait(timeout=4)
        if load.poll() is None:
            load.terminate()
        try:
            load.wait(timeout=15)
        except subprocess.TimeoutExpired:
            load.kill()
            load.wait()
    return load.returncode


def audit(settings, directory):
    dynamo, s3, sqs = clients(settings)
    repo = Repository(dynamo, settings.table)
    owner = owner_hash(("nimbus-local", "developer"))
    results = {"result_ids": [], "unconfirmed": [], "queues": {}}
    try:
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=settings.bucket, Prefix="results/v1/"):
            results["result_ids"].extend(Path(item["Key"]).stem for item in page.get("Contents", []))
        for row in read_csv(directory / "jobs.csv"):
            if row["outcome"] == "acceptance_unconfirmed":
                record = repo.idempotency(owner, sha(row["logical_key"].encode("ascii")))
                if record:
                    results["unconfirmed"].append({"index": row["index"], "phase": row["phase"],
                                                   "job_id": record["jobId"]})
        for name in (settings.source, settings.dlq):
            url = sqs.get_queue_url(QueueName=name)["QueueUrl"]
            attributes = sqs.get_queue_attributes(QueueUrl=url,
                AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
            results["queues"]["work" if name == settings.source else "deadLetter"] = attributes
    except Exception as exc:
        results["error"] = type(exc).__name__
    write_json(directory / "artifact-audit.json", results)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--jobs", required=True, type=int)
    parser.add_argument("--users", required=True, type=int)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--dynamodb-local", action="store_true", help="Use official DynamoDB Local in Docker.")
    parser.add_argument("--rows", type=int, default=32)
    parser.add_argument("--seed", type=int, default=271828)
    parser.add_argument("--padding", type=int, default=0)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--poll", type=float, default=1)
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--http-timeout", type=float, default=8)
    parser.add_argument("--job-timeout", type=float, default=120)
    parser.add_argument("--moto-rss-limit-mib", type=int, default=3072)
    parser.add_argument("--min-available-mib", type=int, default=1536)
    args = parser.parse_args()
    if not (1 <= args.jobs <= 100_000 and 1 <= args.users <= min(args.jobs, 200)
            and 1 <= args.workers <= 32 and 1 <= args.rows <= 10_000 and 0 <= args.padding <= 64 * 1024
            and 0 <= args.warmup <= 500 and .1 <= args.poll <= args.job_timeout <= args.timeout
            and 0 < args.http_timeout <= args.job_timeout
            and args.moto_rss_limit_mib >= 256 and args.min_available_mib >= 256):
        parser.error("Invalid workload size, concurrency, polling interval or timeout.")
    # Bound worst-case record lengths, including signed values.
    if len("item,amount,notes\n") + args.rows * (18 + args.padding) > 64 * 1024:
        parser.error("Dataset size may exceed the 64 KiB limit. Reduce rows or padding.")
    make_case(0, args.rows, args.seed, args.padding)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    meta = metadata(args)
    write_json(args.out / "metadata.json", meta)
    with stack(args.out, args.workers, dynamodb_local=args.dynamodb_local) as (settings, host, token, processes):
        container = settings.prefix + "-dynamodb" if settings.dynamo_endpoint else None
        rc = collect(args, host, token, processes, container)
        artifacts = audit(settings, args.out)
    if not (args.out / "client.json").exists():
        print(f"Locust exited with {rc}. Partial raw output remains in {args.out}.", file=sys.stderr)
        return 1
    summary = summarize(args.out, meta, artifacts)
    summary["client_exit"] = rc
    summary["accepted_progression"] = rc == 0 and gate(summary)
    write_json(args.out / "summary.json", summary)
    print(json.dumps({key: summary[key] for key in (
        "configured_jobs", "attempted", "accepted_unique", "verified", "failed", "accepted_unfinished",
        "http_failed", "succeeded_jobs_per_second", "accepted_progression")}), flush=True)
    return int(not summary["accepted_progression"])


if __name__ == "__main__":
    raise SystemExit(main())
