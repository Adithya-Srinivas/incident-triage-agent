# github_deploy.tf
# Lets GitHub Actions (only this repo, only main) deploy the shop, without storing AWS keys.

variable "github_owner" { type = string }
variable "github_owner_id" { type = string }
variable "github_repo" { type = string }
variable "github_repo_id" { type = string }

# 1. Tell AWS to trust GitHub's identity service.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]   # the "audience" the official AWS action uses
}

# 2. The role GitHub Actions takes on while deploying.
resource "aws_iam_role" "github_deploy" {
  name = "incident-triage-github-deploy"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
        }
        # Only this repo's main branch. Both formats are listed:
        # the new one (with permanent IDs) and the classic one, in case GitHub sends that.
        StringLike = {
          "token.actions.githubusercontent.com:sub" = [
            "repo:${var.github_owner}@${var.github_owner_id}/${var.github_repo}@${var.github_repo_id}:ref:refs/heads/main",
            "repo:${var.github_owner}/${var.github_repo}:ref:refs/heads/main",
          ]
        }
      }
    }]
  })
}

# 3. What the role may do: deploy the shop, nothing else.
resource "aws_iam_role_policy" "github_deploy" {
  name = "deploy-shop"
  role = aws_iam_role.github_deploy.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "EcrLogin"
        Effect   = "Allow"
        Action   = "ecr:GetAuthorizationToken"   # AWS requires "*" for this one
        Resource = "*"
      },
      {
        Sid    = "PushShopImages"
        Effect = "Allow"
        Action = [
          "ecr:BatchCheckLayerAvailability",
          "ecr:InitiateLayerUpload",
          "ecr:UploadLayerPart",
          "ecr:CompleteLayerUpload",
          "ecr:PutImage",
          "ecr:BatchGetImage",
          "ecr:GetDownloadUrlForLayer",
        ]
        Resource = aws_ecr_repository.shop.arn
      },
      {
        Sid    = "NewTaskVersions"
        Effect = "Allow"
        Action = ["ecs:DescribeTaskDefinition", "ecs:RegisterTaskDefinition"]
        Resource = "*"   # these two ECS actions don't support narrower resources
      },
      {
        Sid      = "UpdateShopService"
        Effect   = "Allow"
        Action   = ["ecs:UpdateService", "ecs:DescribeServices"]
        Resource = aws_ecs_service.shop.id
      },
      {
        Sid      = "HandRoleToTask"
        Effect   = "Allow"
        Action   = "iam:PassRole"   # lets the new task version use the existing execution role
        Resource = aws_iam_role.task_execution.arn
      },
    ]
  })
}

output "github_deploy_role_arn" {
  value = aws_iam_role.github_deploy.arn
}