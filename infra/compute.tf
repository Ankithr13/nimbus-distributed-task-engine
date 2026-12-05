locals {
  functions = {
    api = {
      timeout     = 15
      memory      = 256
      concurrency = 5
    }
    dispatcher = {
      timeout     = 40
      memory      = 256
      concurrency = 1
    }
    worker = {
      timeout     = local.worker_timeout
      memory      = 256
      concurrency = local.worker_concurrency
    }
  }
}

resource "aws_lambda_function" "component" {
  for_each = local.functions

  function_name                  = "${var.deployment}-${each.key}"
  role                           = aws_iam_role.lambda[each.key].arn
  runtime                        = "python3.12"
  handler                        = "nimbus.aws.${each.key}_handler"
  architectures                  = ["arm64"]
  timeout                        = each.value.timeout
  memory_size                    = each.value.memory
  reserved_concurrent_executions = each.value.concurrency
  filename                       = local.lambda_zip
  source_code_hash               = filebase64sha256(local.lambda_zip)

  environment {
    variables = merge({
      NIMBUS_JOB_TABLE              = aws_dynamodb_table.jobs.name
      NIMBUS_BUCKET                 = aws_s3_bucket.artifacts.bucket
      NIMBUS_WORK_LEASE_SECONDS     = tostring(local.work_lease_seconds)
      NIMBUS_DISPATCH_LEASE_SECONDS = tostring(local.dispatch_lease_seconds)
      NIMBUS_DEADLINE_SECONDS       = tostring(local.job_deadline_seconds)
      }, each.key == "worker" ? {} : { NIMBUS_QUEUE_URL = aws_sqs_queue.work.url },
    each.key == "api" ? { NIMBUS_DLQ_URL = aws_sqs_queue.dead.url } : {})
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.lambda[each.key].name
  }

  depends_on = [aws_iam_role_policy.lambda, aws_s3_bucket_policy.artifacts]
}

resource "aws_lambda_event_source_mapping" "jobs" {
  event_source_arn = aws_sqs_queue.work.arn
  function_name    = aws_lambda_function.component["worker"].arn
  batch_size       = 5
  enabled          = var.enable_worker

  maximum_batching_window_in_seconds = 0
  function_response_types            = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = local.worker_concurrency
  }

  depends_on = [aws_sqs_queue_redrive_allow_policy.jobs_only]
}

resource "aws_lambda_function_event_invoke_config" "dispatcher" {
  function_name                = aws_lambda_function.component["dispatcher"].function_name
  maximum_event_age_in_seconds = 120
  maximum_retry_attempts       = 0
}

resource "aws_scheduler_schedule_group" "jobs" {
  name = var.deployment
}

resource "aws_scheduler_schedule" "sweep" {
  name                = "reconcile-jobs"
  group_name          = aws_scheduler_schedule_group.jobs.name
  schedule_expression = "rate(1 minute)"
  state               = var.enable_dispatcher ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.component["dispatcher"].arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ source = "nimbus.scheduler" })

    retry_policy {
      maximum_event_age_in_seconds = 120
      maximum_retry_attempts       = 1
    }
  }

  depends_on = [aws_iam_role_policy.scheduler, aws_lambda_function_event_invoke_config.dispatcher]
}
