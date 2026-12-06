# Nimbus architecture

## Scope and system boundaries

`csv_profile_v1` produces a compact profile of a CSV. `csv_aggregate_v1` computes a count, sum, mean, minimum, and maximum for a selected numeric column. One job processes one CSV on one worker. Parallelism comes from independent jobs, which keeps the workload small enough to focus on delivery, persistence, recovery, and measurement.

| Component | Responsibility |
| --- | --- |
| React/Vite dashboard | Select a CSV, submit it, poll status, and show the JSON result or a stable failure code. |
| API Gateway HTTP API and API Lambda | Authenticate requests, enforce ownership, validate the HTTP contract, and submit jobs or serve state and results. |
| DynamoDB | Store jobs, request idempotency, and durable dispatch intent. The base table is authoritative. |
| EventBridge schedule and maintenance Lambda | Reconcile due dispatch records and jobs whose work budget or deadline has expired. The AWS deployment delegates all publication to the scheduled dispatcher. |
| SQS Standard and DLQ | Buffer unordered, at-least-once delivery, retry unacknowledged messages, and quarantine messages that reach the receive limit. |
| Worker Lambda | Claim work, run the CSV operation, and conditionally publish a durable result. Its SQS concurrency is independent of API concurrency. |
| S3 | Store private, immutable input and result objects at application-derived keys. |
| CloudWatch | Capture structured events, service metrics, and alarms for recovery and cost-sensitive operation. |

