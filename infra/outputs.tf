output "api_url" {
  description = "HTTPS API Gateway URL for smoke tests."
  value       = aws_apigatewayv2_api.jobs.api_endpoint
}

output "deployment_resources" {
  description = "Exact state-owned names used by account-checked runbooks."
  value = {
    account_id     = var.expected_account_id
    region         = var.region
    name           = var.deployment
    paused         = !var.enable_api_ingress && !var.enable_dispatcher && !var.enable_worker
    api_id         = aws_apigatewayv2_api.jobs.id
    bucket         = aws_s3_bucket.artifacts.bucket
    table          = aws_dynamodb_table.jobs.name
    queue          = aws_sqs_queue.work.url
    dead_letter    = aws_sqs_queue.dead.url
    worker_mapping = aws_lambda_event_source_mapping.jobs.uuid
    schedule       = aws_scheduler_schedule.sweep.name
    schedule_group = aws_scheduler_schedule_group.jobs.name
    functions      = { for role, fn in aws_lambda_function.component : role => fn.function_name }
    roles          = concat(values(aws_iam_role.lambda)[*].name, [aws_iam_role.scheduler.name])
    log_groups     = concat(values(aws_cloudwatch_log_group.lambda)[*].name, [aws_cloudwatch_log_group.api.name])
    alarms         = values(aws_cloudwatch_metric_alarm.nimbus)[*].alarm_name
    dashboard      = aws_cloudwatch_dashboard.nimbus.dashboard_name
    budget         = try(aws_budgets_budget.cost[0].name, null)
  }
}
