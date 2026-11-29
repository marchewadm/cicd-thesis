resource "aws_security_group" "smoke" {
  name        = "cicd-thesis-dev-smoke"
  description = "Temporary HTTP access to the ALB for deployment verification"
  vpc_id      = aws_vpc.dev.id

  tags = {
    Name = "cicd-thesis-dev-smoke"
  }
}
