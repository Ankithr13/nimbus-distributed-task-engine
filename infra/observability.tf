resource "aws_cloudwatch_log_group" "lambda" {
  for_each = local.functions

  name              = "/aws/lambda/${var.deployment}-${each.key}"
  retention_in_days = 7
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/apigateway/${var.deployment}"
  retention_in_days = 7
}

locals {
  metric_namespace = "Nimbus/${var.deployment}"
  log_signals = {
    worker-success   = { role = "worker", pattern = "{ ($.event = \"job_finished\") && ($.outcome = \"SUCCEEDED\") }", metric = "JobsSucceeded" }
    recovery-success = { role = "dispatcher", pattern = "{ ($.event = \"job_finished\") && ($.outcome = \"SUCCEEDED\") }", metric = "JobsSucceeded" }
    worker-failure   = { role = "worker", pattern = "{ ($.event = \"job_finished\") && ($.outcome = \"FAILED\") }", metric = "JobsFailed" }
    recovery-failure = { role = "dispatcher", pattern = "{ ($.event = \"job_finished\") && ($.outcome = \"FAILED\") }", metric = "JobsFailed" }
    worker-retry     = { role = "worker", pattern = "{ $.event = \"worker_retry\" }", metric = "WorkRetries" }
  }
  alarms = {
    dead-letter = {
      namespace   = "AWS/SQS"
      metric      = "ApproximateNumberOfMessagesVisible"
      dimensions  = { QueueName = aws_sqs_queue.dead.name }
      threshold   = 1
      statistic   = "Maximum"
      description = "Inspect quarantined delivery and reconcile its job ID against DynamoDB."
    }
    source-age = {
      namespace   = "AWS/SQS"
      metric      = "ApproximateAgeOfOldestMessage"
      dimensions  = { QueueName = aws_sqs_queue.work.name }
      threshold   = 300
      statistic   = "Maximum"
      description = "The source queue's oldest message is at least five minutes old."
    }
    worker-errors = {
      namespace   = "AWS/Lambda"
      metric      = "Errors"
      dimensions  = { FunctionName = aws_lambda_function.component["worker"].function_name }
      threshold   = 1
      statistic   = "Sum"
      description = "A worker invocation failed at the Lambda runtime level."
    }
    dispatcher-errors = {
      namespace   = "AWS/Lambda"
      metric      = "Errors"
      dimensions  = { FunctionName = aws_lambda_function.component["dispatcher"].function_name }
      threshold   = 1
      statistic   = "Sum"
      description = "A scheduled maintenance invocation failed at the Lambda runtime level."
    }
    scheduler-errors = {
      namespace   = "AWS/Scheduler"
      metric      = "TargetErrorCount"
      dimensions  = { ScheduleGroup = aws_scheduler_schedule_group.jobs.name }
      threshold   = 1
      statistic   = "Sum"
      description = "EventBridge Scheduler could not invoke the maintenance Lambda."
    }
    api-errors = {
      namespace   = "AWS/ApiGateway"
      metric      = "5xx"
      dimensions  = { ApiId = aws_apigatewayv2_api.jobs.id }
      threshold   = 3
      statistic   = "Sum"
      description = "At least three API server errors in a five-minute period."
    }
  }
}

resource "aws_cloudwatch_log_metric_filter" "signal" {
  for_each = local.log_signals

  name           = "${var.deployment}-${each.key}"
  log_group_name = aws_cloudwatch_log_group.lambda[each.value.role].name
  pattern        = each.value.pattern

  metric_transformation {
    name      = each.value.metric
    namespace = local.metric_namespace
    value     = "1"
    unit      = "Count"
  }
}

resource "aws_cloudwatch_metric_alarm" "nimbus" {
  for_each = local.alarms

  alarm_name          = "${var.deployment}-${each.key}"
  alarm_description   = each.value.description
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  threshold           = each.value.threshold
  statistic           = each.value.statistic
  comparison_operator = "GreaterThanOrEqualToThreshold"
  period              = 300
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_dashboard" "nimbus" {
  dashboard_name = var.deployment
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6
        properties = {
          title   = "Jobs and worker retries", region = var.region, period = 300, stat = "Sum"
          metrics = [for name in ["JobsSucceeded", "JobsFailed", "WorkRetries"] : [local.metric_namespace, name]]
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6
        properties = {
          title = "Work backlog and DLQ", region = var.region, period = 60, stat = "Maximum"
          metrics = [
            ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.work.name],
            ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.dead.name],
            ["AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", aws_sqs_queue.work.name, { yAxis = "right" }]
          ]
        }
      },
      {
        type = "metric", x = 0, y = 6, width = 12, height = 6
        properties = {
          title = "Lambda errors and throttles", region = var.region, period = 300, stat = "Sum"
          metrics = flatten([
            for role, fn in aws_lambda_function.component : [
              { metric = ["AWS/Lambda", "Errors", "FunctionName", fn.function_name, { label = "${role} errors" }] },
              { metric = ["AWS/Lambda", "Throttles", "FunctionName", fn.function_name, { label = "${role} throttles" }] }
            ]
          ])[*].metric
        }
      },
      {
        type = "metric", x = 12, y = 6, width = 12, height = 6
        properties = {
          title = "HTTP request health", region = var.region, period = 300, stat = "Sum"
          metrics = [
            ["AWS/ApiGateway", "Count", "ApiId", aws_apigatewayv2_api.jobs.id],
            ["AWS/ApiGateway", "4xx", "ApiId", aws_apigatewayv2_api.jobs.id],
            ["AWS/ApiGateway", "5xx", "ApiId", aws_apigatewayv2_api.jobs.id]
          ]
        }
      }
    ]
  })
}

resource "aws_budgets_budget" "cost" {
  count = var.enable_billing_alerts ? 1 : 0

  account_id   = var.expected_account_id
  name         = "${var.deployment}-account-cost"
  budget_type  = "COST"
  limit_amount = "10"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = toset([1, 5, 10])

    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "ABSOLUTE_VALUE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = var.billing_alert_email == null ? [] : [var.billing_alert_email]
    }
  }

  lifecycle {
    precondition {
      condition     = var.billing_alert_email != null
      error_message = "Set the approved billing alert email or use an existing account budget before deployment."
    }
  }
}
