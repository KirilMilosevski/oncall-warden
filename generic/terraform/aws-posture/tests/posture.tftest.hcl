# terraform test: a mocked AWS provider, so these run in CI with no account and no credentials.
mock_provider "aws" {
  override_during = plan
  mock_resource "aws_iam_user" {
    defaults = { arn = "arn:aws:iam::000000000000:user/hermes-posture/example-dev-hermes-posture-runner" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::000000000000:role/hermes-posture/example-dev-hermes-posture" }
  }
}

variables {
  prefix       = "example-dev"
  source_cidrs = ["192.0.2.10/32"]
}

run "role_is_read_only_and_pinned" {
  command = plan
  assert {
    condition     = jsondecode(module.posture.policies.trust).Statement[0].Principal.AWS == "arn:aws:iam::000000000000:user/hermes-posture/example-dev-hermes-posture-runner"
    error_message = "only the posture runner user may assume the role"
  }
  assert {
    condition     = jsonencode(jsondecode(module.posture.policies.trust).Statement[0].Condition.IpAddress["aws:SourceIp"]) == jsonencode(["192.0.2.10/32"])
    error_message = "the role can be assumed from the server's address only"
  }
  assert {
    condition     = toset(module.posture.policies.managed_attachment) == toset(["arn:aws:iam::aws:policy/SecurityAudit", "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"])
    error_message = "the role holds exactly Prowler's read-only pair"
  }
  assert {
    condition     = length([for s in jsondecode(module.posture.policies.user).Statement : s if s.Effect == "Allow"]) == 1 && one([for s in jsondecode(module.posture.policies.user).Statement : s if s.Effect == "Allow"]).Action == "sts:AssumeRole"
    error_message = "the user may do one thing: assume the role"
  }
  assert {
    condition     = contains(jsondecode(module.posture.policies.never).Statement[0].Action, "secretsmanager:GetSecretValue")
    error_message = "secret values stay denied"
  }
  assert {
    condition     = jsonencode(jsondecode(module.posture.policies.never).Statement[1].Condition.NotIpAddress["aws:SourceIp"]) == jsonencode(["192.0.2.10/32"]) && jsondecode(module.posture.policies.never).Statement[1].Effect == "Deny"
    error_message = "the role's own session is refused outside the server's address"
  }
}

run "the_user_is_denied_outside_the_server" {
  command = plan
  assert {
    condition     = jsonencode(one([for s in jsondecode(module.posture.policies.user).Statement : s if s.Sid == "DenyOutsideServer"]).Condition.NotIpAddress["aws:SourceIp"]) == jsonencode(["192.0.2.10/32"])
    error_message = "the user's key works from the server's address only"
  }
}
