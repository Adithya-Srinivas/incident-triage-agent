# shop.tf
# Runs the shop (FastAPI + Redis) on ECS Fargate.

variable "shop_image_tag" {
  description = "Which shop image to run (the commit ID we pushed to ECR)"
  type        = string
}

variable "sentry_dsn" {
  type      = string
  sensitive = true   # never printed in plan/apply output
}

variable "admin_token" {
  type      = string
  sensitive = true
}

# ---------- 2 more secrets for the shop ----------

resource "aws_secretsmanager_secret" "sentry_dsn" {
  name                    = "incident-triage/sentry-dsn"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "sentry_dsn" {
  secret_id     = aws_secretsmanager_secret.sentry_dsn.id
  secret_string = var.sentry_dsn
}

resource "aws_secretsmanager_secret" "admin_token" {
  name                    = "incident-triage/admin-token"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "admin_token" {
  secret_id     = aws_secretsmanager_secret.admin_token.id
  secret_string = var.admin_token
}

# ---------- Cluster and logs ----------

resource "aws_ecs_cluster" "main" {
  name = "incident-triage"
}

resource "aws_cloudwatch_log_group" "shop" {
  name              = "/ecs/incident-triage/shop"
  retention_in_days = 7   # old logs are deleted, so they don't add to the bill
}

# ---------- Permission for ECS to start the task ----------
# ECS needs a role to pull the image, read the secrets and write logs.

resource "aws_iam_role" "task_execution" {
  name = "incident-triage-task-execution"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# AWS's standard permissions: pull from ECR, write to CloudWatch Logs.
resource "aws_iam_role_policy_attachment" "task_execution" {
  role       = aws_iam_role.task_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Plus: read ONLY our secrets, nothing else.
resource "aws_iam_role_policy" "read_secrets" {
  name = "read-incident-triage-secrets"
  role = aws_iam_role.task_execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = "secretsmanager:GetSecretValue"
      Resource = [
        aws_secretsmanager_secret.shop_database_url.arn,
        aws_secretsmanager_secret.agent_database_url.arn,
        aws_secretsmanager_secret.sentry_dsn.arn,
        aws_secretsmanager_secret.admin_token.arn,
      ]
    }]
  })
}

# ---------- The task: which containers run together ----------

resource "aws_ecs_task_definition" "shop" {
  family                   = "incident-triage-shop"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"   # the task gets its own network address
  cpu                      = "512"      # half a CPU
  memory                   = "1024"     # 1 GB, shared by both containers
  execution_role_arn       = aws_iam_role.task_execution.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"  # matches the image built on your PC
  }

  container_definitions = jsonencode([
    {
      name      = "shop"
      image     = "${aws_ecr_repository.shop.repository_url}:${var.shop_image_tag}"
      essential = true
      portMappings = [{ containerPort = 8000, protocol = "tcp" }]

      # Plain settings
      environment = [
        { name = "REDIS_URL", value = "redis://localhost:6379/0" }
      ]

      # Secret settings: ECS reads them from Secrets Manager when the task starts
      secrets = [
        { name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.shop_database_url.arn },
        { name = "SENTRY_DSN", valueFrom = aws_secretsmanager_secret.sentry_dsn.arn },
        { name = "ADMIN_TOKEN", valueFrom = aws_secretsmanager_secret.admin_token.arn },
      ]

      # Start Redis first
      dependsOn = [{ containerName = "redis", condition = "START" }]

      # Everything the shop prints goes to CloudWatch Logs
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.shop.name
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "shop"
        }
      }
    },
    {
      name      = "redis"
      image     = "public.ecr.aws/docker/library/redis:7-alpine"
      essential = true
    }
  ])
}

# ---------- The service: keep 1 copy running ----------

resource "aws_ecs_service" "shop" {
  name            = "shop"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.shop.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.shop.id]
    assign_public_ip = true
  }

  # From now on, GitHub Actions decides which version runs.
  # Without this, the next "terraform apply" would roll the shop back to the old version.
  lifecycle {
    ignore_changes = [task_definition]
  }
}