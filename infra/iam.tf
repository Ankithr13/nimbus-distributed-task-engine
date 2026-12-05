locals {
  job_table    = aws_dynamodb_table.jobs.arn
  job_index    = "${local.job_table}/index/DueIndex"
  bucket       = aws_s3_bucket.artifacts.arn
  inputs       = "${local.bucket}/inputs/v1/*"
  results      = "${local.bucket}/results/v1/*"
  source_queue = aws_sqs_queue.work.arn
  job_keys_only = {
    "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["JOB#*"] }
    Null                      = { "dynamodb:LeadingKeys" = "false" }
  }

  runtime_statements = {
    api = [
      { Action = ["dynamodb:GetItem"], Resource = local.job_table },
      { Action = ["dynamodb:Query"], Resource = [local.job_table, "${local.job_table}/index/OwnerJobsIndex"] },
      { Action = ["sqs:GetQueueAttributes"], Resource = [local.source_queue, aws_sqs_queue.dead.arn] },
      {
        Action    = ["dynamodb:PutItem"]
        Resource  = local.job_table
        Condition = { StringEquals = { "dynamodb:EnclosingOperation" = "TransactWriteItems" } }
      },
      { Action = ["s3:PutObject"], Resource = local.inputs },
      { Action = ["s3:GetObject"], Resource = [local.inputs, local.results] }
    ]
    worker = [
      { Action = ["dynamodb:GetItem", "dynamodb:UpdateItem"], Resource = local.job_table, Condition = local.job_keys_only },
      { Action = ["s3:ListBucket"], Resource = local.bucket },
      { Action = ["s3:GetObject"], Resource = [local.inputs, local.results] },
      { Action = ["s3:PutObject"], Resource = local.results },
      { Action = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"], Resource = local.source_queue }
    ]
    dispatcher = [
      { Action = ["dynamodb:GetItem", "dynamodb:UpdateItem"], Resource = local.job_table, Condition = local.job_keys_only },
      { Action = ["dynamodb:Query"], Resource = [local.job_table, local.job_index] },
      { Action = ["s3:ListBucket"], Resource = local.bucket },
      { Action = ["s3:GetObject"], Resource = local.results },
      { Action = ["sqs:SendMessage"], Resource = local.source_queue }
    ]
  }
}

resource "aws_iam_role" "lambda" {
  for_each = local.functions

  name = "${var.deployment}-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "lambda" {
  for_each = local.functions

  name = "nimbus-runtime"
  role = aws_iam_role.lambda[each.key].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [for statement in local.runtime_statements[each.key] : merge({ Effect = "Allow" }, statement)],
      [{
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.lambda[each.key].arn}:log-stream:*"
      }]
    )
  })
}

resource "aws_iam_role" "scheduler" {
  name = "${var.deployment}-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.expected_account_id }
        ArnEquals    = { "aws:SourceArn" = aws_scheduler_schedule_group.jobs.arn }
      }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  name = "invoke-nimbus-dispatcher"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["lambda:InvokeFunction"]
      Resource = aws_lambda_function.component["dispatcher"].arn
    }]
  })
}
