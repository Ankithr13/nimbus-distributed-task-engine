# Nimbus · Fault-Tolerant Distributed Task Processing Engine

Nimbus is a Python distributed job engine for asynchronous CSV processing. Clients submit work through an authenticated REST API, and independent workers process it from SQS. A DynamoDB transactional outbox protects accepted jobs during publish failures. Conditional leases and immutable S3 result keys protect the result when a delivery repeats or a worker crashes. The React dashboard shows job status, results, retries, and queue signals.

**Verified locally** · 10,000 exact results at 50 concurrent clients, 24.08 successful jobs/s, and 77 passing automated checks. AWS infrastructure is defined in Terraform with offline mocked verification. Cloud deployment and service verification remain pending approval. [Portfolio verification](docs/portfolio-review.md) · [Resume and interview notes](docs/resume-summary.md)

## Architecture

~~~mermaid
flowchart LR
    Client["React dashboard / API client"] --> Gateway["API Gateway · JWT"]
    Gateway --> API["API Lambda"]
    API --> DB["DynamoDB · jobs, idempotency, outbox"]
    API --> S3["S3 · immutable input and result keys"]
    Schedule["EventBridge Scheduler"] --> Dispatcher["Dispatcher / recovery Lambda"]
    Dispatcher <--> DB
    Dispatcher --> Queue["SQS Standard"]
    Queue --> Worker["Worker Lambda"]
    Queue --> DLQ["Dead-letter queue"]
    Worker <--> DB
    Worker <--> S3
    Dispatcher --> S3
    API --> Logs["CloudWatch"]
    Worker --> Logs
    Dispatcher --> Logs
~~~

The local stack runs the same API, dispatcher, and worker logic against Moto, with DynamoDB Local available for load tests. Each CSV is processed by one worker. Independent jobs scale through the queue. [REST contract and delivery guarantees](docs/architecture.md)

## Local quickstart

Use Python 3.12 and a running Docker daemon with Compose. Run these commands from the standalone Nimbus repository.

~~~sh
cd ~/Projects/nimbus
python3.12 -m venv .venv
.venv/bin/python -m pip install -c backend/requirements-local.txt -e './backend[test]'
export NIMBUS_LOCAL_TOKEN="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(24))')"
docker compose build moto
docker compose up -d --no-build --scale worker=2 --wait
.venv/bin/python backend/scripts/demo.py
docker compose logs --no-color dispatcher worker
~~~

The demo submits 12 unique jobs, polls status, and checks each returned result. Expect a numeric count of `2`, sum `"6.5"`, mean `"3.25"`, minimum `"2.5"`, and maximum `"4"`. Logs include the job ID and worker ID. Host ports default to API `8765` and Moto `5000`, both loopback-only. Set `NIMBUS_HTTP_PORT` or `NIMBUS_MOTO_PORT` before startup if a port is in use.

To inspect one job directly, submit it, poll the status URL until `SUCCEEDED`, then fetch its result. This command uses the default port unless overridden.

~~~sh
api="http://127.0.0.1:$(printenv NIMBUS_HTTP_PORT || printf 8765)"
job_id=$(
  curl -fsS "$api/v1/jobs" \
    -H "Authorization: Bearer $NIMBUS_LOCAL_TOKEN" \
    -H "Idempotency-Key: $(uuidgen)" \
    -H "Content-Type: application/json" \
    --data-binary '{"operation":"csv_aggregate_v1","column":"amount","csv":"amount\n2.5\n4\n"}' |
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["jobId"])'
)
for attempt in $(seq 1 30); do
  status=$(curl -fsS -H "Authorization: Bearer $NIMBUS_LOCAL_TOKEN" "$api/v1/jobs/$job_id")
  printf '%s\n' "$status"
  state=$(printf '%s\n' "$status" | .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["status"])')
  if [ "$state" = SUCCEEDED ]; then
    curl -fsS -H "Authorization: Bearer $NIMBUS_LOCAL_TOKEN" "$api/v1/jobs/$job_id/result"
    break
  fi
  [ "$state" = FAILED ] && break
  sleep 1
done
~~~

The first status read can show `ACCEPTED` or `RUNNING`. The loop waits for success before fetching the result. A repeated submission uses the same idempotency key and exact payload to retrieve the original job ID.

## Dashboard

