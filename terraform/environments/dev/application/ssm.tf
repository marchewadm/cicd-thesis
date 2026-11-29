resource "aws_ssm_parameter" "bootstrap_task_definition" {
  name  = "/cicd-thesis/dev/bootstrap-task-definition-arn"
  type  = "String"
  value = aws_ecs_task_definition.bootstrap.arn
}
