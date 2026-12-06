# Nimbus performance and reliability report

December 6, 2026 · Apple M3, eight cores, 16 GiB RAM, macOS 26.1. Python 3.12.13, Locust 2.46.6, Moto 5.2.6, and DynamoDB Local 3.3.2 for the split emulator profile. Each archived run includes its Git revision, invocation, environment, and dependency versions.

**10,000 distinct jobs and 50 concurrent clients**. The DynamoDB Local plus Moto profile accepted and verified every result in **415.28 seconds**, with **24.08 successful completions/s** and **3.26 s end-to-end p95**. All **49,412 HTTP requests** succeeded. Each 32-row synthetic CSV was 563–586 bytes. The independent oracle checked all five aggregates and row count.

[Reproduction and measurement definitions](methodology.md) · [Raw run directories](evidence/) · [AWS verification and forecast](aws-procedure.md)

## Load progression

Four local worker processes, one dispatcher, one logical job per Locust client, and one-second status polling. All workloads used the same synthetic input generator and seed 271828. Raw data retains warm-up; the tables cover measured jobs.

### Stock Moto

| Target jobs | Peak clients | Attempted | HTTP-confirmed | Exact results | HTTP errors / calls | Accepted/s | Succeeded/s | Completion p95 s |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 5 | 100 | 100 | 100 | 0 / 410 | 4.30 | 4.12 | 2.08 |
| 500 | 10 | 500 | 500 | 500 | 0 / 2,165 | 5.62 | 5.56 | 3.53 |
| 1,000 | 25 | 1,000 | 992 | 992 | 230 / 6,573 | 3.90 | 3.85 | 18.55 |

The 1,000-job stage exceeded the 1% HTTP-error gate with **230 of 6,573 calls failing**. All 992 jobs with a confirmed ID reached success and matched the exact result oracle. Eight submissions lacked a definitive response after retries. An idempotency and S3 audit found durable records and output objects for five of those eight. The remaining three stayed unconfirmed. The eight ambiguous submissions stay outside the verified total. The stock Moto progression stopped at this gate.

### DynamoDB Local plus Moto SQS and S3

| Target jobs | Peak clients | Attempted | HTTP-confirmed | Exact results | HTTP errors / calls | Accepted/s | Succeeded/s | Completion p95 s |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 5 | 100 | 100 | 100 | 0 / 405 | 4.69 | 4.47 | 1.09 |
| 500 | 10 | 500 | 500 | 500 | 0 / 2,051 | 8.60 | 8.45 | 2.06 |
| 1,000 | 25 | 1,000 | 1,000 | 1,000 | 0 / 4,353 | 17.82 | 17.26 | 2.09 |
| 5,000 | 50 | 5,000 | 5,000 | 5,000 | 0 / 23,811 | 27.28 | 26.98 | 2.20 |
| 10,000 | 50 | 10,000 | 10,000 | 10,000 | 0 / 49,412 | 24.21 | 24.08 | 3.26 |

The initial 5,000-job run verified all 5,000 results. The Mac slept twice, and the 510.50-second calendar completion window differed from 227.00 seconds on the active clock. Its raw data is preserved as correctness evidence. The displayed 5,000-job timing comes from the uninterrupted repeat. Completion-window and active-clock durations in the 10,000-job run were within 0.04 seconds.

[Stock Moto chart](charts/load-progression-moto.png) · [Split profile chart](charts/load-progression-dynamodb-local.png)

## 10,000-job metrics

HTTP throughput was **118.98 requests/s**. The final audit found **10,000 measured result keys**, zero duplicate successful terminal commits, and zero unfinished confirmed jobs. The worker logs recorded 10,000 deliveries, zero redeliveries, zero duplicate dispositions, and zero extra logical attempts during this nominal run.

| Signal | Samples | p50 / p95 / p99 | Unit |
| --- | ---: | ---: | --- |
| Submit | 10,000 | 24.7 / 120.8 / 288.5 | ms |
| Status | 29,412 | 6.8 / 56.9 / 206.6 | ms |
| Result | 10,000 | 16.7 / 87.3 / 191.4 | ms |
| Client-observed completion | 10,000 | 2.05 / 3.26 / 5.18 | s |
| Acceptance to first claim | 10,000 | 1.37 / 2.63 / 4.20 | s |
| Worker record execution | 10,000 | 33.0 / 93.0 / 187.0 | ms |

Moto peaked at 177.91 MiB RSS, and its CPU p95 was 63.30% of one core. Docker reported 295.1 MiB peak memory for DynamoDB Local. Median CPU per application worker was 8.4–8.5% of a core. The resource CSV and Docker stats stream preserve the samples.

## Worker scaling

Two trials per worker count with 500 jobs, 25 clients, and the split emulator profile. All 4,000 measured results verified with zero HTTP errors. Efficiency is the mean speedup divided by worker count.

| Workers | Succeeded/s, trial 1 / 2 | Mean jobs/s | Speedup | Efficiency | Completion p95 s, trial 1 / 2 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 17.05 / 16.98 | 17.01 | 1.00× | 100.0% | 2.08 / 2.10 |
| 2 | 16.37 / 16.98 | 16.68 | 0.98× | 49.0% | 2.11 / 2.09 |
| 4 | 16.50 / 17.30 | 16.90 | 0.99× | 24.8% | 2.13 / 2.08 |
| 8 | 16.43 / 16.80 | 16.61 | 0.98× | 12.2% | 2.17 / 2.15 |

