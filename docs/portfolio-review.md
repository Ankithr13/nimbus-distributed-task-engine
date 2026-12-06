# Nimbus portfolio verification

The repository targets `Ankithr13/nimbus-distributed-task-engine`. This review ran from the standalone Nimbus checkout on December 6, 2026. Git history remains local. The AWS stack is defined in Terraform and verified with mocked plans. The application, fault runs, and load evidence are local emulator results.

## Verification

| Suite | Passed | Failed | Skipped |
| --- | ---: | ---: | ---: |
| Backend unit and emulator integration | 59 | 0 | 0 |
| Playwright browser workflows | 4 | 0 | 0 |
| Benchmark harness unit checks | 5 | 0 | 0 |
| AWS operator script checks | 6 | 0 | 0 |
| Mocked Terraform contract tests | 3 | 0 | 0 |
| **Total** | **77** | **0** | **0** |

The backend suite contained **34 unit cases and 25 integration cases**. Branch-aware core coverage was **94.89%** across 817 statements and 240 branches, using the repository's exclusions for the local launcher and emulator wiring. Backend tests completed in 69.71 s. Browser tests completed in 51.5 s. Frontend lint and TypeScript/Vite build, offline Terraform initialization and validation, and Lambda packaging passed. The packaged Lambda SHA-256 matched the Phase 6 artifact. The review found no critical application correctness issue in the verified paths.

| Verified property | Evidence |
| --- | --- |
| Transactional outbox, ambiguous write, dispatch retry | Concurrent intake and lost-commit-response recovery, failed publish, publish followed by a failed state update, and abrupt dispatcher exit before send. [Pipeline tests](../backend/tests/integration/test_pipeline.py) · [Reliability tests](../backend/tests/integration/test_reliability.py) |
| Idempotency, ownership, and concurrency | Same-key replay and conflicting request detection, cross-owner reads, competing claims, overlapping independent worker processes, and authenticated dashboard history. [Pipeline tests](../backend/tests/integration/test_pipeline.py) · [Dashboard API tests](../backend/tests/integration/test_dashboard.py) |
| Leases, retries, DLQ, and partial batch response | SQS redelivery after worker exit, stale completion and diagnostic writes fenced, retry cap, poison and exhausted delivery redrive, and a healthy sibling surviving a failed record. [Reliability tests](../backend/tests/integration/test_reliability.py) · [Lambda adapter tests](../backend/tests/unit/test_aws.py) |
| Result integrity and partial recovery | Conditional S3 writes, corrupted artifact and input handling, recovery after S3 persistence, and uncertain acknowledgement. [Pipeline tests](../backend/tests/integration/test_pipeline.py) · [Reliability tests](../backend/tests/integration/test_reliability.py) · [Timed fault outcomes](../benchmarks/evidence/faults/results.json) |

## Engineering inventory

| Metric | Count | Counting rule |
| --- | ---: | --- |
| Implemented REST endpoints | 5 | HTTP method and route pairs. Includes submit, history, status, result, and monitoring. |
| AWS service families in the Terraform integration | 9 | API Gateway, Lambda, SQS, DynamoDB, S3, EventBridge Scheduler, CloudWatch, IAM, and Budgets. The dead-letter queue is part of SQS. |
| Terraform-managed resource instances | 56 | Managed create actions in the enabled `deployment_contract` mocked plan with routes and budget enabled. The quiesced plan has 46. |
| Automated checks executed | 77 | The five suites in the verification table. Excludes lint, builds, and manual or timed workload trials. |
| Timed reliability scenarios | 6 | Dispatcher exit, worker exit with stale writes, duplicates, transient failures, persisted-result recovery, and retry exhaustion with DLQ redrive. Each was repeated twice for 12 verified trials. |
| Supported CSV operations | 2 | `csv_profile_v1` and `csv_aggregate_v1`. Aggregate statistics are part of one operation. |

The 56 managed instances include 9 API Gateway, 10 Lambda, 3 SQS, 1 DynamoDB, 6 S3, 2 Scheduler, 16 CloudWatch, 8 IAM, and 1 Budgets resources. [AWS configuration](../infra/) · [Mocked contract](../infra/tests/topology.tftest.hcl) · [CSV implementation](../backend/src/nimbus/domain.py)

## Performance evidence

The review reconciled **17 saved load summaries** with raw Locust job and request rows, checked result inventory IDs for uniqueness, and checked all 12 recorded fault outcomes. The original run verifier compared every successful result with the independent Decimal oracle. Saved job records retain the verification outcomes. That review preserves the original benchmark date, revision, and environment.

