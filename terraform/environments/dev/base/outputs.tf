output "vpc_id" {
  value = aws_vpc.dev.id
}

output "public_subnet_ids" {
  value = [for key in sort(keys(aws_subnet.public)) : aws_subnet.public[key].id]
}

output "alb_security_group_id" {
  value = aws_security_group.alb.id
}

output "task_security_group_id" {
  value = aws_security_group.task.id
}

output "ecr_repository_name" {
  value = aws_ecr_repository.app.name
}

output "log_group_name" {
  value = aws_cloudwatch_log_group.app.name
}

output "task_execution_role_name" {
  value = aws_iam_role.task_execution.name
}

output "cluster_name" {
  value = aws_ecs_cluster.dev.name
}

output "smoke_security_group_id" {
  value = aws_security_group.smoke.id
}

output "github_cd_role_arn" {
  value = aws_iam_role.github_cd.arn
}

output "smoke_gate_function_name" {
  value = aws_lambda_function.smoke_gate.function_name
}
