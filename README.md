# Nimbus

Nimbus accepts CSV jobs over a REST API, processes them asynchronously, and exposes job status and results. The local engine uses real Boto3 requests against Docker-hosted Moto for DynamoDB, SQS Standard and its dead-letter queue, and S3.

**Current phase** · The local core processing engine is implemented. Terraform, deployed AWS verification, frontend, GitHub Actions, and load benchmarks are later phases.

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

## Tests

Run unit and integration tests using a real local Moto HTTP server launched by Pytest. The suite checks persistence conditions, lost responses, worker crash recovery, DLQ redrive, and two worker processes overlapping on independent jobs.

~~~sh
(cd backend && ../.venv/bin/python -m pytest -q --cov --cov-report=term-missing --cov-fail-under=80)
~~~

To test the same suite against the running Docker-hosted Moto server, set an explicit endpoint. The tests use isolated resource names and remove their fixtures afterward.

~~~sh
moto_port="$(printenv NIMBUS_MOTO_PORT || printf 5000)"
(cd backend && NIMBUS_TEST_ENDPOINT="http://127.0.0.1:$moto_port" \
  ../.venv/bin/python -m pytest -q --cov --cov-report=term-missing --cov-fail-under=80)
~~~

Stop the local stack with `docker compose down`. Moto keeps data in memory, so a full restart requires bootstrap and starts with empty resources. Each component is also independently runnable via `python -m nimbus.local {bootstrap,api,dispatcher,worker}` with an explicit `NIMBUS_ENDPOINT`. Start one dispatcher for the local demo and scale workers separately.

## Repository layout

~~~text
AGENTS.md
README.md
docs/
  architecture.md
  roadmap.md
  acceptance-criteria.md
backend/
  pyproject.toml
  requirements-local.txt
  src/nimbus/           # CSV domain, HTTP and SQS adapters, persistence, and engine
  tests/unit/
  tests/integration/
  scripts/demo.py
Dockerfile
compose.yaml
~~~

See the [architecture and API contract](docs/architecture.md), [roadmap](docs/roadmap.md), and [acceptance criteria](docs/acceptance-criteria.md) for state transitions and test scenarios. The planned `infra/`, `frontend/`, `benchmarks/`, and `.github/workflows/` directories belong to later phases.

## AWS scope and cost

The local tests exercise emulator behavior. The intended future GitHub repository is `Ankithr13/nimbus-distributed-task-engine`. Real AWS IAM, API Gateway authorizer configuration, EventBridge scheduling, Lambda event source mappings, retention enforcement, and cloud quotas need AWS verification. The project targets under $5 of AWS spend and caps planned spend at $10. Deployment and creation of billable resources require explicit approval. See the [cost and teardown design](docs/architecture.md#security-observability-and-cost).

Later phases need Terraform for local infrastructure checks, a supported Node LTS release for Vite, and Locust for benchmarking. An authorized AWS run also needs an approved account and region, AWS tooling, and a compatible JWT issuer. [Node.js release schedule](https://nodejs.org/en/about/previous-releases) · [Vite prerequisites](https://vite.dev/guide/)
