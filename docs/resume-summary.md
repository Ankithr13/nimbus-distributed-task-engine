# Nimbus · Fault-Tolerant Distributed Task Processing Engine

**Verified technology stack.** Python 3.12, Boto3, REST, DynamoDB, SQS Standard and dead-letter queues, S3, API Gateway, Lambda, EventBridge Scheduler, IAM, CloudWatch, AWS Budgets, Terraform, Docker Compose, Moto, DynamoDB Local, React, TypeScript, Vite, Pytest, Playwright, Locust, and GitHub Actions. API Gateway, Lambda, Scheduler, IAM, CloudWatch, and Budgets are represented by Terraform and offline checks. Local load evidence uses DynamoDB Local and Moto, and timed reliability trials use Moto.

## General SDE bullets

- Built a Python distributed task engine with five authenticated REST endpoints, asynchronous CSV processing, and a React dashboard for job submission, queue monitoring, and result retrieval.
- Load-tested 10,000 CSV jobs with 50 concurrent Locust clients, verifying every result at 24.08 completed jobs/s and 3.26 s p95 completion latency in local AWS emulation.
- Tested crash recovery and data integrity across 59 backend cases at 94.89% branch-aware coverage, including ambiguous writes, concurrent submissions, and stale-worker rejection.

## AWS and cloud engineering bullets

- Defined a Terraform stack with 56 managed resource instances across nine AWS service families in a mocked plan, spanning JWT-authenticated API Gateway, Lambda, SQS/DLQ, DynamoDB, S3, Scheduler, IAM, CloudWatch, and Budgets.
- Configured five scoped HTTP routes, least-privilege runtime roles, create-only S3 writes, and Lambda SQS partial batch failure reporting with bounded retries and dead-letter redrive.
- Configured GitHub Actions checks for Python, React, and Terraform, with 77 checks passed in the local review across backend, browser, tooling, and mocked deployment contracts.

## Backend and distributed systems bullets

- Implemented an at-least-once SQS processing pipeline with a DynamoDB transactional outbox, conditional worker leases, and immutable S3 results, validated across six local fault scenarios.
- Recovered crashed workers in 4.12–4.15 s in two Moto trials with four-second visibility, rejecting stale completion, failure, and retry writes after reassignment.
- Diagnosed DynamoDB emulator contention and increased successful throughput from 3.85 to 17.26 jobs/s in a matched 1,000-job local workload by switching the database emulator while retaining the application transaction and worker paths.

## Numerical claim sources

| Claim | What was measured or counted | Evidence |
| --- | --- | --- |
| Five authenticated REST endpoints | Submit, history, status, results, and queue monitoring. API Gateway route configuration and the local handler expose the same application routes. | [REST contract](architecture.md#rest-api), [route definitions](../infra/api.tf), [mocked route test](../infra/tests/topology.tftest.hcl) |
| 10,000 jobs, 50 concurrent clients, 24.08 completed jobs/s, 3.26 s end-to-end p95 | Four-worker Locust run. Every accepted ID had an oracle-verified aggregate and one measured result key. Completion p95 was 3,255.642 ms before rounding. | [Raw 10,000-job summary](../benchmarks/evidence/dynamo-progressive/progress-10000/summary.json), [methodology](../benchmarks/methodology.md) |
| 59 backend cases and 94.89% coverage | 34 unit and 25 emulator integration cases, with branch-aware coverage of core application code. | [Portfolio verification](portfolio-review.md#verification) |
| 56 Terraform-managed instances across nine AWS service families | Expanded managed create actions in the enabled mocked plan. Includes route, policy, log, and alarm resources. | [Resource inventory](portfolio-review.md#engineering-inventory), [mocked plan configuration](../infra/tests/topology.tftest.hcl) |
| 77 checks passed | Sum of 59 backend, five benchmark harness, six operator, four browser, and three mocked Terraform test cases. | [Local suites](portfolio-review.md#verification) |
| Six fault scenarios | Dispatcher crash, worker crash with fencing, duplicate delivery, transient failure, exit after result persistence, and retry exhaustion with native DLQ redrive. | [Fault verification](../benchmarks/report.md#fault-recovery), [raw outcomes](../benchmarks/evidence/faults/results.json) |
| 4.12–4.15 s recovery, two trials, four-second visibility | Abrupt worker exit through HTTP observation of completion. Trials recorded 4,116.658 and 4,148.441 ms. | [Fault metadata](../benchmarks/evidence/faults/metadata.json), [raw outcomes](../benchmarks/evidence/faults/results.json) |
| 3.85 to 17.26 jobs/s at 1,000 offered jobs | Matched 25-client, four-worker workload. Stock Moto verified 992 HTTP-confirmed jobs after hitting its error gate. DynamoDB Local plus Moto verified all 1,000. | [Stock Moto summary](../benchmarks/evidence/progressive/progress-01000/summary.json), [split emulator summary](../benchmarks/evidence/dynamo-progressive/progress-01000/summary.json) |
| Python 3.12 | Runtime, package constraint, and coverage run interpreter. | [Package configuration](../backend/pyproject.toml), [benchmark environment](../benchmarks/evidence/dynamo-progressive/progress-10000/metadata.json) |

## Interview explanation

A client submits a CSV and gets a job ID once the input and durable dispatch intent are recorded. A dispatcher publishes the job ID to SQS. A worker acquires a lease using a conditional DynamoDB update, checks input integrity, and writes the result at a key derived from the job ID. A conditional terminal update makes the result visible. A duplicate or stale worker loses the state transition. A worker that takes over after a crash can verify and reuse a result already written to S3.

| Design decision | Tradeoff |
| --- | --- |
| DynamoDB transaction for job, idempotency record, and outbox | Durable acceptance and replay safety add writes and require an asynchronous dispatcher. A send followed by a failed outbox update can publish another queue message. |
| Conditional leases with unique tokens | A later worker can reclaim expired work, and stale workers are fenced at commit. Attempts may overlap across expiry, so external effects need their own idempotency guards. |
| Deterministic, create-only S3 result | A later attempt can validate and reuse persisted output. Object storage and DynamoDB remain separate failure domains, so reconciliation handles the write-before-completion window. |
| SQS Standard, bounded retries, and DLQ | At-least-once delivery improves recovery options. Backoff and queue visibility add recovery delay, and retry exhaustion needs explicit terminal reconciliation. |
| Bounded history index and polling dashboard | Predictable reads and a simple monitor trade off immediate visibility. Job detail uses the authoritative row, and the overview reports a bounded sample. |
| Separate local and cloud verification | Local fault timing and load tests are reproducible at low cost. API Gateway throttles, Lambda scaling, cloud IAM, cold starts, and production traffic need an approved cloud test. |
