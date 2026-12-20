# agent.tf
# The alert queue, the agent's keys, its permissions, and 2 always-on tasks (worker + Slack listener).

variable "agent_image_tag" { type = string }
variable "sentry_org" { type = string }
variable "slack_channel_id" { type = string }
variable "anthropic_api_key" {
  type      = string
  sensitive = true
}
variable "sentry_auth_token" {
  type      = string
  sensitive = true
}
variable "slack_bot_token" {
  type      = string
  sensitive = true
}
variable "slack_app_token" {
  type      = string
  sensitive = true
}
variable "langsmith_api_key" {
  type      = string
  sensitive = true
}
variable "github_token" {                 # NEW: lets the Slack listener push the revert
  type      = string
  sensitive = true
}

# ---------- Queues ----------

# Alerts that failed 3 times end up here, instead of retrying forever.
resource "aws_sqs_queue" "alerts_dead" {
  name                      = "incident-triage-alerts-dead"
  message_retention_seconds = 1209600   # keep 14 days, so you can look at what failed
}

resource "aws_sqs_queue" "alerts" {
  name                       = "incident-triage-alerts"
  visibility_timeout_seconds = 900      # a message is hidden for 15 min while the worker handles it
  message_retention_seconds  = 86400    # an alert older than a day is useless

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.alerts_dead.arn
    maxReceiveCount     = 3
  })
}

# ---------- All the agent's keys in one secret (JSON) ----------

resource "aws_secretsmanager_secret" "agent_keys" {
  name                    = "incident-triage/agent-keys"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "agent_keys" {
  secret_id = aws_secretsmanager_secret.agent_keys.id
  secret_string = jsonencode({
    ANTHROPIC_API_KEY = var.anthropic_api_key
    SENTRY_AUTH_TOKEN = var.sentry_auth_token
    SLACK_BOT_TOKEN   = var.slack_bot_token
    SLACK_APP_TOKEN   = var.slack_app_token
    LANGSMITH_API_KEY = var.langsmith_api_key
    GITHUB_TOKEN      = var.github_token      # NEW
  })
}

# ECS (the execution role) may read this secret when starting the tasks.
resource "aws_iam_role_policy" "read_agent_secrets" {
  name = "read-agent-secrets"
  role = aws_iam_role.task_execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = [aws_secretsmanager_secret.agent_keys.arn]
    }]
  })
}

# ---------- What the agent's CODE may do in AWS (task role) ----------

resource "aws_iam_role" "agent_task" {
  name = "incident-triage-agent-task"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "agent_task" {
  name = "agent-permissions"
  role = aws_iam_role.agent_task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadAlerts"
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
        Resource = aws_sqs_queue.alerts.arn
      },
      {
        Sid      = "ReadShopLogs"
        Effect   = "Allow"
        Action   = ["logs:FilterLogEvents"]
        Resource = "${aws_cloudwatch_log_group.shop.arn}:*"
      },
      {
        Sid      = "ReadDeployHistory"
        Effect   = "Allow"
        Action   = ["ecs:ListTaskDefinitions", "ecs:DescribeTaskDefinition"]
        Resource = "*"   # these two don't support narrower resources
      },
      {
        Sid      = "ReadShopService"
        Effect   = "Allow"
        Action   = ["ecs:DescribeServices"]
        Resource = aws_ecs_service.shop.id
      },
      {
        Sid      = "FindShopAddress"                 # NEW: find the shop's IP for the health check
        Effect   = "Allow"
        Action   = ["ecs:ListTasks", "ecs:DescribeTasks", "ec2:DescribeNetworkInterfaces"]
        Resource = "*"   # these don't support narrower resources
      },
    ]
  })
}

# ---------- Logs ----------

resource "aws_cloudwatch_log_group" "agent" {
  name              = "/ecs/incident-triage/agent"
  retention_in_days = 7
}

# ---------- Settings both tasks share ----------

