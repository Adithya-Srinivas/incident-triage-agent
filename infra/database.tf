# database.tf
# One small Postgres for the shop and the agent's checkpoints,
# plus the connection addresses stored in Secrets Manager.

# A long random password. No special characters, so it is safe inside a URL.
resource "random_password" "db" {
  length  = 32
  special = false
}

# Which subnets the database may live in (RDS needs at least two availability zones).
resource "aws_db_subnet_group" "main" {
  name       = "incident-triage"
  subnet_ids = data.aws_subnets.default.ids
}

resource "aws_db_instance" "main" {
  identifier     = "incident-triage"
  engine         = "postgres"
  engine_version = "17"              # major version; AWS picks the latest minor
  instance_class = "db.t4g.micro"    # smallest, cheapest

  allocated_storage = 20
  storage_type      = "gp3"

  db_name  = "shop"
  username = "shop"
  password = random_password.db.result

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.db.id]
  publicly_accessible    = false     # no internet address at all

  backup_retention_period = 1
  skip_final_snapshot     = true     # "terraform destroy" deletes it without a final backup
  deletion_protection     = false    # so the tear-down plan works
  apply_immediately       = true
}

# ---------- Connection addresses, stored as secrets ----------

locals {
  db_host = aws_db_instance.main.address
  db_auth = "shop:${random_password.db.result}@${aws_db_instance.main.address}:5432/shop"
}

# The shop uses SQLAlchemy with the psycopg driver.
resource "aws_secretsmanager_secret" "shop_database_url" {
  name                    = "incident-triage/shop-database-url"
  recovery_window_in_days = 0        # delete straight away on destroy, so the name can be reused
}

resource "aws_secretsmanager_secret_version" "shop_database_url" {
  secret_id     = aws_secretsmanager_secret.shop_database_url.id
  secret_string = "postgresql+psycopg://${local.db_auth}"
}

# The agent's checkpointer uses psycopg directly.
resource "aws_secretsmanager_secret" "agent_database_url" {
  name                    = "incident-triage/agent-database-url"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "agent_database_url" {
  secret_id     = aws_secretsmanager_secret.agent_database_url.id
  secret_string = "postgresql://${local.db_auth}"
}

output "db_host" {
  value = local.db_host
}