# webhook.tf
# A web address Sentry can call. API Gateway puts each request straight into the alert queue.

# A long random piece for the URL, so only Sentry knows the full address.
resource "random_password" "webhook_path" {
  length  = 24
  special = false
}

# ---------- Permission for API Gateway to put messages in the queue ----------

resource "aws_iam_role" "api_to_sqs" {
  name = "incident-triage-api-to-sqs"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "apigateway.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "api_to_sqs" {
  name = "send-to-alert-queue"
  role = aws_iam_role.api_to_sqs.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "sqs:SendMessage"
      Resource = aws_sqs_queue.alerts.arn   # only this queue
    }]
  })
}

# ---------- The API ----------

resource "aws_apigatewayv2_api" "webhook" {
  name          = "incident-triage-webhook"
  protocol_type = "HTTP"
}

# "When a request arrives, send its body to SQS" (no code needed).
resource "aws_apigatewayv2_integration" "to_sqs" {
  api_id              = aws_apigatewayv2_api.webhook.id
  integration_type    = "AWS_PROXY"
  integration_subtype = "SQS-SendMessage"
  credentials_arn     = aws_iam_role.api_to_sqs.arn

  request_parameters = {
    QueueUrl    = aws_sqs_queue.alerts.url
    MessageBody = "$request.body"   # the whole JSON Sentry sends becomes the message
  }
}

# Only this exact path accepts requests. Anything else gets "Not Found".
resource "aws_apigatewayv2_route" "sentry" {
  api_id    = aws_apigatewayv2_api.webhook.id
  route_key = "POST /sentry/${random_password.webhook_path.result}"
  target    = "integrations/${aws_apigatewayv2_integration.to_sqs.id}"
}

# Publish it, with a rate limit so nobody can flood the queue.
resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.webhook.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_rate_limit  = 2   # requests per second, on average
    throttling_burst_limit = 5   # short bursts allowed
  }
}

# Marked sensitive: it contains the secret path. Show it with "terraform output -raw sentry_webhook_url".
output "sentry_webhook_url" {
  value     = "${aws_apigatewayv2_api.webhook.api_endpoint}/sentry/${random_password.webhook_path.result}"
  sensitive = true
}