locals {
  agent_image = "${aws_ecr_repository.agent.repository_url}:${var.agent_image_tag}"

  agent_environment = [
    { name = "AWS_REGION", value = var.region },
    { name = "ALERT_QUEUE_URL", value = aws_sqs_queue.alerts.url },
    { name = "SENTRY_ORG", value = var.sentry_org },
    { name = "SENTRY_API_URL", value = "https://sentry.io/api/0" },
    { name = "SLACK_CHANNEL_ID", value = var.slack_channel_id },
    { name = "LANGSMITH_TRACING", value = "true" },
    { name = "LANGSMITH_PROJECT", value = "incident-triage-agent" },
    { name = "SNAPSHOTS_DIR", value = "/tmp/snapshots" },
  ]

  agent_secrets = [
    { name = "AGENT_DATABASE_URL", valueFrom = aws_secretsmanager_secret.agent_database_url.arn },
    { name = "ANTHROPIC_API_KEY", valueFrom = "${aws_secretsmanager_secret.agent_keys.arn}:ANTHROPIC_API_KEY::" },
    { name = "SENTRY_AUTH_TOKEN", valueFrom = "${aws_secretsmanager_secret.agent_keys.arn}:SENTRY_AUTH_TOKEN::" },
    { name = "SLACK_BOT_TOKEN", valueFrom = "${aws_secretsmanager_secret.agent_keys.arn}:SLACK_BOT_TOKEN::" },
    { name = "SLACK_APP_TOKEN", valueFrom = "${aws_secretsmanager_secret.agent_keys.arn}:SLACK_APP_TOKEN::" },
    { name = "LANGSMITH_API_KEY", valueFrom = "${aws_secretsmanager_secret.agent_keys.arn}:LANGSMITH_API_KEY::" },
  ]

  # NEW: only the Slack listener performs rollbacks, so only it gets these.
  rollback_environment = [
    { name = "ROLLBACK_MODE", value = "cloud" },
    { name = "REPO_PUSH_URL", value = "https://github.com/${var.github_owner}/${var.github_repo}.git" },
    { name = "ECS_CLUSTER", value = aws_ecs_cluster.main.name },
    { name = "ECS_SERVICE", value = aws_ecs_service.shop.name },
    { name = "GIT_AUTHOR_NAME", value = "Incident Triage Agent" },
    { name = "GIT_AUTHOR_EMAIL", value = "agent@incident-triage.invalid" },
    { name = "GIT_COMMITTER_NAME", value = "Incident Triage Agent" },
    { name = "GIT_COMMITTER_EMAIL", value = "agent@incident-triage.invalid" },
  ]

  rollback_secrets = [
    { name = "GITHUB_TOKEN", valueFrom = "${aws_secretsmanager_secret.agent_keys.arn}:GITHUB_TOKEN::" },
  ]
}

# ---------- Task 1: the worker ----------

resource "aws_ecs_task_definition" "worker" {
  family                   = "incident-triage-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "512"
  memory                   = "1024"
  execution_role_arn       = aws_iam_role.task_execution.arn   # ECS: pull image, read secrets
  task_role_arn            = aws_iam_role.agent_task.arn       # our code: queue, logs, deploys

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name        = "worker"
    image       = local.agent_image
    essential   = true
    command     = ["python", "worker.py"]
    environment = local.agent_environment
    secrets     = local.agent_secrets
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = aws_cloudwatch_log_group.agent.name
        "awslogs-region"        = var.region
        "awslogs-stream-prefix" = "worker"
      }
    }
  }])
}

resource "aws_ecs_service" "worker" {
  name            = "worker"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.worker.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.agent.id]
    assign_public_ip = true   # to reach Claude, Slack, Sentry, GitHub
  }
}

# ---------- Task 2: the Slack listener (also performs approved rollbacks) ----------

resource "aws_ecs_task_definition" "slack" {
  family                   = "incident-triage-slack"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.task_execution.arn
  task_role_arn            = aws_iam_role.agent_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name        = "slack"
    image       = local.agent_image
    essential   = true
    command     = ["python", "slack_app.py"]
    environment = concat(local.agent_environment, local.rollback_environment)   # NEW
    secrets     = concat(local.agent_secrets, local.rollback_secrets)           # NEW
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = aws_cloudwatch_log_group.agent.name
        "awslogs-region"        = var.region
        "awslogs-stream-prefix" = "slack"
      }
    }
  }])
}

resource "aws_ecs_service" "slack" {
  name            = "slack"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.slack.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.agent.id]
    assign_public_ip = true
  }
}

output "alert_queue_url" {
  value = aws_sqs_queue.alerts.url
}