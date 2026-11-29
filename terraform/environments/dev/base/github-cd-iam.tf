resource "aws_iam_role" "github_cd" {
  name               = "cicd-thesis-dev-github-cd"
  assume_role_policy = data.aws_iam_policy_document.github_cd_trust.json
}

locals {
  smoke_security_group_arn = "arn:aws:ec2:eu-north-1:${data.aws_caller_identity.current.account_id}:security-group/${aws_security_group.smoke.id}"
  task_definition_arn      = "arn:aws:ecs:eu-north-1:${data.aws_caller_identity.current.account_id}:task-definition/cicd-thesis-dev:*"
  service_arn              = "arn:aws:ecs:eu-north-1:${data.aws_caller_identity.current.account_id}:service/${aws_ecs_cluster.dev.name}/cicd-thesis-dev"
  task_arn                 = "arn:aws:ecs:eu-north-1:${data.aws_caller_identity.current.account_id}:task/${aws_ecs_cluster.dev.name}/*"
}

data "aws_iam_policy_document" "github_cd" {
  statement {
    sid       = "EcrAuthorizationTokenRequiresWildcard"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid = "PublishAndInspectApplicationImage"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:InitiateLayerUpload",
      "ecr:UploadLayerPart",
      "ecr:CompleteLayerUpload",
      "ecr:PutImage",
      "ecr:BatchGetImage",
      "ecr:DescribeImages",
    ]
    resources = [aws_ecr_repository.app.arn]
  }

  statement {
    sid       = "RegisterApplicationTaskDefinition"
    actions   = ["ecs:RegisterTaskDefinition"]
    resources = [local.task_definition_arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "ecs:compute-compatibility"
      values   = ["FARGATE"]
    }

    condition {
      test     = "Null"
      variable = "ecs:compute-compatibility"
      values   = ["false"]
    }

    condition {
      test     = "StringEqualsIfExists"
      variable = "ecs:privileged"
      values   = ["false"]
    }

    condition {
      test     = "NumericEquals"
      variable = "ecs:task-cpu"
      values   = ["256"]
    }

    condition {
      test     = "NumericEquals"
      variable = "ecs:task-memory"
      values   = ["512"]
    }
  }

  statement {
    sid       = "UpdateApplicationService"
    actions   = ["ecs:UpdateService"]
    resources = [local.service_arn]

    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = [aws_ecs_cluster.dev.arn]
    }

    condition {
      test     = "ArnLike"
      variable = "ecs:task-definition"
      values   = [local.task_definition_arn]
    }
  }

  statement {
    sid       = "DescribeApplicationService"
    actions   = ["ecs:DescribeServices"]
    resources = [local.service_arn]
  }

  statement {
    sid       = "DescribeApplicationTasks"
    actions   = ["ecs:DescribeTasks"]
    resources = [local.task_arn]

    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = [aws_ecs_cluster.dev.arn]
    }
  }

  statement {
    sid       = "DescribeTaskDefinitionRequiresWildcard"
    actions   = ["ecs:DescribeTaskDefinition"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid       = "ListClusterTasksRequiresWildcard"
    actions   = ["ecs:ListTasks"]
    resources = ["*"]

    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = [aws_ecs_cluster.dev.arn]
    }
  }

  statement {
    sid       = "PassOnlyTaskExecutionRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.task_execution.arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ecs-tasks.amazonaws.com"]
    }
  }

  statement {
    sid       = "ReadBootstrapTaskDefinitionParameter"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:eu-north-1:${data.aws_caller_identity.current.account_id}:parameter/cicd-thesis/dev/bootstrap-task-definition-arn"]
  }

  statement {
    sid       = "InvokeSmokeGate"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.smoke_gate.arn]
  }

  statement {
    sid       = "DescribeSmokeRulesRequiresWildcard"
    actions   = ["ec2:DescribeSecurityGroupRules"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid       = "RevokeOnlySmokeIngress"
    actions   = ["ec2:RevokeSecurityGroupIngress"]
    resources = [local.smoke_security_group_arn]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }

  statement {
    sid = "DescribeDeploymentTargetsRequiresWildcard"
    actions = [
      "elasticloadbalancing:DescribeLoadBalancers",
      "elasticloadbalancing:DescribeTargetGroups",
      "elasticloadbalancing:DescribeTargetHealth",
    ]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["eu-north-1"]
    }
  }
}

resource "aws_iam_role_policy" "github_cd" {
  name   = "cicd-thesis-dev-github-cd"
  role   = aws_iam_role.github_cd.id
  policy = data.aws_iam_policy_document.github_cd.json
}
