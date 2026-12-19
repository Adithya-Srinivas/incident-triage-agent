# ecr.tf
# Private Docker image storage: one repository for the shop, one for the agent.

resource "aws_ecr_repository" "shop" {
  name         = "incident-triage/shop"
  force_delete = true   # lets "terraform destroy" delete it even if it still has images
}

resource "aws_ecr_repository" "agent" {
  name         = "incident-triage/agent"
  force_delete = true
}

# Keep only the newest 5 images in each, so old images don't slowly add to the bill.
resource "aws_ecr_lifecycle_policy" "keep_last_5" {
  for_each   = {
    shop  = aws_ecr_repository.shop.name
    agent = aws_ecr_repository.agent.name
  }
  repository = each.value

  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep only the last 5 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 5
      }
      action = { type = "expire" }
    }]
  })
}

# Print the addresses, so we can push images to them later.
output "shop_repository_url" {
  value = aws_ecr_repository.shop.repository_url
}

output "agent_repository_url" {
  value = aws_ecr_repository.agent.repository_url
}