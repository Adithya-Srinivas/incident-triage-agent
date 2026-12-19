# main.tf
# Tells Terraform which cloud and region to use.

terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"   # any 6.x, never a surprise jump to 7
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"   # generates the database password
    }
  }
}

variable "region" {
  description = "AWS region for everything"
  type        = string
  default     = "ap-southeast-2"   # Sydney
}

provider "aws" {
  region = var.region

  # Every resource gets this tag, so you can find (and cost) the whole project in the console.
  default_tags {
    tags = {
      Project = "incident-triage-agent"
    }
  }
}