Mean throughput stayed within **16.61–17.01 jobs/s** across one to eight workers. At 10,000 jobs, median acceptance to first claim was **1.37 s**, while median worker-record execution was **33 ms**. The median acceptance-to-dispatch-commit interval was **1.36 s**. These timings point to the one-second dispatcher cadence, sequential publication path, and client polling as larger effects than CSV processing. The dispatcher logs its sent marker after send and state update, and 673 jobs were claimed before that marker. Use the marker as a dispatch signal and use acceptance-to-first-claim for the full pre-claim wait.

[Worker-scaling chart](charts/worker-scaling.png)

## Stock emulator bottleneck and measured change

At 1,000 jobs, stock Moto reached **89.8% median CPU** relative to one core and **2,631 MiB peak RSS**. Its logs contained five transaction backup tracebacks with `dictionary changed size during iteration`. The Moto 5.2.6 transaction code deep-copies the table for each transaction operation, and its index query iterates through base items to find candidates. The profile therefore pays for emulator work that grows with stored records.

At the same job count, client count, input size, and worker count, moving DynamoDB to the official local runtime reduced HTTP failures from **230 to zero**, increased successful completions from **3.85 to 17.26/s**, and reduced completion p95 from **18.55 to 2.09 s**. Both profiles exercised the three conditional transaction puts, the worker claim, and the immutable result path. The measured improvement belongs to the emulator setup.

## Fault recovery

Two repetitions per scenario against isolated Moto. Visibility was four seconds, the worker lease three seconds, the dispatch lease two seconds, and the observation interval 100 ms. Recovery times end at HTTP terminal observation, with a separate full-cycle timing for duplicates and a separate DLQ observation.

| Scenario | Observed seconds, trial 1 / 2 | Verified outcome |
| --- | ---: | --- |
| Dispatcher exit before publish | 2.00 / 1.96 | Durable outbox republished after a second dispatch claim. Exact result on one work attempt. |
| Worker exit and stale-token writes | 4.12 / 4.15 | SQS redelivery recovered the exact result on attempt two. Three stale writes per trial were rejected while the replacement lease was active. |
| Duplicate delivery cycle | 3.97 / 3.87 | Two message IDs and three deliveries preserved one work claim, one immutable result, and zero duplicate successful commits per trial. |
| Transient dependency failure | 3.92 / 4.00 | Exact result on attempt two. Healthy siblings verified in 108.2 / 110.6 ms while the first job awaited redelivery. |
| Exit after S3 persistence | 4.02 / 3.99 | Original checksummed result reused on attempt two, with zero additional CSV computations. |
| Exhaustion to terminal failure | 18.34 / 18.68 | Five work claims, `RETRIES_EXHAUSTED`, and zero result objects on both trials. |
| Exhaustion to native DLQ | 20.06 / 20.13 | The original exhausted message arrived in the DLQ in both trials. |

[Fault-recovery chart](charts/fault-recovery.png) · [Raw outcomes](evidence/faults/results.json)

## Regression tests

| Check | Phase 5 baseline (`74bacc7`) | Phase 6 final |
| --- | --- | --- |
| Core Pytest suite | 59 passed in 29.16 s with 94.89% branch-aware coverage | 59 passed in 27.61 s with 94.89% branch-aware coverage |
| Benchmark harness unit checks | — | 5 passed |
| Operator scripts | 6 passed | 6 passed |
| Terraform | Formatting and validation passed, 3 mocked tests passed | Formatting and validation passed, 3 mocked tests passed |
| Lambda package | Archive generated, SHA-256 `7cd22a9bd1aeddf828a1015ffff6a570ec0c4807946af6ed8bf37142241c7424` | Archive generated with the same SHA-256 |
| Frontend | Lint and TypeScript/Vite build passed, 4 Playwright tests in 28.7 s | Lint and TypeScript/Vite build passed, 4 Playwright tests in 30.7 s |

The final regression initially caught a changed validation diagnostic for the primary local endpoint. The original diagnostic was restored and verification was repeated. Browser tests used dedicated ports alongside the running console.

## Limits and AWS approval

These same-host results describe a closed-loop workload with small CSVs and at most 50 in-flight logical jobs. The two scaling repetitions show variability for the chosen workload. Managed DynamoDB capacity, SQS delivery, Lambda event-source scaling and cold starts, API Gateway throttles, and the cloud dispatcher cadence need separate verification. The [AWS procedure](aws-procedure.md) retains the initial $4.94 approval envelope and estimates a $6.44 planning ceiling for a separately reviewed 10,000-job run.

## Resume bullets

- Benchmarked an asynchronous CSV engine with Locust, verifying 10,000 results with 50 concurrent clients at 24.08 completed jobs/s and 3.26 s p95 end-to-end latency in local emulation.
- Isolated a DynamoDB emulation bottleneck using request traces and process telemetry. The matched 1,000-job run increased from 3.85 to 17.26 successful jobs/s with DynamoDB Local on the same application transaction and worker paths.
- Verified dispatcher and worker crash recovery, stale-claim fencing, duplicate suppression, artifact reuse, and DLQ redrive in 12 timed fault trials, supported by 94.89% branch-aware core backend coverage.
