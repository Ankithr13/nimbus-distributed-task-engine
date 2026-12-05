# Nimbus AWS deployment runbook

**Approval checkpoint** · The serverless infrastructure and Lambda artifact have been prepared locally. A real AWS plan, deployment, and cloud verification are pending. The plan stage and apply stage have separate approvals.

## AWS topology

~~~mermaid
flowchart LR
    Client -->|HTTPS JWT| Gateway[API Gateway]
    Gateway --> API[API Lambda]
    API -->|Store input and read artifacts| S3[Private S3]
    API -->|Commit job and outbox| DDB[DynamoDB and DueIndex]
    Timer[EventBridge Scheduler] --> Maintenance[Dispatcher Lambda]
    Maintenance -->|Claim due records and finish recovery| DDB
    Maintenance -->|Verify saved results| S3
    Maintenance --> Work[SQS Standard]
    Work --> Worker[Worker Lambda]
    Work -->|Redrive| DLQ[SQS DLQ]
    Worker -->|Claim and finish| DDB
    Worker -->|Create result conditionally| S3
~~~

| Component | Configuration |
| --- | --- |
| HTTP API | API Gateway HTTPS default stage, existing OIDC JWT issuer, read/write route scopes, and default throttles of 5 requests per second and burst 10 per route. |
| Lambda | Three ARM64 Python 3.12 functions with 256 MiB each. API, dispatcher, and worker timeouts are 15, 40, and 30 seconds. Reserved concurrency is 5, 1, and 5, respectively. |
| DynamoDB | On-demand table, existing composite key, sparse DueIndex and OwnerJobsIndex, and TTL on `expiresAt`. |
| Work queue and DLQ | SQS Standard, service-managed encryption, 180-second visibility, five receives before redrive, one-day source and four-day DLQ retention. The worker event mapping caps concurrency at five, handles up to five records with zero configured batch window, and reports record-level failures. |
| Dispatcher | EventBridge Scheduler uses a dedicated schedule group and role. A rate of one minute drives outbox dispatch and job recovery. One short target-delivery retry is configured. A later tick rechecks the same durable state if a tick is lost. |
| Artifacts | One private SSE-S3 bucket, create-only writes under the two versioned prefixes, eight-day object expiry, and one-day abort of incomplete multipart uploads. |
| Observability | Seven-day Lambda and gateway logs, one dashboard, six standard operational alarms, three application metric series, and a notifications-only $10 monthly budget with actual thresholds at $1, $5, and $10. |

The API writes the input and commits the job and outbox transaction before returning HTTP 202. Its queue access is restricted to reading attributes for monitoring. The first publish normally waits for the next scheduler tick, so allow roughly one minute plus service delay at low load. Dispatcher and worker admit new work only while their invocation has enough time left. A truncated sweep revisits unstarted records on later invocations. The start shard rotates across minutes. The worker returns unstarted records as batch failures so SQS can redeliver them.

The DLQ retains physical deliveries for diagnosis. The scheduled sweep uses conditional DynamoDB claims to complete an existing artifact or resolve exhausted and overdue jobs, even when their source deliveries have already entered the DLQ. Real queue delivery and maintenance timing must be verified during the approved AWS smoke window. [SQS event mapping configuration](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-configure.html)

## Local preparation

Install Python 3.12 and Terraform. The checked Terraform version is 1.17.3 and the provider is pinned in the lock file. From the repository root:

~~~sh
python3.12 infra/scripts/package.py
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false -input=false -lockfile=readonly
terraform -chdir=infra validate
AWS_EC2_METADATA_DISABLED=true terraform -chdir=infra test
~~~

