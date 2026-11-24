resource "aws_security_group" "alb" {
  name        = "cicd-thesis-dev-alb"
  description = "Public HTTP to ALB"
  vpc_id      = aws_vpc.dev.id

  tags = {
    Name = "cicd-thesis-dev-alb"
  }
}

resource "aws_security_group" "task" {
  name        = "cicd-thesis-dev-task"
  description = "ALB traffic to the ECS task"
  vpc_id      = aws_vpc.dev.id

  tags = {
    Name = "cicd-thesis-dev-task"
  }
}

resource "aws_vpc_security_group_ingress_rule" "alb_http" {
  for_each = toset(var.alb_allowed_cidrs)

  security_group_id = aws_security_group.alb.id
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}

resource "aws_vpc_security_group_egress_rule" "alb_to_task" {
  security_group_id            = aws_security_group.alb.id
  referenced_security_group_id = aws_security_group.task.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

resource "aws_vpc_security_group_ingress_rule" "task_from_alb" {
  security_group_id            = aws_security_group.task.id
  referenced_security_group_id = aws_security_group.alb.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

resource "aws_vpc_security_group_egress_rule" "task_https" {
  security_group_id = aws_security_group.task.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}
