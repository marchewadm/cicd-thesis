data "terraform_remote_state" "base" {
  backend = "s3"

  config = {
    bucket = var.state_bucket_name
    key    = "dev/base.tfstate"
    region = "eu-north-1"
  }
}

data "aws_ecr_repository" "app" {
  name = data.terraform_remote_state.base.outputs.ecr_repository_name
}

data "aws_ecr_image" "bootstrap" {
  repository_name = data.aws_ecr_repository.app.name
  image_tag       = var.bootstrap_git_sha
}

data "aws_iam_role" "task_execution" {
  name = data.terraform_remote_state.base.outputs.task_execution_role_name
}
