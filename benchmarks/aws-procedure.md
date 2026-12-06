# AWS benchmark procedure and cost forecast

AWS deployment and this benchmark remain pending explicit approval. The local Moto measurements use a one-second dispatcher sleep, independent worker processes, and loopback services. The AWS stack has a one-minute schedule, Lambda event-source mapping with batch size five, and independently provisioned service limits. Compare the environments using their separate measurements.

## Approved stages and evidence

1. Complete the existing [deployment readiness, authentication, plan approval, and smoke runbook](../docs/aws-deployment.md). Record Region, code and Lambda package digests, service limits, stage burst and rate, active worker maximum concurrency, batch configuration, and exact test window. Use the sandbox deployment in `us-east-1` and get approval for job count, aggregate request ceiling, and spending ceiling.
2. In the existing deployment envelope, verify three distinct jobs and exact results, replay a key, and test auth and ownership. Progress to 100 jobs with no more than five clients and at most 2,000 HTTP requests, including auth probes, polls, replays, and dashboard calls. Use a short test-only identity through the existing OIDC issuer. Keep the token and account details outside saved evidence.
3. Gate intake centrally with an aggregate limit of four requests per second across submit, status, replay, and result calls. The current Terraform stage targets five requests per second with burst ten. Use a fixed 15-second polling interval with staggered starts for the initial baseline, log backoffs and all 429s, and set a hard total-request ceiling in the client. Reserve part of that ceiling for result verification and drain. Implement and dry-run the AWS pacing and operator budget controls on loopback before using a cloud endpoint. The provided runner is scoped to a disposable local stack. [HTTP API throttling](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-throttling.html)
4. After an approved smaller stage has passed, review cost and telemetry before raising 500, 1,000, 5,000, or 10,000 jobs in separate windows. Account for scheduler delay in status-poll demand and check token expiry or renewal with the authorized issuer. Experiment with AWS event-source maximum concurrency only under a separately reviewed quota and plan. Keep client count and one-outstanding-job behavior consistent in capacity comparisons.
5. Collect client request and job rows, CloudWatch API/Lambda error and throttle counts, invocation duration and billed duration, concurrent execution, SQS age/depth and DLQ occupancy, and DynamoDB throttling. Preserve S3 key counts by run identity. Evaluate correct terminal outcomes by comparing every successful result with the synthetic oracle. Report missing data and explicitly identify the denominator for each percentile.
6. Stop new work at the approved job, request, time, or cost ceiling, or immediately on an incorrect result. Pause after sustained throttling or dependency errors, excessive queue age, or unexpected DLQ activity. Keep the reserved drain budget. Export evidence, revert any test-only fault hooks, and follow the [pause and cleanup procedure](../docs/aws-deployment.md#cleanup-and-verification). Route fault experiments only to explicitly selected synthetic jobs in the sandbox.

## Incremental envelope for a separately approved 10,000-job run

Illustrative ceiling inputs in USD for `us-east-1`, estimated December 6, 2026. The planning example assumes at most eight hours of test traffic and charges one month of monitoring. It uses public on-demand rates without depending on credits, free tier, or exact proration. The HTTP and request ceilings are planning inputs. Throughput requires its own approved measurement.

| Component | Ceiling usage used in this estimate | USD |
| --- | --- | ---: |
| HTTP API | 100,000 requests at $1.00/million | 0.100 |
| Lambda ARM | 120,000 invocations at $0.20/million and 11,000 GB-seconds at $0.0000133334 | 0.171 |
| EventBridge Scheduler | 480 invocations at $1.00/million | 0.001 |
| SQS | 500,000 requests at $0.40/million, including idle receives | 0.200 |
| DynamoDB Standard | 250,000 writes at $0.625/million, 250,000 reads at $0.125/million, and 0.1 GB-month at $0.25 | 0.213 |
| S3 Standard | 30,000 PUT/LIST at $0.005/1,000, 60,000 GET at $0.0004/1,000, and 0.1 GB-month at $0.023 | 0.176 |
| CloudWatch Logs | 0.5 GB ingestion at $0.50/GB and 0.5 GB-month at $0.03 | 0.265 |
| CloudWatch monitoring | Dashboard, alarms, custom series, and query allowance per Phase 4 | 4.520 |
| Egress allowance | 0.5 GB at the planning rate of $0.09/GB | 0.045 |
| **Estimated total** | Before reserve or other account usage | **5.69** |
| **Planning ceiling** | Includes $0.75 allowance | **6.44** |

The existing 100-job [Phase 4 envelope](../docs/aws-cost.md) is $4.94. The larger example exceeds the default $5 project target. Keep the 100-job scope unless the operator approves a separately reviewed envelope within the $10 maximum or an updated estimate fits the $5 target. Avoid double-counting existing shared monthly charges if the approved window can substantiate them. Billing alerts can lag. Keep the client and teardown controls in place. [API Gateway pricing](https://aws.amazon.com/api-gateway/pricing/) · [Lambda pricing](https://aws.amazon.com/lambda/pricing/) · [EventBridge pricing](https://aws.amazon.com/eventbridge/pricing/) · [SQS pricing](https://aws.amazon.com/sqs/pricing/) · [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/on-demand/) · [S3 pricing](https://aws.amazon.com/s3/pricing/) · [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/)
