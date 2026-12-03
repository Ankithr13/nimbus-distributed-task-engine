# Nimbus

Nimbus is a planned distributed task processing engine that accepts small CSV jobs over a REST API, processes them asynchronously, and exposes durable job state and results. The project focuses on failure recovery, observable behavior, and reproducible measurements across local development and an optional AWS environment.

**Current phase** · Foundation documentation. The runtime, infrastructure, dashboard, and CI are planned. No performance or coverage measurements have been run.

## Design overview

| Area | Planned implementation |
| --- | --- |
| Submission and reads | Python 3.12 Lambda behind API Gateway HTTP API with JWT authentication |
| Dispatch and recovery | DynamoDB transactional outbox with scheduled reconciliation via EventBridge |
| Background processing | SQS Standard, independently scaling worker Lambda, bounded attempts, and a dead-letter queue |
| Data | DynamoDB for state and idempotency, S3 for immutable input and result objects |
| Local and delivery | Docker Compose, Pytest, Locust, Terraform, CloudWatch, and GitHub Actions |
| Dashboard | React with Vite for CSV submission, status polling, and result viewing |

The API returns `202 Accepted` after it persists the input and durably records the job and its dispatch intent. Workers can receive the same job multiple times. Leases and conditional writes protect terminal state, and a conditional S3 write at a deterministic key protects the visible result.

## Planned repository layout

```text
AGENTS.md
README.md
docs/
  architecture.md
  roadmap.md
  acceptance-criteria.md
backend/
  pyproject.toml
  src/nimbus/           # Domain, application services, AWS adapters, and entry points
  tests/unit/
  tests/integration/
infra/                  # Terraform for one disposable AWS environment
frontend/               # React and Vite dashboard
benchmarks/             # Locust workloads and measured run artifacts
.github/workflows/      # Local-equivalent CI checks
compose.yaml            # Local service emulator, API, dispatcher, and workers
```

## Local prerequisites

| Check | Foundation inspection |
| --- | --- |
| Python | `python3.12` resolves to 3.12.13. Bare `python3` resolves to 3.13.2. Create a fresh Nimbus environment with `python3.12 -m venv .venv` in Phase 1. |
| Git | Git 2.50.1 inferred an author identity from the machine. Verify your preferred commit identity before publishing. The intended destination is `Ankithr13/nimbus-distributed-task-engine`. Open this Nimbus folder as the VS Code workspace when publishing. |
| Docker | Docker CLI 29.1.3, Compose 2.40.3, and Docker Desktop are installed on ARM64 macOS. The daemon socket was unavailable. Start Docker Desktop and check `docker info` before emulator-backed testing. |
| Python tooling | Pytest and Locust were absent from the checked Python 3.12 interpreter. Install project-pinned dependencies in the Nimbus environment as their phases begin. |
| Dashboard | Node 23.9.0 and npm 11.6.1 are installed. Node 23 is end-of-life. Use a supported LTS version compatible with the chosen Vite release before Phase 4. |
| Infrastructure | Terraform and the AWS CLI were absent from `PATH`. Terraform is needed for local infrastructure checks. The AWS CLI, approved account and region, compatible JWT issuer, and AWS credentials are relevant for authorized AWS verification. |

Runtime versions are documented by [Node.js](https://nodejs.org/en/about/previous-releases) and [Vite](https://vite.dev/guide/).

## Project documents

- [Architecture and API contract](docs/architecture.md)
- [Time-boxed implementation roadmap](docs/roadmap.md)
- [Verification and acceptance criteria](docs/acceptance-criteria.md)

## AWS cost and authorization

The project targets under $5 of AWS spend and caps **planned** spend at $10. Local work is the default. Deployment, cloud benchmarks, and creation of billable resources require explicit approval. The infrastructure phase will document a region-specific estimate, usage guardrails, and teardown verification before any apply. See the [architecture](docs/architecture.md#security-observability-and-cost).
