# network.tf
# Uses the account's default VPC, and creates the firewall rules (security groups).

variable "my_ip" {
  description = "Your home IP in CIDR form, like 203.0.113.45/32. Only this address can reach the shop."
  type        = string
}

# ---------- The default network every AWS account has ----------

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

# ---------- Firewall for the shop ----------

resource "aws_security_group" "shop" {
  name        = "incident-triage-shop"
  description = "Shop API: port 8000 from my IP and from the agent"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "shop_from_me" {
  security_group_id = aws_security_group.shop.id
  description       = "Me (browser, traffic.py)"
  cidr_ipv4         = var.my_ip
  ip_protocol       = "tcp"
  from_port         = 8000
  to_port           = 8000
}

resource "aws_vpc_security_group_ingress_rule" "shop_from_agent" {
  security_group_id            = aws_security_group.shop.id
  description                  = "Agent health check after a rollback"
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

# ---------- Firewall for the agent (worker + Slack listener) ----------

resource "aws_security_group" "agent" {
  name        = "incident-triage-agent"
  description = "Agent: no incoming traffic, only outgoing calls"
  vpc_id      = data.aws_vpc.default.id
}

# ---------- Firewall for the database ----------

resource "aws_security_group" "db" {
  name        = "incident-triage-db"
  description = "Postgres: only from the shop and the agent"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "db_from_shop" {
  security_group_id            = aws_security_group.db.id
  referenced_security_group_id = aws_security_group.shop.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_ingress_rule" "db_from_agent" {
  security_group_id            = aws_security_group.db.id
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

# ---------- Outgoing traffic: everything may call out (internet, AWS APIs) ----------

resource "aws_vpc_security_group_egress_rule" "all_out" {
  for_each          = {
    shop  = aws_security_group.shop.id
    agent = aws_security_group.agent.id
    db    = aws_security_group.db.id
  }
  security_group_id = each.value
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"   # all protocols
}

output "subnet_ids" {
  value = data.aws_subnets.default.ids
}