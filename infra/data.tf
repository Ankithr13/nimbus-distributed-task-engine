locals {
  max_receives           = 5
  worker_timeout         = 30
  worker_concurrency     = 5
  work_lease_seconds     = 45
  dispatch_lease_seconds = 15
  job_deadline_seconds   = 3600
  visibility_seconds     = 6 * local.worker_timeout
  lambda_zip             = "${path.module}/build/nimbus.zip"
  artifact_bucket_name   = "${var.deployment}-${var.expected_account_id}-${var.region}-artifacts"
}

resource "aws_dynamodb_table" "jobs" {
  name         = "${var.deployment}-jobs"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "PK"
  range_key    = "SK"

  dynamic "attribute" {
    for_each = { PK = "S", SK = "S", duePk = "S", dueSk = "S", ownerHash = "S", createdAt = "N" }
    content {
      name = attribute.key
      type = attribute.value
    }
  }

  global_secondary_index {
    name            = "DueIndex"
    projection_type = "KEYS_ONLY"

    key_schema {
      attribute_name = "duePk"
      key_type       = "HASH"
    }

    key_schema {
      attribute_name = "dueSk"
      key_type       = "RANGE"
    }
  }

  global_secondary_index {
    name               = "OwnerJobsIndex"
    projection_type    = "INCLUDE"
    non_key_attributes = ["jobId", "operation", "status", "attemptCount", "updatedAt", "firstClaimAt", "finishedAt", "errorCode", "lastFailureCode", "lastFailureAt", "lastFailureAttempt"]

    key_schema {
      attribute_name = "ownerHash"
      key_type       = "HASH"
    }

    key_schema {
      attribute_name = "createdAt"
      key_type       = "RANGE"
    }
  }

  ttl {
    attribute_name = "expiresAt"
    enabled        = true
  }
}

resource "aws_sqs_queue" "dead" {
  name                      = "${var.deployment}-dead"
  fifo_queue                = false
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 345600
  max_message_size          = 1024
}

resource "aws_sqs_queue" "work" {
  name                       = "${var.deployment}-work"
  fifo_queue                 = false
  sqs_managed_sse_enabled    = true
  visibility_timeout_seconds = local.visibility_seconds
  message_retention_seconds  = 86400
  receive_wait_time_seconds  = 20
  max_message_size           = 1024

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dead.arn
    maxReceiveCount     = local.max_receives
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "jobs_only" {
  queue_url = aws_sqs_queue.dead.url
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.work.arn]
  })
}

resource "aws_s3_bucket" "artifacts" {
  bucket        = local.artifact_bucket_name
  force_destroy = false
}

resource "aws_s3_bucket_ownership_controls" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    id     = "expire-artifacts"
    status = "Enabled"
    filter {}
    expiration {
      days = 8
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

resource "aws_s3_bucket_policy" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "RequireCreateOnlyUploads"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = ["${aws_s3_bucket.artifacts.arn}/inputs/v1/*", "${aws_s3_bucket.artifacts.arn}/results/v1/*"]
        Condition = { StringNotEquals = { "s3:if-none-match" = "*" } }
      }
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.artifacts]
}
