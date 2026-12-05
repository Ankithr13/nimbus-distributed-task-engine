mock_provider "aws" {}

override_resource {
  target          = aws_sqs_queue.dead
  override_during = plan
  values          = { arn = "arn:aws:sqs:us-east-1:123456789012:nimbus-dev-dead" }
}

override_resource {
  target          = aws_s3_bucket.artifacts
  override_during = plan
  values          = { arn = "arn:aws:s3:::nimbus-dev-123456789012-us-east-1-artifacts" }
}

variables {
  expected_account_id   = "123456789012"
  jwt_issuer            = "https://issuer.example.invalid"
  jwt_audience          = "nimbus-api"
  billing_alert_email   = "billing@example.invalid"
  enable_billing_alerts = true
  enable_api_ingress    = true
  enable_dispatcher     = true
  enable_worker         = true
}

run "deployment_contract" {
  command = plan

  assert {
    condition     = alltrue([for route in aws_apigatewayv2_route.jobs : route.authorization_type == "JWT" && length(route.authorization_scopes) == 1]) && length(aws_apigatewayv2_route.jobs) == 5
    error_message = "Every dashboard and job route must require JWT authentication and a scope."
  }

  assert {
    condition     = one(aws_apigatewayv2_route.jobs["Submit"].authorization_scopes) == "jobs:write" && alltrue([for key in ["Status", "Result", "History"] : one(aws_apigatewayv2_route.jobs[key].authorization_scopes) == "jobs:read"]) && one(aws_apigatewayv2_route.jobs["Monitoring"].authorization_scopes) == "jobs:monitor"
    error_message = "Submission and retrieval must require their respective scopes."
  }

  assert {
    condition     = one(aws_apigatewayv2_stage.jobs.default_route_settings).throttling_rate_limit <= 5 && aws_lambda_function.component["api"].reserved_concurrent_executions == 5
    error_message = "HTTP ingress and API Lambda must have explicit bounds."
  }

  assert {
    condition     = jsondecode(aws_sqs_queue.work.redrive_policy).maxReceiveCount == 5 && aws_sqs_queue.work.visibility_timeout_seconds == 6 * aws_lambda_function.component["worker"].timeout
    error_message = "The source queue must bound receives and provide adequate visibility."
  }

  assert {
    condition     = contains(aws_lambda_event_source_mapping.jobs.function_response_types, "ReportBatchItemFailures") && one(aws_lambda_event_source_mapping.jobs.scaling_config).maximum_concurrency == aws_lambda_function.component["worker"].reserved_concurrent_executions
    error_message = "Workers must isolate batch failures and stay within reserved concurrency."
  }

  assert {
    condition     = aws_dynamodb_table.jobs.billing_mode == "PAY_PER_REQUEST" && one(aws_dynamodb_table.jobs.ttl).attribute_name == "expiresAt" && toset([for index in aws_dynamodb_table.jobs.global_secondary_index : index.name]) == toset(["DueIndex", "OwnerJobsIndex"])
    error_message = "The table must keep the on-demand TTL and outbox index contract."
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.artifacts.block_public_acls && aws_s3_bucket_public_access_block.artifacts.block_public_policy && aws_s3_bucket_public_access_block.artifacts.ignore_public_acls && aws_s3_bucket_public_access_block.artifacts.restrict_public_buckets && !aws_s3_bucket.artifacts.force_destroy
    error_message = "The bucket must block public access and require intentional cleanup."
  }

  assert {
    condition     = aws_scheduler_schedule.sweep.schedule_expression == "rate(1 minute)" && aws_scheduler_schedule.sweep.state == "ENABLED" && aws_lambda_function.component["dispatcher"].reserved_concurrent_executions == 1
    error_message = "The durable recovery sweep must run regularly with bounded concurrency."
  }

  assert {
    condition     = toset([for rule in aws_budgets_budget.cost[0].notification : rule.threshold]) == toset([1, 5, 10])
    error_message = "Configure absolute cost alerts at $1, $5 and $10."
  }

  assert {
    condition     = length(aws_cloudwatch_metric_alarm.nimbus) == 6 && alltrue([for group in aws_cloudwatch_log_group.lambda : group.retention_in_days == 7])
    error_message = "Keep the essential alarms and seven-day retention."
  }

  assert {
    condition     = alltrue([for step in flatten([for role in local.runtime_statements : role]) : alltrue([for action in step.Action : !contains(["s3:DeleteObject", "dynamodb:Scan", "iam:PassRole"], action)])])
    error_message = "Runtime roles must avoid destructive S3, broad read, and role delegation actions."
  }

  assert {
    condition     = one([for statement in jsondecode(aws_s3_bucket_policy.artifacts.policy).Statement : statement if statement.Sid == "RequireCreateOnlyUploads"]).Condition.StringNotEquals["s3:if-none-match"] == "*"
    error_message = "Create-only writes must be enforced by the artifact bucket policy."
  }
}

run "browser_origin_allowlist" {
  command = plan

  variables {
    dashboard_origins = ["http://127.0.0.1:5173"]
  }

  assert {
    condition     = toset(one(aws_apigatewayv2_api.jobs.cors_configuration).allow_origins) == toset(["http://127.0.0.1:5173"]) && contains(one(aws_apigatewayv2_api.jobs.cors_configuration).allow_headers, "idempotency-key")
    error_message = "Browser CORS must allow the configured origin and idempotency header."
  }
}

run "quiesced_routes_and_scheduler" {
  command = plan

  variables {
    enable_api_ingress = false
    enable_dispatcher  = false
    enable_worker      = false
  }

  assert {
    condition     = length(aws_apigatewayv2_route.jobs) == 0 && length(aws_lambda_permission.gateway) == 0 && aws_scheduler_schedule.sweep.state == "DISABLED" && !aws_lambda_event_source_mapping.jobs.enabled
    error_message = "The teardown switches must disable new submissions and scheduled invocations."
  }
}
