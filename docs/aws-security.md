# AWS security and IAM

## Request and data boundaries

API Gateway terminates HTTPS and authenticates each dashboard and job route with an existing JWT issuer. Submission requires `jobs:write`. History, status and result require `jobs:read`. Stack-wide queue monitoring requires `jobs:monitor`. The issuer must publish compatible RSA signing keys and issue access tokens carrying the configured audience and scopes. The application derives ownership from issuer and subject. It uses consistent DynamoDB reads and responds with HTTP 404 for cross-owner lookups. API and Lambda logs omit tokens and payloads. [HTTP API JWT authorization](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-jwt-authorizer.html)

S3 uses Bucket Owner Enforced ownership, all public access blocks, SSE-S3, and a TLS-only policy. The bucket policy requires `If-None-Match: *` for input and result writes. The runtime grants no S3 deletion. DynamoDB and SQS use service-owned encryption. Credentials come from AWS-managed execution roles. Terraform stores local configuration, state, and plan artifacts in ignored locations. Access to those files should match access to the deployment. [S3 conditional write enforcement](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html)

Nimbus accepts up to 512 KiB of JSON and 64 KiB of decoded CSV. The worker checks CSV structure, record and field bounds, and numeric operations. API Gateway and Lambda can enforce their own platform payload limits before the application sees a request.

## Runtime roles

| Principal | Allowed access |
| --- | --- |
| API Lambda | Get owned job/idempotency records through the application, query the owner index, write acceptance transaction puts, read input or result keys, create input keys, read source and DLQ attributes, and write its own log streams. |
| Dispatcher Lambda | Query the table and its exact due index, read or update `JOB#` rows, send to the source queue, read results for recovery, and write its own log streams. |
| Worker Lambda | Read or update `JOB#` rows, receive and delete source messages and read source queue attributes, read inputs and results, create results, and write its own log streams. |
| EventBridge Scheduler | Invoke only the dispatcher function. Its trust is scoped to the approved account and the named schedule group. |
| API Gateway | Invoke the API function from the authenticated route integrations in the default stage. |

AWS requires bucket-level `s3:ListBucket` for the worker and dispatcher to reliably distinguish a missing result key from a denied request. They have it only on the dedicated bucket. Object operations remain scoped to the consumed prefixes. Both table and exact index ARNs are named for dispatcher queries. DynamoDB authorizes the acceptance transaction using the item actions, and the API role’s `PutItem` grant is limited to `TransactWriteItems`. Allow-policy wildcards scope variable object keys, DynamoDB job partition keys and log stream names. The bucket policy’s TLS deny applies to all S3 operations on this bucket. [DynamoDB transactional IAM evaluation](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/specifying-conditions.html) · [Scheduler confused-deputy protection](https://docs.aws.amazon.com/scheduler/latest/UserGuide/cross-service-confused-deputy-prevention.html)

## Deployer and operator permissions

Use an existing, short-lived AWS CLI profile tied to a role in the approved account. Have the account owner provision the permission set outside Nimbus. The deployer's role should be bounded by the account owner and the selected deployment prefix where resource-level scoping or tags are supported.

| Permission scope | Controller needs |
| --- | --- |
| Plan and verification | STS caller identity, Lambda account settings, and scoped Get/List/Describe access for the Terraform-managed services and named resources. |
| Infrastructure apply and destroy | Create, update, tag, and delete the named API Gateway HTTP API resources, four IAM roles and inline policies, three Lambda functions and bindings, EventBridge Scheduler group and schedule, two SQS queues and attributes, the DynamoDB table and TTL, the S3 bucket and its policies, and CloudWatch groups, filters, dashboard, and alarms. |
| Passing roles | `iam:PassRole` for the three Nimbus Lambda roles to Lambda and the Nimbus scheduler role to Scheduler. Scope to the exact role ARNs and `iam:PassedToService`. |
| API access logs | Access-log delivery setup requires the documented CloudWatch Logs delivery and resource-policy permissions for the deployer. Some control-plane operations use account-level scope. |
| Cost alerting | AWS Budgets create/update/delete/view for the approved account and budget. The billing owner controls visibility and permitted recipients. |
| Approved diagnostics and teardown | Scoped source send for the duplicate test, read-only table/object/log checks, DLQ inspection, and object deletion confined to the artifact bucket for teardown. Treat approved temporary fault-injection permissions separately. |

Any scoped deployer policy remains subject to organization service control policies, permission boundaries, region and service quotas, and account billing permissions. The application runtime roles are managed by Terraform and are separate from these operator permissions. [API Gateway log delivery permissions](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-logging.html)