Docker Compose runs a Moto server and separate local API, dispatcher, and worker processes. The local dispatcher ticks once per second. Compose uses that dispatcher for all publishing by default. An optional inline attempt is available with `NIMBUS_INLINE_DISPATCH=1` when running the local API separately. Local adapters use the same application services and Boto3 persistence adapters. Worker pollers use SQS receive/delete calls and honor per-message outcomes. The local profile requires explicit emulator endpoints, dummy credentials, and loopback host ports. An emulator smoke test must cover the required transactions, conditional S3 writes, visibility, and redrive. Any emulator gaps remain identified in the evidence for each scenario. [Moto server mode](https://docs.getmoto.org/en/latest/docs/server_mode.html)

The standalone benchmark harness supports a second loopback profile with DynamoDB Local, Moto SQS/S3, and the same Nimbus adapters. Each run provisions fresh resources. The profile and data paths are recorded with the measurements. [Benchmark methodology](../benchmarks/methodology.md)

## REST API

All routes require `Authorization: Bearer <token>`. In AWS, API Gateway validates issuer and audience and enforces `jobs:write` for submission, `jobs:read` for owner job reads, and `jobs:monitor` for stack-wide queue monitoring. The API derives ownership from the validated `(iss, sub)` pair. Local mode maps explicitly configured test tokens to test identities. JWT authorizer failures use API Gateway's response format. Application errors use the envelope below. [API Gateway JWT authorizers](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-jwt-authorizer.html)

| Method and path | Input | Success and conflict behavior |
| --- | --- | --- |
| `POST /v1/jobs` | `Content-Type: application/json`, required `Idempotency-Key`, and `{"operation":"csv_profile_v1","csv":"name,quantity\nwidget,2\n"}` | `202` on initial acceptance and matching replay within 24 hours. Returns the same `jobId`, current job status, and `statusUrl`. The `Location` header points to `statusUrl`. Reuse with a different payload returns `409 IDEMPOTENCY_CONFLICT`. |
| `GET /v1/jobs` | Optional `limit` (1–100, default 20), `status`, and `cursor` | `200` with `items`, `nextCursor`, and `asOf` for the authenticated owner. The evaluated page is bounded even when filtering. |
| `GET /v1/monitoring` | Scope `jobs:monitor` on AWS | `200` with `observedAt` and approximate `work` and `deadLetter` message counts. A queue or individual count can be `null` when unavailable. |
| `GET /v1/jobs/{jobId}` | Canonical UUID | `200` with `jobId`, `operation`, `status`, `attemptCount`, `createdAt`, and `updatedAt`. Claimed records can include `firstClaimAt` and `lastFailure` with the latest failure code, time, and attempt. Terminal responses include `finishedAt`. Successful responses include `resultUrl`, and failed responses include `error.code`. Unknown jobs, jobs past retention, and jobs owned by a different principal return `404 JOB_NOT_FOUND`. |
| `GET /v1/jobs/{jobId}/result` | Canonical UUID | `200` with `jobId` and `result` after success. The API verifies ownership and reads the JSON artifact from S3. Returns `409 RESULT_NOT_READY` for `ACCEPTED` or `RUNNING`, `409 JOB_FAILED` for a terminal failed job, and `404 JOB_NOT_FOUND` under the same rules as the status route. |

`statusUrl` and `resultUrl` are relative API paths. Timestamps returned by the API are UTC RFC 3339. The application uses `400 INVALID_REQUEST` for invalid JSON, invalid fields, invalid job IDs, or an invalid or missing idempotency key, `413 PAYLOAD_TOO_LARGE` for size violations, `415 UNSUPPORTED_MEDIA_TYPE` for non-JSON submission, and `503 SERVICE_UNAVAILABLE` for a retryable infrastructure error. Submission retries reuse the same key and payload, including after a timeout or ambiguous response. Clients poll with backoff and jitter outside controlled benchmarks. Sensitive responses use `Cache-Control: no-store`.

```json
{"error":{"code":"RESULT_NOT_READY","message":"The job is still processing.","requestId":"request-id"}}
```

`Idempotency-Key` is 1–128 ASCII characters from `[A-Za-z0-9._-]`. Limit the JSON body to 512 KiB before parsing and the decoded CSV to 64 KiB of strict UTF-8. For `csv_profile_v1`, require exactly the `operation` and nonempty `csv` fields. `csv_aggregate_v1` also requires `column`, the exact header of the numeric column. Repeated JSON fields are invalid. The worker validates CSV content with a strict comma-delimited parser and a required header row. It accepts up to 64 distinct nonblank headers and 10,000 data records, preserves header order, and requires each record to match the header width. A header-only file yields zero counts. Count a cell as nonempty if it contains any non-whitespace character. Malformed CSV or violated content bounds produce `FAILED` with `INVALID_CSV`. The result shape for the example above is:

```json
{"rowCount":1,"columns":[{"name":"name","nonEmptyCount":1},{"name":"quantity","nonEmptyCount":1}]}
```

For example, submit `{"operation":"csv_aggregate_v1","column":"amount","csv":"amount\n2.5\n4\n"}`. For that operation, skip whitespace-only cells in the selected column. Accept decimal literals with up to 18 integral digits and 12 fractional digits, without scientific notation. Nonblank invalid values or a missing header produce `INVALID_CSV`. The result uses a JSON integer count and canonical decimal strings for all numeric aggregates. Sum, minimum and maximum are exact. Mean rounds half-even to at most 12 decimal places. With zero numeric values, sum is `"0"` and mean, minimum, and maximum are `null`.

```json
{"rowCount":2,"column":"amount","count":2,"sum":"6.5","mean":"3.25","minimum":"2.5","maximum":"4"}
```

## DynamoDB and S3 schema

One on-demand DynamoDB table uses string `PK` and `SK`. Persist timestamps used in conditions as integer epoch seconds and convert them at the HTTP boundary. Use an unambiguous canonical encoding for all compound inputs to SHA-256. `ownerHash` hashes issuer and subject, and `keyHash` hashes the idempotency key. The `requestHash` hashes the operation version, the selected column when supplied, and the SHA-256 of the exact UTF-8 CSV bytes. The API generates a random UUID for each new submission candidate.

| Record | PK | SK | Key attributes |
| --- | --- | --- | --- |
| Job | `JOB#<jobId>` | `META` | `ownerHash`, `requestHash`, `operation`, `inputKey`, `inputSha256`, `status`, `attemptCount`, `firstClaimAt`, `leaseToken`, `leaseExpiresAt`, `leaseMode`, `deadlineAt`, `createdAt`, `updatedAt`, `lastFailureCode`, `lastFailureAt`, `lastFailureAttempt`, terminal timestamps and result or failure metadata, `expiresAt`. |
| Idempotency | `OWNER#<ownerHash>` | `IDEMP#<keyHash>` | `jobId`, `requestHash`, `expiresAt`. One logical key per owner for 24 hours. |
| Outbox | `JOB#<jobId>` | `DISPATCH` | `state` (`PENDING`, `SENT`, or `CLOSED`), `nextAttemptAt`, `dispatchToken`, `dispatchLeaseExpiresAt`, `sendAttempts`, `expiresAt`. |

`DueIndex` is a sparse GSI with `duePk` and `dueSk` and key-only projection. Use `DISPATCH#<shard>` for pending outbox rows and `DEADLINE#<shard>` for nonterminal jobs. Derive one of four shards from the job ID. Sort on `<zero-padded epoch>#<jobId>` using the next dispatch time, job deadline, or expiry of a final work or recovery lease. The scheduler queries due items by kind and shard with pagination, a per-tick work limit, and fair allocation across shards. Every action rechecks the authoritative base record with a consistent read or conditional write because the index can lag. Remove index keys once a row no longer needs maintenance. The time index makes sweep costs proportional to queried shards and due work. [DynamoDB read consistency](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html)

The `OwnerJobsIndex` sparse GSI uses existing `ownerHash` and numeric `createdAt` data from job records. It projects status, timings and retry diagnostics and supports a bounded descending `Query` per owner. The API checks logical retention in the key query and binds cursors to the owner and status filter. Index reads can lag strongly consistent detail reads. [Query pagination](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_Query.html)

The `expiresAt` TTL attribute collects idempotency records after 24 hours and job/outbox records after seven days. Enforce these boundaries in application logic because TTL deletion is asynchronous. Condition the idempotency put on absence or expiry. Items and object keys for prior job IDs remain independent after idempotency key reuse. [DynamoDB TTL](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html)

- Input key · `inputs/v1/<ownerHash>/<jobId>.csv`, written once before acceptance with `If-None-Match: *` and its SHA-256. Workers verify the exact input bytes against the job record.
- Result key · `results/v1/<ownerHash>/<jobId>.json`, independent of worker or delivery. Canonical JSON bytes and object metadata bind the artifact to `jobId`, `operation`, `inputSha256`, and `resultSha256`. S3 lifecycle expiration applies after eight days to allow a margin over the API's seven-day retention and to collect submission orphans.

## Submission and dispatch

1. Validate the request and read its idempotency row consistently. Replay the referenced job for a matching unexpired hash. Return a conflict for an unexpired mismatched hash.
2. For a fresh candidate, write the immutable input to S3, then atomically insert the job (`ACCEPTED`, zero attempts), pending outbox row, and idempotency row with a DynamoDB transaction. Require absent job and outbox keys and an absent or logically expired idempotency row. On a transaction conflict or ambiguous result, strongly reread the idempotency row to resolve the winner before replying. A lost S3 response can be resolved by verifying an existing object at the candidate key. Unreferenced inputs from lost transactions or concurrent losers expire through lifecycle policy. [DynamoDB transactions](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html)
3. In AWS, the API delegates publication to the scheduled dispatcher. The API can return `202` as soon as durable acceptance is known, even when SQS is unavailable. The same dispatcher runs on a one-minute schedule. It claims pending outbox rows with a conditional lease, checks that the job is nonterminal and within its processing deadline, and sends the message `{"version":1,"jobId":"<uuid>"}` to SQS. Only a confirmed send allows the matching dispatch token to mark `SENT`. If send fails or remains uncertain, retry with capped exponential backoff and jitter. A crashed dispatcher leaves recoverable intent. An expired or terminal job causes its pending dispatch row to close.

The outbox covers both a crash before send and a successful send followed by a failed DynamoDB update. The latter can produce more than one SQS message for a job. Workers use the ID to load all processing inputs from the base table. Dispatch retries stop at the job deadline, and a publish that races with a terminal transition can produce a harmless late delivery.

## Lifecycle and worker behavior

The initial AWS profile uses a 30-second worker timeout, a 45-second lease, a 180-second queue visibility timeout, batch size up to five with a zero batching window, partial batch responses, and `maxReceiveCount = 5`. The source queue retains messages for one day and the DLQ for four days. `attemptCount` bounds successful work claims per job at five across all SQS messages. `ApproximateReceiveCount` belongs to a single message and drives SQS redrive. Use a one-hour processing deadline from acceptance, with shorter timing profiles for local recovery tests. Compose uses a 15-second work lease and a 20-second source visibility timeout. Validate timing and capacity before an approved AWS run. [AWS Lambda SQS configuration](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-configure.html)

| Transition | DynamoDB guard and action |
| --- | --- |
| New → `ACCEPTED` | Conditional submission transaction. Set the deadline and initial attempt count. |
| `ACCEPTED` → `RUNNING` | Claim an existing unexpired job before the deadline with attempts remaining. Increment `attemptCount` and assign a fresh lease token and expiry. |
| `RUNNING` → `RUNNING` | Reclaim before the deadline when the prior lease expires and attempts remain. Increment the attempt count and replace the token. The fifth claim moves the due index to its lease expiry in that same conditional write. |
| `RUNNING` → `SUCCEEDED` | Require the current unexpired token, a valid artifact, and a time before the deadline for a normal claim. Record result key and checksum, finish time, and remove lease and deadline index fields. A recovery claim can also complete after the job deadline or the final work lease expires. |
| `RUNNING` → `FAILED` | Require the current unexpired token and a permanent input or artifact failure before the deadline, or an eligible recovery claim that found no valid artifact. Store a stable failure code and remove lease and deadline index fields. |
| `ACCEPTED` → `FAILED` | After the deadline, require the maintenance lease and no work claim. Record `DISPATCH_TIMEOUT` if the outbox is still pending or was closed without confirmed send, otherwise `JOB_DEADLINE_EXCEEDED`. |
| Terminal → terminal | Keep terminal state immutable. Acknowledge terminal duplicates except for retry exhaustion, where SQS redrives remaining source copies. |

Workers claim before computing. After a claim, check for an existing artifact at the deterministic key. If absent, load and verify the input, compute the summary, and write the result with `If-None-Match: *` after checking the lease and deadline. A `412` triggers read and verification of the existing object. An ambiguous response triggers read and verification, then a retry if the object is absent. Treat a `409` conditional-write conflict as retryable. An artifact is valid when its job identity and input hash match and its content hash and schema validate. For an aggregate, validation also matches the result's column against the job's fixed column. Only after validation does a fenced DynamoDB transition expose `SUCCEEDED`. The API serves artifacts only for that state. [S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)

A timeout or crash after the S3 write leaves an artifact that the next valid lease holder can use to complete the job. After a fenced update fails, reread the base job before deciding whether to acknowledge the message. If S3 is unavailable or a successful job's stored artifact is missing or corrupt, the result route returns `503` and emits structured diagnostics. If a stale S3 request lands after a concurrent terminal failure, the API leaves that object inaccessible and lifecycle expiration removes it. DynamoDB and S3 are separate failure domains, so jobs can execute more than once even though the result key provides an immutable committed artifact.

**Processing retries.** Unacknowledged source messages become eligible for redelivery after the SQS visibility timeout. Use that as a fixed backoff for an individual message. The worker keeps its job lease until it expires and lets SQS schedule the retry. A duplicate source message can become eligible at a different time, but it still needs a valid claim. Dispatch retries have separate jittered backoff because jobs can be accepted before any SQS message exists. [SQS visibility timeout](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html)

| Outcome | Application behavior |
| --- | --- |
| Transient dependency failure, missing input, or unexpected processing error | Keep the message in flight. While the work lease is valid, conditionally record the latest categorized failure, timestamp, and claim number on the job. Report a retry even if the diagnostic write fails. |
| Malformed CSV or verified input or result corruption | Conditionally record `INVALID_CSV`, `INPUT_INTEGRITY_ERROR`, or `ARTIFACT_INTEGRITY_ERROR`. Acknowledge after the terminal write. Preserve any offending artifact for diagnosis until retention. |
| Active lease or no eligible claim | Report the record as unacknowledged and give responsibility to the existing lease or the recovery sweep. |
| Missing or expired job, committed success, or another terminal failure | Acknowledge the delivery. For a retained `RETRIES_EXHAUSTED` job, leave all source copies unacknowledged so native redrive can quarantine them. |
| Malformed queue message | Leave the record eligible for redrive. |

Return `batchItemFailures` with only failed message IDs. The local poller also isolates delete failures to the affected receipt. Redelivery after an uncertain acknowledgement sees the durable outcome and cannot rerun work for a terminal job. [Lambda partial batch responses](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-errorhandling.html)

**Recovery and DLQ.** The recovery sweep takes a conditional lease after an expired job deadline or final work lease. It checks the base row to reject stale index candidates and live leases. The fifth work claim makes the job due for recovery at lease expiry in the same write that increments the attempt count. A process can die immediately after claiming and leave a discoverable job. The sweep checks for an already written, validated artifact first. It promotes that artifact to `SUCCEEDED`, or records `RETRIES_EXHAUSTED` if all claims are spent and no artifact exists. Other deadlines produce `JOB_DEADLINE_EXCEEDED` or `DISPATCH_TIMEOUT` as appropriate. A corrupted result produces `ARTIFACT_INTEGRITY_ERROR`. If the lookup is temporarily unavailable, the recovery lease expiry schedules another reconciliation without consuming a work attempt.

SQS redrives per physical message, independently of the job's logical attempt count. A copy can reach the DLQ while a different copy owns a valid lease. Maintenance therefore derives job state from the DynamoDB row and S3 artifact. It leaves DLQ messages quarantined for operators to correlate by job ID and message ID with the last durable failure and structured logs. An exhausted job becomes terminal once eligible for a healthy sweep. Each remaining source copy can reach the DLQ after its own receive limit even after the job is terminal. Redrive timing depends on polling and retention. A fresh job after terminal failure uses a fresh idempotency key. [SQS dead-letter queues](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html)

## Reliability invariants

1. Durable acceptance implies input persistence, one job row, and durable queue intent. Matching submissions within the replay window return one job ID. Competing payloads for a key yield one winner.
2. Every job has at most one valid work or recovery lease at a time. Only its token can authorize the next terminal transition. A bounded number of logical attempts can still do duplicate work when a lease expires or an invocation outcome is uncertain.
3. At most one artifact can be created at a job's deterministic result key while the job is retained. A visible `SUCCEEDED` job references a validated artifact and terminal state never reopens.
4. Acknowledging a valid queue message requires a terminal, missing, or logically expired job. The durable outbox and the recovery sweep tolerate lost acknowledgements, missing messages, and worker crashes. The job's stored input key, input digest, operation version, and column are fixed by acceptance. Leases and diagnostics never change them. Progress requires DynamoDB, S3, and scheduled reconciliation to recover before retention and sufficient capacity to drain due work.
5. Authentication and ownership gate every API read. Queue messages carry a job ID and schema version. Object keys are derived server-side.

## Security, observability, and cost

- Use separate API, maintenance, and worker execution roles. The API accesses job and idempotency records, queries the owner index, writes acceptance transaction puts, and reads queue attributes for monitoring. It creates inputs and reads input or result artifacts. Maintenance accesses the due index and required table records, sends to the source queue, and reads the result prefix. The worker reads inputs, conditionally puts and reads results, conditionally updates job records, and has only source-queue polling permissions. Grant bucket-level `s3:ListBucket` on the dedicated artifact bucket to the worker and maintenance roles so a missing key can be distinguished from denied object access. Scope their object actions to the required prefixes. Scope resource ARNs and CloudWatch log permissions to project resources. Workers and APIs lack DLQ redrive and S3 delete permissions.
- Block public S3 access, enable service-managed encryption, configure CORS with explicit dashboard origins, and limit API rate and worker concurrency. Keep tokens in memory in the dashboard and out of query strings, logs, fixtures, and Git. Terraform receives issuer, audience, and allowed origins as configuration. Use an existing compatible issuer for AWS verification unless separately approved.
- Emit structured JSON for claims, duplicate or deferred deliveries, retries, result reuse, completions, and uncertain acknowledgements. Job events correlate by job ID and worker ID. Delivery events include message ID and receive count when supplied. Claims and terminal writes include state transitions and attempt count. Retry and finish events report attempt duration and stable error codes without raw exception data. In AWS, aggregate CloudWatch metrics by bounded outcome dimensions, set seven-day log retention, and alarm on queue age, errors, and DLQ arrivals.
- Use one region and one short-lived environment. Use worker maximum concurrency five, small Lambda memory allocations verified against the workload, DynamoDB on-demand, service-managed encryption, S3 lifecycle, throttled API traffic, and no EC2, NAT gateways, or load balancers. Revisit concurrency, memory, and throttles against the estimated workload before deployment.
- Before any approved apply or AWS load run, estimate regional costs for API calls including polls, Lambda invocations and duration, SQS operations, DynamoDB transactions/index access, S3 requests and storage, EventBridge activity, CloudWatch logs and alarms, and data transfer. Use a short test window with an explicit job/request ceiling, a spend alert, and a stop rule when projected total reaches $5. Treat alerts as delayed signals. Skip a run with projected spend above $10. [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html)
- At teardown, stop clients and scheduled processing, preserve sanitized run evidence, and empty the exact test bucket after confirming the account, region, and resource names. Run `terraform destroy` against the intended test state and verify no project queues, buckets, tables, Lambdas, schedules, log groups, or alarms remain. Document any intentionally external issuer or account-level budget. See the [AWS deployment and cleanup runbook](aws-deployment.md), [IAM guide](aws-security.md), and [cost estimate](aws-cost.md).
