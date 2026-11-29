data "archive_file" "smoke_rules" {
  type        = "zip"
  source_file = "${path.module}/lambda/smoke_rules.py"
  output_path = "${path.module}/.terraform/smoke_rules.zip"
}

data "aws_iam_policy_document" "smoke_gate_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "smoke_gate" {
  name               = "cicd-thesis-dev-smoke-gate"
  assume_role_policy = data.aws_iam_policy_document.smoke_gate_trust.json
}

resource "aws_iam_role" "smoke_cleanup" {
  name               = "cicd-thesis-dev-smoke-cleanup"
  assume_role_policy = data.aws_iam_policy_document.smoke_gate_trust.json
}

resource "aws_cloudwatch_log_group" "smoke_gate" {
  name              = "/aws/lambda/cicd-thesis-dev-smoke-gate"
  retention_in_days = 3
}

resource "aws_cloudwatch_log_group" "smoke_cleanup" {
  name              = "/aws/lambda/cicd-thesis-dev-smoke-cleanup"
  retention_in_days = 3
}

data "aws_iam_policy_document" "smoke_gate" {
  statement {
    sid       = "DescribeRulesRequiresWildcard"
    actions   = ["ec2:DescribeSecurityGroupRules"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid       = "AuthorizeOnlySmokeGroup"
    actions   = ["ec2:AuthorizeSecurityGroupIngress"]
    resources = [local.smoke_security_group_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.smoke_gate.arn}:log-stream:*"]
  }
}

data "aws_iam_policy_document" "smoke_cleanup" {
  statement {
    sid       = "DescribeRulesRequiresWildcard"
    actions   = ["ec2:DescribeSecurityGroupRules"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid       = "RevokeOnlySmokeGroup"
    actions   = ["ec2:RevokeSecurityGroupIngress"]
    resources = [local.smoke_security_group_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.smoke_cleanup.arn}:log-stream:*"]
  }
}

resource "aws_iam_role_policy" "smoke_gate" {
  name   = "cicd-thesis-dev-smoke-gate"
  role   = aws_iam_role.smoke_gate.id
  policy = data.aws_iam_policy_document.smoke_gate.json
}

resource "aws_iam_role_policy" "smoke_cleanup" {
  name   = "cicd-thesis-dev-smoke-cleanup"
  role   = aws_iam_role.smoke_cleanup.id
  policy = data.aws_iam_policy_document.smoke_cleanup.json
}

resource "aws_lambda_function" "smoke_gate" {
  function_name    = "cicd-thesis-dev-smoke-gate"
  role             = aws_iam_role.smoke_gate.arn
  runtime          = "python3.12"
  handler          = "smoke_rules.smoke_gate_handler"
  filename         = data.archive_file.smoke_rules.output_path
  source_code_hash = data.archive_file.smoke_rules.output_base64sha256
  timeout          = 30

  environment {
    variables = {
      SMOKE_SECURITY_GROUP_ID = aws_security_group.smoke.id
    }
  }

  depends_on = [aws_iam_role_policy.smoke_gate, aws_cloudwatch_log_group.smoke_gate]
}

resource "aws_lambda_function" "smoke_cleanup" {
  function_name    = "cicd-thesis-dev-smoke-cleanup"
  role             = aws_iam_role.smoke_cleanup.arn
  runtime          = "python3.12"
  handler          = "smoke_rules.smoke_cleanup_handler"
  filename         = data.archive_file.smoke_rules.output_path
  source_code_hash = data.archive_file.smoke_rules.output_base64sha256
  timeout          = 30

  environment {
    variables = {
      SMOKE_SECURITY_GROUP_ID = aws_security_group.smoke.id
    }
  }

  depends_on = [aws_iam_role_policy.smoke_cleanup, aws_cloudwatch_log_group.smoke_cleanup]
}

data "aws_iam_policy_document" "smoke_scheduler_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "smoke_scheduler" {
  name               = "cicd-thesis-dev-smoke-scheduler"
  assume_role_policy = data.aws_iam_policy_document.smoke_scheduler_trust.json
}

data "aws_iam_policy_document" "smoke_scheduler" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.smoke_cleanup.arn]
  }
}

resource "aws_iam_role_policy" "smoke_scheduler" {
  name   = "cicd-thesis-dev-smoke-scheduler"
  role   = aws_iam_role.smoke_scheduler.id
  policy = data.aws_iam_policy_document.smoke_scheduler.json
}

resource "aws_scheduler_schedule" "smoke_cleanup" {
  name                = "cicd-thesis-dev-smoke-cleanup"
  schedule_expression = "rate(5 minutes)"
  state               = "ENABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.smoke_cleanup.arn
    role_arn = aws_iam_role.smoke_scheduler.arn

    retry_policy {
      maximum_retry_attempts       = 2
      maximum_event_age_in_seconds = 300
    }
  }

  depends_on = [aws_iam_role_policy.smoke_scheduler]
}
