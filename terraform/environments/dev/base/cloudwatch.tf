resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/cicd-thesis-dev"
  retention_in_days = 7
}