Start the backend from the local quickstart above. With Node 24 LTS, run `(cd frontend && npm ci && npm run dev)`, open [the local dashboard](http://127.0.0.1:5173), and enter your local bearer token. The console supports submission, paginated history, result download, and measured queue monitoring.

![Nimbus Operations Console showing verified local job activity](docs/screenshots/overview.png)

[Submission screenshot](docs/screenshots/submission.png) · [Result screenshot](docs/screenshots/job-result.png) · [Queue monitoring screenshot](docs/screenshots/monitoring.png) · [Dashboard setup and test guide](docs/dashboard.md)

## How jobs recover

- On submission, DynamoDB records the job and a promise to publish it in one transaction. The dispatcher can pick up that promise after a process crashes. Repeated publication is safe.
- A worker gets a time-limited lease with a unique token. The token is checked when it records a retry or finishes the job. If the worker stops responding, a later delivery can take over when the lease expires.
- Workers save results at an immutable S3 key derived from the job ID. When a worker dies after writing a result, a later worker or the recovery sweep can verify and reuse it. A single job can still execute more than once.
- SQS uses its visibility timeout to pace delivery retries. Nimbus caps a job at five work claims. The final claim schedules recovery in the same DynamoDB update. When the lease expires, recovery can publish a verified result or record `RETRIES_EXHAUSTED`. SQS can move exhausted deliveries to a dead-letter queue where they remain available for diagnosis.
- Use `jobId` to follow a trace across API, dispatcher, and worker logs. Retry and completion logs include the attempt, failure code when applicable, and observed processing duration. The job record retains the last failure that its lease owner could record.

## Tests

Unit tests cover CSV calculations, request validation, and artifact checks. Integration tests use a local Moto HTTP server launched by Pytest and exercise real SDK calls. They cover duplicate and concurrent work, lost acknowledgements, worker and dispatcher crashes, partial batch isolation, final-claim recovery, and DLQ redrive.

~~~sh
(cd backend && ../.venv/bin/python -m pytest -q --cov --cov-report=term-missing --cov-fail-under=80)
~~~

For the fault-injection regression cases, run `(cd backend && ../.venv/bin/python -m pytest -q tests/integration/test_reliability.py)`. Recorded baseline, final coverage, and scenario evidence are in the [Phase 3 acceptance record](docs/acceptance-criteria.md#phase-3--fault-tolerance-and-distributed-reliability).

To test the same suite against the running Docker-hosted Moto server, set an explicit endpoint. The tests use isolated resource names and remove their fixtures afterward.

~~~sh
moto_port="$(printenv NIMBUS_MOTO_PORT || printf 5000)"
(cd backend && NIMBUS_TEST_ENDPOINT="http://127.0.0.1:$moto_port" \
  ../.venv/bin/python -m pytest -q --cov --cov-report=term-missing --cov-fail-under=80)
~~~

Stop the local stack with `docker compose down`. Moto keeps data in memory, so a full restart requires bootstrap and starts with empty resources. Each component is also independently runnable via `python -m nimbus.local {bootstrap,api,dispatcher,worker}` with an explicit `NIMBUS_ENDPOINT`. Start one dispatcher for the local demo and scale workers separately.

## Benchmark results

The local DynamoDB Local and Moto profile verified **10,000 distinct CSV jobs with 50 concurrent clients** in **415.28 seconds**. Four workers sustained **24.08 successful jobs/s** with **3.26 s p95 end-to-end latency**, **5.18 s p99**, and zero errors across **49,412 HTTP requests**. Each job produced the expected count, sum, mean, minimum, and maximum. The S3 audit found one result key per measured job.

Stock Moto reached its error gate at 1,000 jobs. The split emulator profile completed all five workload sizes. Matched 500-job worker trials averaged **16.61–17.01 completed jobs/s** across one to eight workers. Twelve fault trials verified crash recovery, stale-worker fencing, duplicate delivery, artifact reuse, and DLQ redrive. These results describe a local closed-loop workload on 32-row CSVs. [Benchmark report and charts](benchmarks/report.md) · [Reproduction commands](benchmarks/methodology.md) · [Raw evidence](benchmarks/evidence/)

![Local Nimbus throughput and latency by workload size](benchmarks/charts/load-progression-dynamodb-local.png)

The timed Moto fault trials recovered crashed workers in **4.12–4.15 s** under a four-second visibility timeout. Exhausted messages reached the DLQ in **20.06–20.13 s** after five work claims. [Fault recovery chart](benchmarks/charts/fault-recovery.png) · [Worker scaling chart](benchmarks/charts/worker-scaling.png) · [Engineering counts and test evidence](docs/portfolio-review.md)

## Repository layout

~~~text
AGENTS.md
README.md
docs/
  architecture.md
  roadmap.md
  acceptance-criteria.md
benchmarks/            # Locust workloads, fault trials, charts, and raw evidence
backend/
  pyproject.toml
  requirements-local.txt
  src/nimbus/           # CSV domain, HTTP and SQS adapters, persistence, and engine
  tests/unit/
  tests/integration/
  scripts/demo.py
Dockerfile
compose.yaml
frontend/              # React dashboard and browser integration tests
infra/                  # Terraform, operator scripts, and offline contract tests
.github/workflows/      # Credential-free local checks
~~~

See the [architecture and API contract](docs/architecture.md), [roadmap](docs/roadmap.md), and [acceptance criteria](docs/acceptance-criteria.md) for state transitions and test scenarios.

## AWS scope and cost

The local tests exercise emulator behavior. The intended future GitHub repository is `Ankithr13/nimbus-distributed-task-engine`. Real AWS IAM, API Gateway authorizer configuration, EventBridge scheduling, Lambda event source mappings, retention enforcement, and cloud quotas need AWS verification. The project targets under $5 of AWS spend and caps planned spend at $10. Deployment and creation of billable resources require explicit approval. See the [cost and teardown design](docs/architecture.md#security-observability-and-cost).

Use the [AWS deployment runbook](docs/aws-deployment.md) for packaging, credential-free Terraform checks, sign-in, plan approval, smoke tests, and cleanup. The [IAM guide](docs/aws-security.md) describes deployment permissions, and the [cost estimate](docs/aws-cost.md) sets the verification envelope. A separate benchmark approval procedure includes workload caps and a cloud cost forecast. [AWS benchmark procedure](benchmarks/aws-procedure.md)