The tests mock the AWS provider and only execute test plans. Provider initialization downloads plugins from HashiCorp and does not require an AWS session. Packaging uses hash-locked wheels and fixed archive metadata. The local state, ZIP, and saved plans belong to the ignored Terraform and build paths. [Terraform releases](https://releases.hashicorp.com/terraform/) · [Terraform provider mocks](https://developer.hashicorp.com/terraform/language/tests/mocking)

## Deployment readiness checklist

- [x] Standalone repository and original regression baseline verified.
- [x] Reproducible Lambda ZIP built and its three handlers imported locally.
- [x] Terraform formatting, validation, mocked plans, runtime regression, and operator safeguards verified.
- [ ] Confirm the sandbox account, selected role, AWS CLI v2, regional quota, and OIDC issuer with smoke token scopes.
- [ ] Confirm the notification recipient, 24-hour verification window, and cost envelope.
- [ ] Approve read-only account access and review a real saved plan.
- [ ] Approve applying that exact plan and run the AWS checks.
- [ ] Approve teardown, verify resource absence, and record final costs once billing settles.

## Sign in and approve a real plan

1. Use an existing approved sandbox account and assigned AWS CLI v2 profile. For IAM Identity Center, you need the organization’s start URL, SSO Region, target account and assigned permission set. The SSO Region can differ from `us-east-1`. If you already have a working named role profile, reuse it.
2. In your own terminal, configure or sign in to the profile and check the account. Replace the account placeholder with your approved 12-digit ID. Keep AWS credentials and token values in the local SSO flow.

~~~sh
aws configure sso --profile nimbus-dev
aws sso login --profile nimbus-dev
export AWS_PROFILE=nimbus-dev
export NIMBUS_AWS_REGION=us-east-1
export NIMBUS_AWS_ACCOUNT_ID='YOUR_12_DIGIT_ACCOUNT_ID'
aws sts get-caller-identity --profile "$AWS_PROFILE" --region "$NIMBUS_AWS_REGION"
cp -n infra/nimbus.tfvars.example infra/nimbus.auto.tfvars
~~~

3. Edit `infra/nimbus.auto.tfvars` locally. Use the approved account and region, a unique deployment prefix, an existing API Gateway-compatible OIDC issuer and audience, and an approved billing email. The app issuer is separate from the AWS SSO profile. The issuer must grant `jobs:write` and `jobs:read` to the intended smoke identity. Grant `jobs:monitor` to identities that can view stack-wide queue attributes. Set exact `dashboard_origins` for the browser console.
4. Approve **read-only AWS account access and a Terraform plan** for the selected account, profile, and region. The script checks the caller and available Lambda concurrency before the first plan. Nimbus requests 11 reserved executions, and AWS requires 100 unreserved executions to remain available. Resolve any quota shortfall with the account owner before approving deployment. Read the [IAM prerequisites](aws-security.md#deployer-and-operator-permissions) and [cost estimate](aws-cost.md).
5. Once plan access is explicitly approved, generate the saved plan and review it locally. Treat the saved plan and its JSON form as sensitive.

~~~sh
python3.12 infra/scripts/package.py
python3.12 infra/scripts/deploy.py plan
terraform -chdir=infra show build/deploy.tfplan
~~~

6. Review every resource, IAM action, account, region, billing scope, and cost envelope. For a fresh environment expect creates and an empty deletion list. After that review, approve **applying the specific saved plan**. The script requires its digest at an interactive prompt and checks the Lambda artifact hash against the saved plan. Use the same checkout, state, and AWS profile for apply.

~~~sh
python3.12 infra/scripts/deploy.py apply
~~~

Stop if any permission, quota, account, issuer, or billing requirement remains unresolved. If an apply fails partway, preserve the state and generate a fresh plan for the same account after reviewing what exists. [AWS CLI installation](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) · [AWS SSO setup](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html) · [Lambda reserved concurrency](https://docs.aws.amazon.com/lambda/latest/dg/configuration-concurrency.html)

## Approved cloud verification

After apply, use an access token from the existing issuer. The smoke script reads `NIMBUS_SMOKE_TOKEN` from the shell and discovers the HTTPS endpoint from local Terraform state. If a second authorized subject is available, set `NIMBUS_SMOKE_OTHER_TOKEN` for a cross-owner check. Enter tokens through a hidden prompt or your local secret manager.

~~~sh
python3.12 infra/scripts/smoke.py --jobs 3
terraform -chdir=infra output -json deployment_resources
~~~

Record the account alias, region, date, source commit, plan digest, sanitized job IDs, observed outcomes, and cleanup status separately from the Moto evidence.

| Cloud check | Evidence to capture |
| --- | --- |
| HTTP, auth, and small concurrent workload | Run the smoke script. Confirm distinct successful jobs, replayed idempotency keys, exact aggregates, HTTP 401 for missing tokens, and HTTP 404 for another subject when supplied. Check rejection of a token missing each route scope. |
| Pipeline and observability | Observe API request IDs, dispatcher send, worker claim and finish in CloudWatch. Use the job ID to query DynamoDB consistently for the job and outbox and inspect the expected S3 key and SHA-256 metadata. Confirm dashboard data arrives. Metric delivery may lag logs. |
| Duplicate delivery | After a clean success, use the scoped operator permission to run `aws sqs send-message --queue-url "$queue_url" --message-body "{\"version\":1,\"jobId\":\"$job_id\"}"`. Compare job attempt count, terminal timestamp, S3 ETag and checksum before and after. Expect no second commit. |
| Outbox recovery | In the disposable environment, review and apply a temporary config with `enable_dispatcher=false` while ingress stays enabled. Submit one new job and observe `ACCEPTED` and `PENDING`. Restore the dispatcher through a reviewed plan and confirm completion without resubmission. |
| Worker exit, stale fencing, and saved artifact | Use a separately reviewed test-only worker revision scoped to specific smoke job IDs. Exercise process exit after claim and interruption between S3 put and DynamoDB finish. Wait for visibility and lease expiry, then verify the old token’s conditional write fails, a later delivery can claim, and any valid artifact is reused. Restore the normal package and record the rollback. |
| Bounded retries and the DLQ | In the same disposable environment, use an approved test-only fault that keeps a specific job retryable. Wait through visibility cycles. Verify at most five work claims, a corresponding SQS message in the DLQ, a terminal DynamoDB outcome, and a healthy sibling job completing. Preserve quarantine evidence until teardown. |

The normal Lambda artifact uses production handlers. Fault injection and any temporary cloud changes require their own review and authorization. Keep the initial cloud workload within the [planned limits](aws-cost.md).

## Cleanup and verification

Stop test clients and preserve sanitized evidence locally. Use the same account, profile, deployment configuration, and state directory. The pause plan removes API job routes and disables the scheduler and worker mapping. Inspect the plan, approve it interactively, then allow at least three minutes for queued scheduler invocations and in-flight functions to finish.

~~~sh
python3.12 infra/scripts/deploy.py pause-plan
terraform -chdir=infra show build/pause.tfplan
python3.12 infra/scripts/deploy.py pause-apply
~~~

Review the destroy-only plan. Destroy permanently deletes the approved deployment’s data. The script checks account ownership, requires an interactive digest, empties the two artifact prefixes in the dedicated bucket, applies the saved destroy plan, and checks the recorded resource names and IDs. Keep state and the cleanup snapshot until verification succeeds.

~~~sh
python3.12 infra/scripts/cleanup.py plan
terraform -chdir=infra show build/destroy.tfplan
python3.12 infra/scripts/cleanup.py apply
python3.12 infra/scripts/cleanup.py verify
~~~

If deletion is still propagating, rerun `verify`. If S3 versioning or unexpected object prefixes appear, inspect and resolve the data with the account owner before retrying. The cleanup check covers the API, three functions and mapping, table, bucket, queues, schedule and group, roles, log groups, alarms, dashboard, and the Nimbus budget when enabled. An external identity provider and any pre-existing account budget stay managed by their owners. Review the final charges after billing updates.
