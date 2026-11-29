terraform {
  required_version = ">= 1.17.1, < 1.18.0"

  required_providers {
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.73.0"
    }
  }
}
