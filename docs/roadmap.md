# Nimbus roadmap

The baseline plan totals **12.5 hours**, including the documentation phase. Reserve up to **1.5 hours** for an emulator blocker, a failed correctness check, or benchmark reruns. AWS deployment and live load testing require separate approval and have no dependency on the local deliverable.

| Phase | Budget | Work and rationale | Standalone exit check |
| --- | ---: | --- | --- |
| 0 · Foundation | 0.75 h | Inspect the workspace and tooling. Define the system contract, data model, failure semantics, test plan, and prerequisites. | Review the five Markdown files, verify links and examples, and record the foundation commit. |
| 1 · Local vertical slice | 2.5 h | Set up Python packaging, dependency pins, Docker Compose, Moto, and a local HTTP adapter. Implement CSV profiling, authenticated submit/read routes, DynamoDB acceptance transaction, outbox dispatch, and an SQS worker happy path. Establish a reproducible end-to-end path before adding crash scenarios. | With no AWS credentials, submit one CSV and retrieve its expected immutable result. Run unit tests, the emulator capability checks, and the HTTP integration smoke test. |
| 2 · Core processing engine and reliability | 3 h | Add fenced attempts, dispatch reconciliation, result repair, mixed-batch outcomes, backoff, deadlines, and DLQ behavior. Add fault injection, ownership and validation cases, and the coverage gate. | Run the local reliability matrix against clean fixtures. Show stale-token rejection, recovery from both persistence boundaries, bounded claims, and ≥80% core coverage. |
| 3 · Terraform, security, observability, and CI | 2.25 h | Package Lambda entry points and describe the disposable AWS environment in Terraform. Scope IAM and auth, configure concurrency, retention and alarms, document costs and teardown, and add GitHub Actions for local-equivalent checks. | Locally build Lambda artifacts and run Terraform formatting and validation. Verify resource intent and CI steps without AWS credentials. Record any checks that require an approved AWS account. |
| 4 · Dashboard | 1.25 h | Build a React/Vite form with file selection, status display, and result/error rendering. Use the existing API and local credentials. | Run the frontend build and verify submit, poll, result, and error flows against the local API. |
| 5 · Benchmark and evidence | 2.75 h | Run Locust against the local stack, preserve raw metrics, run duplicate and fault scenarios, and record configuration, limits, and reproducible commands. | Produce a measured report for the 10,000-job, 50-client target and reliability cases with failures and incomplete work accounted for. |

The requested Phase 2 delivery includes the Phase 1 vertical slice and Phase 2 reliability work. It adds a selectable numeric CSV column alongside the original profile operation. The phases retain separate acceptance checks.

## Phase boundaries

- Use one short-lived branch per phase. Commit at independent review points, for example the local submit/read contract and then the local worker path. Review each phase against the [acceptance criteria](acceptance-criteria.md) before starting its successor.
- Spend remaining time on retry correctness, coverage, and reproducible measurements. Keep dashboard scope to submit, poll, and show the result. Multi-region failover, arbitrary task execution, chunking within a CSV, and production identity-provider management are outside the baseline.
- Phase 1 begins with `python3.12`, the Docker daemon, a fresh virtual environment, and pinned dependencies. Phase 3 needs Terraform and Phase 4 needs supported Node LTS. Locust is installed into the project environment for Phase 5. The [README](../README.md#local-quickstart) records prerequisites and repeatable startup commands.
- AWS verification is an optional follow-up after local gates pass. It requires an approved account and region, a compatible JWT issuer, working AWS tooling, a reviewed estimate, and explicit approval for create or deploy actions. A cloud benchmark also requires explicit approval for the test window and workload. Keep Git publication separate from infrastructure authorization.
