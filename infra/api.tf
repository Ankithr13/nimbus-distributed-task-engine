locals {
  api_routes = var.enable_api_ingress ? {
    Submit     = { method = "POST", path = "/v1/jobs", invoke_path = "/v1/jobs", scope = "jobs:write" }
    Status     = { method = "GET", path = "/v1/jobs/{jobId}", invoke_path = "/v1/jobs/*", scope = "jobs:read" }
    Result     = { method = "GET", path = "/v1/jobs/{jobId}/result", invoke_path = "/v1/jobs/*/result", scope = "jobs:read" }
    History    = { method = "GET", path = "/v1/jobs", invoke_path = "/v1/jobs", scope = "jobs:read" }
    Monitoring = { method = "GET", path = "/v1/monitoring", invoke_path = "/v1/monitoring", scope = "jobs:monitor" }
  } : {}
}

resource "aws_apigatewayv2_api" "jobs" {
  name          = var.deployment
  protocol_type = "HTTP"

  dynamic "cors_configuration" {
    for_each = length(var.dashboard_origins) > 0 ? [var.dashboard_origins] : []

    content {
      allow_origins = cors_configuration.value
      allow_methods = ["GET", "POST", "OPTIONS"]
      allow_headers = ["authorization", "content-type", "idempotency-key"]
      max_age       = 300
    }
  }
}

resource "aws_apigatewayv2_authorizer" "jwt" {
  api_id           = aws_apigatewayv2_api.jobs.id
  name             = "nimbus-jwt"
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]
  jwt_configuration {
    issuer   = var.jwt_issuer
    audience = [var.jwt_audience]
  }
}

resource "aws_apigatewayv2_integration" "lambda" {
  api_id                 = aws_apigatewayv2_api.jobs.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.component["api"].invoke_arn
  integration_method     = "POST"
  payload_format_version = "2.0"
  timeout_milliseconds   = 16000
}

resource "aws_apigatewayv2_route" "jobs" {
  for_each = local.api_routes

  api_id               = aws_apigatewayv2_api.jobs.id
  route_key            = "${each.value.method} ${each.value.path}"
  target               = "integrations/${aws_apigatewayv2_integration.lambda.id}"
  authorization_type   = "JWT"
  authorizer_id        = aws_apigatewayv2_authorizer.jwt.id
  authorization_scopes = [each.value.scope]
}

resource "aws_apigatewayv2_stage" "jobs" {
  api_id      = aws_apigatewayv2_api.jobs.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_burst_limit = 10
    throttling_rate_limit  = 5
  }

  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.api.arn
    format = jsonencode({
      requestId = "$context.requestId"
      route     = "$context.routeKey"
      status    = "$context.status"
      duration  = "$context.responseLatency"
    })
  }
}

resource "aws_lambda_permission" "gateway" {
  for_each = local.api_routes

  statement_id   = "AllowNimbusGateway${each.key}"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.component["api"].function_name
  principal      = "apigateway.amazonaws.com"
  source_account = var.expected_account_id
  source_arn     = "${aws_apigatewayv2_api.jobs.execution_arn}/${aws_apigatewayv2_stage.jobs.name}/${each.value.method}${each.value.invoke_path}"
}
