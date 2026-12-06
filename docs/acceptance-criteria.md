# Nimbus acceptance criteria

Each phase closes with the commands run, their exit status, and the actual evidence or reason a check was unavailable. Estimates and thresholds are planning inputs. The [local quickstart](../README.md#local-quickstart) provides repeatable commands to verify the core engine.

## Phase 0 · Foundation

- The five requested Markdown files open with valid relative links and describe the local environment, repository layout, REST contract, DynamoDB key design, state guards, known failure windows, and phased verification.
- The foundation plan recorded a 12.5-hour baseline with up to 1.5 hours of contingency. Cloud authorization, cost targets, and local Git workflow are explicit.

## Phase 1 · Local vertical slice

- With emulator endpoints and dummy credentials, initialize a clean environment and run submit → poll → result against the local HTTP API. For the two-column sample, verify the returned row and column counts and the immutable result object's checksum.
- Assert response codes, error envelopes, timestamps, relative URLs, `Location`, and content bounds against the API contract. Assert absent credentials are denied and another owner sees `404` for the same job ID.
- Check emulator support for DynamoDB transaction conditions, S3 conditional create, SQS visibility, and redrive. Use isolated table, bucket, and queue names for integration runs. CI and local configuration reject missing emulator endpoints before constructing cloud clients.

## Phase 2 · Core processing engine and reliability

- Submit distinct aggregate jobs, verify the count, sum, mean, minimum, and maximum, and observe two independently running workers handling separate jobs over overlapping time windows.

| Scenario | Required evidence |
| --- | --- |
| Concurrent submission and client retry | Same owner/key/payload returns one `jobId` and leaves one job/outbox pair. Same owner/key with a different payload returns `409`. Different owners can use the same key independently. Simulate a lost response and test logical expiry before TTL deletes the old row. |
| Crash before queue send | Job/outbox commit succeeds and is observable. Restart or tick the dispatcher, then observe the job finish without client resubmission. |
| Send succeeds before outbox update fails | A later dispatch can enqueue another copy. Verify both deliveries refer to one job, with one immutable result and one terminal state. |
| Visibility timeout and worker loss | Interrupt a worker after its claim. Observe a later delivery reclaim the expired lease. Verify the old token cannot complete or fail the job. |
| Concurrent and post-terminal duplicate delivery | While a lease is active, a competing delivery cannot claim another attempt. After completion, replay leaves `attemptCount`, terminal timestamp, result checksum, and object unchanged. |
| Result put succeeds before completion fails | Simulate a lost S3 write response and a failed DynamoDB completion separately. A later claim or deadline recovery validates and reuses the stored artifact. Verify conditional writes reject overwrites and that invalid metadata, content or checksums cannot reach `SUCCEEDED`. |
| Retry limits, poison messages, and mixed batches | Prove no more than five logical claims per job. Force poison or crash deliveries through the configured redrive path and observe the DLQ. A partial batch failure reports only the failed message IDs. Quarantining one delivery does not terminalize another live attempt. |
| Deadline sweep | A job with expired dispatch intent receives `DISPATCH_TIMEOUT`. Expired running work with no artifact becomes `RETRIES_EXHAUSTED` or `JOB_DEADLINE_EXCEEDED` as appropriate. A valid artifact wins recovery success. A live lease, a transient S3 read failure, and stale GSI entries cannot cause a false terminal update. |
| Visibility and validation | `GET .../result` exposes only the successful owner's artifact. Verify state-dependent conflicts, absent and expired rows, oversized payloads, malformed CSV, and handling of quotes and embedded newlines. |

Use Pytest unit tests for parsing, validation, state guards, retry classification, and fault boundaries, with deterministic clocks and injected failures. Use Pytest integration tests for SDK persistence conditions, HTTP round trips, competing claims, and observable queue behavior across worker processes. For Lambda-specific behavior, exercise the event adapter with representative API Gateway and SQS event fixtures. Clearly label results by runner and emulator profile. Real AWS IAM, scheduler, event mapping, concurrency, and redrive behavior remain separately verifiable after authorization.

Run the unit and integration suites with branch measurement enabled and a fail-under threshold of 80, for example `pytest --cov=nimbus --cov-branch --cov-report=term-missing --cov-fail-under=80` from the backend environment. Count the domain, application services, and production API, worker, and maintenance adapters. Explicit omissions are limited to local launch and bootstrap glue and generated code. Retain the measured percentage and missing lines in CI output.

### Measured local verification

Completed on December 3, 2026 using Python 3.12.13 and Moto 5.2.6. Both runs used the documented branch-aware 80% threshold.

| Run | Measured result |
| --- | --- |
| Pytest against its own local Moto HTTP server | 37 passed in 18.08 seconds, with 94.88% core coverage |
| Pytest against the Compose-hosted Moto server | 37 passed in 18.78 seconds, with 94.88% core coverage |
| Compose API demo with two worker containers | 12 distinct jobs accepted and 12 exact aggregate results verified. The workers logged six completions each. A separate oversized POST returned HTTP 413. |

The integration suite confirmed overlapping claims in two worker processes, real emulator visibility timeout and redelivery after a worker process exited, stale-token rejection, and poison-message redrive. Fault-injection tests separately exercised ambiguous dispatch and result writes. These results are local emulator evidence. AWS IAM, event delivery, service quotas, and retention behavior remain to be verified in an approved environment.

## Phase 3 · Fault tolerance and distributed reliability

| Failure scenario | Acceptance check |
| --- | --- |
| Duplicate SQS delivery and competing claim | Hold one live attempt and deliver a distinct duplicate to a separate worker instance. Assert one owner, one immutable result, and unchanged result and status after replay. |
| Expired work and fencing | Abruptly exit a worker after its claim and observe SQS visibility and redelivery. Reject the old worker's success, failure, and retry diagnostic writes while a replacement lease is live. |
| Transient or unexpected processing failure | Return only the failed batch record. Complete its healthy neighbor, retain the failing attempt reason, and finish the failed record on later delivery. |
| Exhausted job and native redrive | Observe five work claims, terminal `RETRIES_EXHAUSTED` after lease expiry and before the original job deadline, and the corresponding source message in the DLQ. Redrive a later duplicate without another work attempt. Verify a DLQ copy cannot fail a live attempt. |
| Dispatcher exit before publish | Abruptly exit after taking the outbox lease. Recover the durable intent and finish the accepted job without resubmission. Keep the existing transaction replay and duplicate-publication checks. |
| S3 write succeeds but completion fails | Reuse the checksum-verified artifact on a later claim or after the final lease expires. Keep one result key and the original attempt count during post-exhaustion recovery. |
| Uncertain acknowledgement and integrity checks | Process a sibling even if a receipt cannot be deleted. On replay, preserve the committed result. Reject mutations to accepted input or parameters and exclude corrupt artifacts from successful results. |

### Phase 3 measured verification

Run on December 4, 2026 with Python 3.12.13 and Moto 5.2.6.

| Run | Result | Branch-aware core coverage |
| --- | --- | --- |
| Phase 2 baseline at `8588c6b`, Pytest-started Moto | 37 passed in 28.34 seconds | 94.88% |
| Phase 3 full suite, Pytest-started Moto | 49 passed in 43.79 seconds | 94.59% |
| Phase 3 full suite, Docker-hosted Moto | 49 passed in 42.74 seconds | 94.59% |
| Standalone unit tests | 27 passed in 0.78 seconds | — |
| New fault-injection cases, Pytest-started Moto | 12 passed in 9.00 seconds | — |
| Rebuilt Compose stack, two worker containers | 12 distinct jobs accepted and all 12 expected CSV results verified, with six completions per worker | — |

The full suite exercised 27 unit cases and 22 emulator integration cases. All eight Phase 3 scenario groups passed. The worker-crash regression waits for Moto's visibility timeout. Other cases advance the application clock or explicitly reset a test receipt's visibility to make crash windows reproducible. AWS Standard-queue behavior, Lambda poller scaling and throttling, GSI propagation, and service retention require AWS verification. See the [reproduction commands](../README.md#tests).

## Phase 4 · Terraform, security, observability, and CI

- A clean local checkout can reproduce Lambda artifacts and pass Terraform formatting and validation with pinned providers and a committed provider lock file. No apply runs in CI. A real cloud plan or smoke test is recorded separately when authorized.
- Verify every API route requires authenticated identity and route scope in AWS configuration. Cross-owner reads fail in the application tests. Review role actions and resource ARNs against architecture, including source queue polling, S3 prefix boundaries, and maintenance index reads.
- Document and check partial batch configuration, visibility and lease settings, redrive limits, S3 privacy and lifecycle, CloudWatch retention and alarms, and API and worker throttling. Sample structured test logs contain IDs, durations, and stable outcomes without credentials or CSV contents.
- GitHub Actions runs backend unit and integration checks, coverage, and Terraform validation without AWS credentials. Add a frontend build check in Phase 5. Preserve logged commands and results from the local equivalent while the repository remains unpublished.
- Document a region-specific usage-based estimate, projected spend cutoff, deployment approval gate, and teardown instructions with named resource checks. Any authorized AWS run records resources created and verifies cleanup at the end.

### Phase 4 measured verification

Run on December 4, 2026 with Python 3.12.13, Moto 5.2.6, Terraform 1.17.3, and AWS provider 6.75.0.

| Local check | Observed result |
| --- | --- |
| Phase 3 baseline at `011cabd` | 49 passed in 27.46 seconds at 94.59% branch-aware core coverage |
| Final backend suite | 56 passed in 25.75 seconds at 94.66% branch-aware core coverage |
| Lambda artifact | Two builds produced the same SHA-256, `f1c54667755e3c177ee66ff980b13a2cf08a5f37ff1e58e9a7b36e82c2be63f0`. Archive integrity and imports for all three handlers passed. ZIP size was 15,575,785 bytes. |
| Terraform | Recursive format check, read-only provider lock initialization, and validation passed. Two mocked plan tests passed. |
| Operator scripts | Six offline tests passed for saved-plan and artifact guards, pause scope, bucket cleanup, and smoke-result checks. |

The AWS CLI was absent from the local PATH. Real account access, the Terraform plan, deployment, AWS service verification, and actual AWS costs are pending. See the [deployment readiness checklist](aws-deployment.md#deployment-readiness-checklist).

## Phase 5 · Dashboard

- The Vite build passes. A user can select a supported CSV, submit it under a generated idempotency key, and retry the same submission after an ambiguous response using that key.
- The job view exposes the current lifecycle status, recorded attempts and retry diagnostics, and a downloadable summary or a stable failure code. Polling stops on terminal status or navigation away. Credentials stay in memory and out of URLs and browser persistence.
- History supports exact job ID lookup, status filtering, and owner-scoped, bounded pagination. The overview reports the sample size and time window. Monitoring uses actual queue attributes and represents missing observations separately from zero.

### Local verification · 2026-12-04

| Check | Observed result |
| --- | --- |
| Backend unit and Moto integration suite | 59 passed in 27.40 seconds, with 94.89% core coverage. |
| Frontend build and lint | Passed with Node 24.11.1. The build includes TypeScript checking. |
| Playwright with local Chrome and Moto | 4 passed. Covered authentication, CSV validation and submission, asynchronous polling, exact result download, retry and failure display, history filtering and pagination, queue observations, and a narrow viewport. |
| Docker Compose smoke test with two workers | 12 jobs accepted, 12 exact results verified, and all 12 shown in owner history. Unauthenticated history returned 401. The work queue and DLQ each reported zero visible messages at the final observation. |
| Terraform | Format and validation passed. All 3 mocked infrastructure tests passed. |

An overlapping run returned a transient 503 in one backend test and hit a Docker health check timeout. Each check passed when rerun independently. The AWS browser integration remains pending deployment approval and cloud verification.

## Phase 6 · Performance and recovery evidence

- Run a repeatable Locust baseline against a clean local environment using **50 concurrent simulated clients** and **10,000 distinct submissions**. Use a fixed data seed, report the CSV shape and bytes, and submit one logical job per client at a time. Reuse a key when retrying the same logical submission. Use a fixed documented polling interval, record request rate and test timeout, and capture the configured and observed concurrency. Separate warm-up from the measured run.
- Record accepted jobs/sec during the submission window and successful completions/sec from first measured submission through the last terminal observation or run timeout. Report p50, p95, and p99 for the submit API and for client-observed time from first submit attempt to terminal status. Record server-side queue delay from acceptance to first claim independently of polling. Identify the latency sample populations and account for timeouts, API errors, failed jobs, and incomplete work separately. Include status/result request counts and response times so polling and read load can be reproduced.
- Run separate duplicate and fault scenarios. Measure delivered copies, unique jobs/artifacts, logical attempts, and any repeated work. Inject failures after durable acceptance and before publish, after worker claim, and after the result write. Record recovery time from each marked failure to observed terminal status, along with DLQ outcomes and the relevant retry profile.
- Save raw Locust statistics plus job-level timestamps, counts, and the summary. Record commit, test date, exact command, workload seed and shape, software versions, host CPU/RAM, worker count, test duration, and emulator limits. State what was run locally or on AWS. If the target cannot be completed, report the observed job and concurrency counts with the stopping reason.

### Measured local verification · 2026-12-06

- The DynamoDB Local and Moto profile observed 50 concurrent clients, verified 10,000 exact results, and accounted for all 10,000 result objects. The run measured 24.08 successful jobs/s, 3.26 s p95 completion latency, and zero errors across 49,412 HTTP requests.
- Stock Moto stopped at 1,000 attempted jobs with 992 verified results and 230 failed HTTP calls. The split emulator profile completed the full progression. Its initial 5,000-job test encountered host sleep and was repeated for comparable performance timing. Both runs are retained.
- Two matched trials for each of one, two, four, and eight workers verified 4,000 results. All 12 timed fault trials met their expected outcomes. Final verification passed 59 backend tests at 94.89% branch-aware coverage, 5 benchmark-harness checks, 4 Playwright workflows, 6 operator-script checks, and 3 mocked Terraform tests.

[Full report, raw evidence, and charts](../benchmarks/report.md) · [AWS procedure and forecast](../benchmarks/aws-procedure.md)
