resource "aws_lb" "app" {
  name               = "cicd-thesis-dev"
  internal           = false
  load_balancer_type = "application"
  security_groups = [
    data.terraform_remote_state.base.outputs.alb_security_group_id,
    data.terraform_remote_state.base.outputs.smoke_security_group_id,
  ]
  subnets                    = data.terraform_remote_state.base.outputs.public_subnet_ids
  drop_invalid_header_fields = true
}

resource "aws_lb_target_group" "app" {
  name                 = "cicd-thesis-dev"
  port                 = 8000
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = data.terraform_remote_state.base.outputs.vpc_id
  deregistration_delay = 30

  health_check {
    enabled             = true
    path                = "/health"
    protocol            = "HTTP"
    port                = "traffic-port"
    matcher             = "200"
    interval            = 30
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 2
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.app.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app.arn
  }
}
