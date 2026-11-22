provider "aws" {
  region = "eu-north-1"

  default_tags {
    tags = {
      Project     = "cicd-thesis"
      Environment = "dev"
      ManagedBy   = "Terraform"
    }
  }
}
