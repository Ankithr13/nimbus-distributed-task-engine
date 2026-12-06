# Local benchmark methodology

The harness provisions fresh in-memory storage, queues, API, dispatcher, and separate worker processes for every trial. Locust and the service processes share one host and communicate through loopback HTTP. Each trial uses its own loopback endpoints and storage. The Nimbus Operations Console uses its separate local stack.

## Set up and reproduce

Use Python 3.12 and a virtual environment. Docker is required only for the split emulator profile. Run the load suites sequentially on an otherwise quiet host. Keep the host awake and preferably powered. On macOS, prefix a run with `caffeinate -i` to prevent idle sleep. All output directories must be new.

~~~sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -c backend/requirements-local.txt -e './backend[test]'
.venv/bin/python -m pip install -r benchmarks/requirements.txt

# Stock Moto profile. The runner stops after a failed stage.
.venv/bin/python benchmarks/suite.py progressive --out benchmarks/runs/moto-reproduction

# Split profile. Docker exposes only a loopback port. Telemetry is disabled.
docker pull amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86
.venv/bin/python benchmarks/suite.py progressive --dynamodb-local --out benchmarks/runs/dynamo-reproduction
.venv/bin/python benchmarks/suite.py scaling --dynamodb-local --out benchmarks/runs/scaling-reproduction

# Independent fault trials and harness checks.
.venv/bin/python benchmarks/faults.py --repeat 2 --out benchmarks/runs/faults-reproduction
.venv/bin/python -m unittest discover -s benchmarks -p 'test_*.py'

# Recreate the committed charts.
.venv/bin/python -m pip install -r benchmarks/requirements-charts.txt
.venv/bin/python benchmarks/chart.py --evidence benchmarks/evidence --out benchmarks/charts
~~~

For a one-off experiment, run `.venv/bin/python benchmarks/run.py --jobs 100 --users 5 --workers 4 --rows 64 --seed 271828 --padding 8 --out benchmarks/runs/custom`. Set `--dynamodb-local` for the alternate database. The supported core data set is up to 10,000 rows and 64 KiB of CSV bytes. Generate a stand-alone sample with `.venv/bin/python benchmarks/dataset.py /tmp/nimbus-bench.csv --index 0 --rows 32 --seed 271828`.

## Workload

- Each logical job processes its own deterministically generated `csv_aggregate_v1` input. The default CSV has 32 data rows and three columns, holds seeded signed two-decimal amounts, and uses seed 271828. The generator can increase row count or pad a separate text column. Every measured job records its exact file size.
- The clients run one logical job at a time. A user submits with a new idempotency key, polls status at a one-second interval, and checks the exact downloaded aggregate against an independent Decimal oracle. A lost submission response reuses the same key up to three attempts total. The Locust client has an eight-second request timeout, the harness has a 120-second per-job status observation budget and a 30-minute measured-stage budget, and dedicated warm-up records are excluded from load metrics.
- The progressive test uses four workers at 100/5, 500/10, 1,000/25, 5,000/50 and 10,000/50 jobs/clients. Two matched scaling repetitions each use 500 jobs, 25 clients, and 1, 2, 4 or 8 workers. The second repetition runs in reverse order to reduce ordering bias. The reported scaling efficiency is mean successful completions per second divided by the one-worker mean and by the number of workers.
- One local dispatcher ticks and then sleeps one second, with inline publish disabled. The normal load profile uses a 15-second worker lease, 20-second SQS visibility, and eight-second dispatch lease. A worker receives one message per local poll. The split profile changes only the DynamoDB endpoint and adds a disposable in-memory database container capped at 1 GiB with a 512 MiB JVM heap setting. It preserves the Nimbus transaction, claim and result guards and the Moto SQS/S3 paths.
- Progression requires every configured job to be attempted, accepted under a unique ID, and verified, no incomplete or duplicate commits, a passing artifact inventory, and under 1% failed HTTP requests. The guarded harness backs off from new submissions after two two-second samples with Moto RSS above 3,072 MiB or available host memory below 1,536 MiB. It allows up to twelve seconds for in-flight drainage before ending the run. A clock gap above three seconds between the calendar and active monotonic time invalidates capacity measurement. Record interrupted runs, preserve any verified results as correctness evidence, and repeat the workload to obtain comparable timing. Earlier runs identify the available guards by their recorded commit.

## Measurements and raw evidence

| Measure | Definition |
| --- | --- |
| HTTP acceptance | Unique job IDs seen in valid HTTP 202 responses. An ambiguous submission is tracked separately. The post-run idempotency audit reports durable IDs that the client could not confirm. |
| Acceptance and completion rates | The acceptance window runs from the first measured attempt to the last measured 202. The completion window runs from the first measured attempt to the last observed terminal status and includes the observation budget if work was unfinished. Success rate counts only `SUCCEEDED` jobs, and exact-result verification is reported separately. |
| HTTP traffic and percentiles | Request rate counts submit, status, and result attempts including retries over Locust's active monotonic duration. Per-route exact nearest-rank p50/p95/p99 use all recorded response/timeout durations. A separate successful call distribution is available. Locust's native percentile summaries use histogram buckets. |
| End-to-end latency | First submit attempt to client-observed terminal response for observed terminal jobs. It includes poll quantization and retry delay. The raw job rows record timestamps, attempt counts, outcomes and verification flags. |
| Pre-claim wait and worker time | Server-side structured event timestamps give acceptance to first claim when both events were logged. This includes dispatcher wait, publish and source delivery. Attempt execution uses instrumentation from receipt processing through conditional completion or an emitted retry, including persistence requests. Unlogged or interrupted attempts have no duration sample. API job timestamps have whole-second resolution; the server-log join uses finer wall timestamps. |
| Deliveries and artifacts | Observed physical deliveries are distinct message-ID and receive-count pairs from structured events. Redeliveries use receive counts above one. Duplicate-delivery dispositions, extra successful terminal commits, logical attempts, and S3 result keys are counted separately. A missing log can undercount a delivery. |
| Resources | Process CPU and RSS are sampled every two seconds during warm-up and load. 100% process CPU is one fully utilized logical core. The split emulator saves Docker's own CPU and memory stream for its database container. Host and Docker resource readings have different accounting boundaries. |
| Fault timings | Recovery uses parent-observed process exit or the marked failure attempt through a terminal status observed over HTTP. The duplicate scenario reports its entire three-delivery cycle. Exhaustion records both terminal failure and native DLQ arrival. Faults use a 3-second worker lease, 4-second queue visibility, 2-second dispatch lease, 90-second deadline, and 100-ms observation interval. |

Each stage includes `metadata.json`, `summary.json`, a paginated S3 audit, raw request/job and resource samples, Locust summaries, and component logs. The split profile also records raw Docker stats. Each fault repetition retains its scenario JSON and event logs, including the real process exit where applicable. Published CSV, JSONL, and log files are gzip-compressed. The Docker stats export strips terminal control sequences and preserves each JSON record. Use `gzip -dc <file>.gz` for inspection. The `benchmarks/runs/` directory is ignored; `benchmarks/publish.py` copies selected evidence into a separate directory and checks for credential-like strings before archiving.

The hardware, software versions, repository commit, working tree status, and invocation are recorded in each stage's metadata. Local emulator timing excludes AWS networking, API Gateway, Lambda scheduling and cold starts, SQS Standard service delivery behavior, and DynamoDB managed capacity. The downloadable database has different service features and throughput behavior. [DynamoDB Local usage notes](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.UsageNotes.html)
