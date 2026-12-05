# AWS cost estimate

Estimate for one `us-east-1` development deployment, checked December 4, 2026. The plan allows one 24-hour verification window, up to **100 jobs and 2,000 HTTP requests**, and three concurrent smoke clients initially. Rates below use public on-demand USD pricing and charge dashboard, alarm, and custom metric fees for a full month to avoid depending on proration or free-tier eligibility. No AWS charges have been measured.

| Service | Usage assumption and unit rates | Estimated USD |
| --- | --- | ---: |
| API Gateway HTTP API | 2,000 calls including polling, auth probes and replays at $1.00 per million | $0.002 |
| Lambda | 3,640 invocations at $0.20 per million and 305 ARM GB-seconds at $0.0000133334. At 256 MiB this assumes 2,000 API invocations averaging 0.2 s, 1,440 maintenance invocations averaging 0.5 s, and 200 worker invocations averaging 0.5 s | $0.0048 |
| EventBridge Scheduler | 1,440 minute ticks at $1.00 per million invocations | $0.0014 |
| SQS Standard | 25,000 requests at $0.40 per million, including idle polls and retries | $0.010 |
| DynamoDB Standard | 5,000 write units at $0.625 per million, 25,000 read units at $0.125 per million, and 0.02 GB-month at $0.25. Includes transaction and sparse index activity for dispatch and owner history | $0.0113 |
| S3 Standard | 400 write/list requests at $0.005 per thousand, 1,500 GET/HEAD at $0.0004 per thousand, and 0.02 GB-month at $0.023 | $0.0031 |
| CloudWatch Logs | Up to 0.05 GB ingested at $0.50 per GB and 0.05 GB-month at $0.03 per GB-month | $0.0265 |
| CloudWatch monitoring | One dashboard at $3, six standard alarms at $0.10 each, three custom metric series at $0.30 each, and $0.02 set aside for queries | $4.52 |
| Transfer allowance | 0.1 GB at an assumed $0.09 per GB for internet egress | $0.009 |
| AWS Budgets | One notifications-only budget | $0.00 |
| **Estimated subtotal** | Sum before operational allowance | **$4.59** |
| **Planning envelope** | Subtotal plus $0.35 allowance | **$4.94** |

AWS rates and actual billability vary by usage tier and account. The estimate excludes costs of the external identity provider, unrelated account usage, taxes, and support plans.

Pricing sources by component are [HTTP API](https://aws.amazon.com/api-gateway/pricing/), [Lambda](https://aws.amazon.com/lambda/pricing/), [EventBridge](https://aws.amazon.com/eventbridge/pricing/), [SQS](https://aws.amazon.com/sqs/pricing/), [DynamoDB](https://aws.amazon.com/dynamodb/pricing/), [S3](https://aws.amazon.com/s3/pricing/), [CloudWatch](https://aws.amazon.com/cloudwatch/pricing/), and [AWS Budgets](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/).

## Cost controls

- Use one account and Region. Target below **$5** and keep maximum planned spend at **$10**. Recheck estimates before approval. Pause intake if the projected project total reaches $5 or the approved usage or time ceiling is reached.
- Limit Lambda durations, memory and concurrency, API stage throughput, job size, queue retention, artifact age, and log retention. The stage throttle is a throughput control. Unexpected client traffic and retries can still add charges.
- Set an account-wide $10 monthly budget with actual notifications at $1, $5 and $10. It counts other activity in the account and can trigger sooner than the Nimbus estimate. Billing alerts are delayed and **are not hard spending limits**. If budget configuration is unavailable, the account owner must confirm equivalent existing alerts before disabling the Terraform budget. [How AWS Budgets updates cost information](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html)
- Stop test clients after verification and execute the [cleanup runbook](aws-deployment.md#cleanup-and-verification). A paused environment can still incur monitoring or retained-data charges until destroyed.
