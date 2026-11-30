# The AWS posture scan's identity (the security bot's Prowler run, docs/setup/25-security-bot.md): a role that can only
# read configuration, and the one IAM user that may assume it, from the server's address only. The user's access key is
# made outside Terraform (generic/bootstrap/posture-key.sh), so its secret never sits in state. Used by the alarm-path
# module (generic/terraform/aws, behind enable_security_posture) and by the standalone root (generic/terraform/aws-posture).
locals {
  never = [
    # SecurityAudit and ViewOnlyAccess grant none of these; kept even if a broader policy is attached to the role later.
    "secretsmanager:GetSecretValue", "ssm:GetParameter*", "kms:Decrypt", "s3:GetObject", "s3:GetObjectVersion",
    "dynamodb:GetItem", "dynamodb:Query", "dynamodb:Scan", "sqs:ReceiveMessage", "iam:*Create*", "iam:*Delete*", "iam:*Put*", "iam:*Attach*",
  ]
}

resource "aws_iam_user" "runner" {
  name = "${var.prefix}-hermes-posture-runner"
  path = "/hermes-posture/"
}

resource "aws_iam_role" "this" {
  name                 = "${var.prefix}-hermes-posture"
  path                 = "/hermes-posture/"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OnlyThePostureUserFromTheServer"
      Effect    = "Allow"
      Principal = { AWS = aws_iam_user.runner.arn }
      Action    = "sts:AssumeRole"
      Condition = { IpAddress = { "aws:SourceIp" = var.source_cidrs } }
    }]
  })
}

resource "aws_iam_user_policy" "runner" {
  name = "assume-the-posture-role"
  user = aws_iam_user.runner.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "AssumeThePostureRoleOnly", Effect = "Allow", Action = "sts:AssumeRole", Resource = aws_iam_role.this.arn },
      { Sid = "DenyOutsideServer", Effect = "Deny", Action = "*", Resource = "*", Condition = { NotIpAddress = { "aws:SourceIp" = var.source_cidrs } } },
    ]
  })
}

# Prowler's documented read-only pair: configuration and metadata. Configuration can hold values, such as a
# function's environment variables, instance user data and task definitions.
resource "aws_iam_role_policy_attachment" "security_audit" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:aws:iam::aws:policy/SecurityAudit"
}

resource "aws_iam_role_policy_attachment" "view_only" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"
}

resource "aws_iam_role_policy" "never" {
  name = "never-these"
  role = aws_iam_role.this.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "NeverThese", Effect = "Deny", Action = local.never, Resource = "*" },
      # The session's credentials work from the server's address only, so a copy that leaves the server is useless.
      # Calls AWS makes on the role's behalf from its own addresses are not blocked.
      { Sid = "DenyOutsideServer", Effect = "Deny", Action = "*", Resource = "*",
      Condition = { NotIpAddress = { "aws:SourceIp" = var.source_cidrs }, BoolIfExists = { "aws:ViaAWSService" = "false" } } },
    ]
  })
}
