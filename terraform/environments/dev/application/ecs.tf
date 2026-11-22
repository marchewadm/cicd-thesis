resource "aws_ecs_task_definition" "bootstrap" {
  family                   = "cicd-thesis-dev"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = data.aws_iam_role.task_execution.arn
  skip_destroy             = true
  track_latest             = false

  lifecycle {
    precondition {
      condition     = data.aws_ecr_image.bootstrap.id == var.bootstrap_image_digest
      error_message = "The initial image digest must match the immutable full-SHA tag in ECR."
    }
  }

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name      = "app"
    image     = "${data.aws_ecr_repository.app.repository_url}@${var.bootstrap_image_digest}"
    essential = true
    portMappings = [{
      containerPort = 8000
      protocol      = "tcp"
    }]
    environment = [
      { name = "APP_ENV", value = "dev" },
      { name = "GIT_SHA", value = var.bootstrap_git_sha },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = data.terraform_remote_state.base.outputs.log_group_name
        "awslogs-region"        = "eu-north-1"
        "awslogs-stream-prefix" = "app"
      }
    }
  }])
}

resource "aws_ecs_service" "app" {
  name                               = "cicd-thesis-dev"
  cluster                            = data.terraform_remote_state.base.outputs.cluster_name
  task_definition                    = aws_ecs_task_definition.bootstrap.arn
  launch_type                        = "FARGATE"
  desired_count                      = 1
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  health_check_grace_period_seconds  = 60
  wait_for_steady_state              = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = data.terraform_remote_state.base.outputs.public_subnet_ids
    security_groups  = [data.terraform_remote_state.base.outputs.task_security_group_id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.app.arn
    container_name   = "app"
    container_port   = 8000
  }

  lifecycle {
    prevent_destroy = true
    ignore_changes  = [task_definition]
  }

  depends_on = [aws_lb_listener.http]
}