| Jobs | Clients | Exact results | Successful jobs/s | End-to-end p95 |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 5 | 100 | 4.47 | 1.09 s |
| 500 | 10 | 500 | 8.45 | 2.06 s |
| 1,000 | 25 | 1,000 | 17.26 | 2.09 s |
| 5,000 | 50 | 5,000 | 26.98 | 2.20 s |
| 10,000 | 50 | 10,000 | 24.08 | 3.26 s |

These are the preserved DynamoDB Local plus Moto runs with four workers. The 5,000-job row uses the uninterrupted repeat. The largest verified run had 49,412 successful HTTP requests, zero lost HTTP-confirmed jobs, zero observed duplicate successful commits, and 10,000 result keys. Submit p50/p95/p99 was 24.7/120.8/288.5 ms. End-to-end p50/p95/p99 was 2.05/3.26/5.18 s.

For the matched 1,000-job comparison, changing the database emulator raised throughput from 3.846 to 17.261 successful jobs/s, a **348.8% increase** based on the saved three-decimal rates. Completion p95 was **88.7% lower**. Stock Moto completed 992 HTTP-confirmed jobs and had 230 failed HTTP requests. The split emulator completed all 1,000 with zero failed HTTP requests. This comparison measures an emulator change on the same application path.

| Local workers | Mean successful jobs/s | Efficiency relative to one worker |
| ---: | ---: | ---: |
| 1 | 17.01 | 100.0% |
| 2 | 16.68 | 49.0% |
| 4 | 16.90 | 24.8% |
| 8 | 16.61 | 12.2% |

Two 500-job, 25-client trials per worker count produced 4,000 verified results. The 10,000-job run spent a median 1.37 s from acceptance to first claim and 33 ms in worker record execution. Moto reached 177.91 MiB peak RSS and 63.30% p95 CPU relative to one core. Docker measured 295.1 MiB peak memory for DynamoDB Local. Timed fault runs observed 4.12–4.15 s worker crash recovery and 20.06–20.13 s DLQ arrival after exhaustion under the short Moto profile. [Full benchmark report and charts](../benchmarks/report.md)

### Fresh replay

The review ran an additional 100-job stage using five concurrent clients, four workers, and a two-minute stage cap. All 100 results matched the oracle, with 100 result keys, zero unfinished jobs, zero duplicate logical result commits, and zero errors across 405 HTTP requests. Completion throughput was 4.466 jobs/s. Submit p50/p95/p99 was 26.7/37.2/42.0 ms, and end-to-end p50/p95/p99 was 1.052/1.068/2.047 s. The review used the preserved larger stages and scaling trials because the laptop was discharging at 3% battery. [Fresh replay raw summary](../benchmarks/evidence/portfolio-replay/verify-00100/summary.json)

## Publication checks

- Verified the working tree and reachable Git history against credential signatures, including decompressed benchmark logs and CSVs. The entropy scanner's 19 candidates were Git commit identifiers or an artifact checksum. No credential signatures were found in the history scan.
- Reviewed tracked artifacts and historical filenames for state, saved plans, dependencies, local environment files, and key material. The committed binaries are intentional charts, screenshots, and compressed evidence. Git ignores local build products and raw rerun directories.
- GitHub Actions includes backend coverage, browser integration, benchmark harness tests, and mocked Terraform. Workflow syntax and expected steps were checked locally. The first hosted Actions run requires publication.
- Cloud validation requires an approved account, a real Terraform plan, AWS JWT and service smoke tests, and separate load authorization. The intended GitHub repository still needs the owner's publication step. [Cloud verification and approval](aws-deployment.md) · [Cloud benchmark ceiling](../benchmarks/aws-procedure.md)

## Reproduction

From the repository root, use the [local quickstart](../README.md#local-quickstart) for Compose and the dashboard. The preserved benchmarks and optional fresh runs use the exact commands in the [benchmark methodology](../benchmarks/methodology.md#set-up-and-reproduce).

~~~sh
(cd backend && ../.venv/bin/python -m pytest -q -ra --cov --cov-report=term-missing --cov-fail-under=80)
.venv/bin/python -m unittest discover -s benchmarks -p 'test_*.py'
.venv/bin/python -m unittest discover -s infra/tests -p 'test_*.py'
.venv/bin/python infra/scripts/package.py
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false -input=false -lockfile=readonly
terraform -chdir=infra validate
terraform -chdir=infra test
(cd frontend && npm ci && npm run lint && npm run build && npx playwright install --only-shell chromium && npm test)
~~~

With the pinned DynamoDB Local image available, reproduce the review's timeboxed stage from the repository root.

~~~sh
.venv/bin/python benchmarks/run.py --dynamodb-local --jobs 100 --users 5 --workers 4 \
  --job-timeout 60 --timeout 120 --out benchmarks/runs/portfolio/replay-00100
~~~
