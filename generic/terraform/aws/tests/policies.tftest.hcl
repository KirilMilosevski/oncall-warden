# terraform test: a mocked AWS provider, so these run in CI with no account and no credentials.
mock_provider "aws" {
  override_during = plan
  mock_data "aws_caller_identity" {
    defaults = { account_id = "000000000000" }
  }
  mock_resource "aws_sqs_queue" {
    defaults = { arn = "arn:aws:sqs:eu-central-1:000000000000:example" }
  }
  mock_resource "aws_iam_user" {
    defaults = { arn = "arn:aws:iam::000000000000:user/hermes-posture/example-dev-hermes-posture-runner" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::000000000000:role/hermes-posture/example-dev-hermes-posture" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:eu-central-1:000000000000:example-alarms" }
  }
}

variables {
  prefix                 = "example-dev"
  collector_source_cidrs = ["192.0.2.10/32"]
  budget_names           = ["example-dev-monthly"]
}

run "collector_is_pinned_and_read_only" {
  command = plan
  assert {
    condition     = jsonencode(one([for s in local.collector_statements : s if s.Sid == "DenyOutsideServer"]).Condition.NotIpAddress["aws:SourceIp"]) == jsonencode(["192.0.2.10/32"])
    error_message = "the collector's key must only work from the server's address"
  }
  assert {
    condition     = alltrue([for s in local.collector_statements : s.Effect == "Deny" || alltrue([for a in flatten([s.Action]) : !strcontains(a, "*")])])
    error_message = "no Allow statement may grant a wildcard action"
  }
  assert {
    condition     = contains(one([for s in local.collector_statements : s if s.Sid == "NeverThese"]).Action, "cloudwatch:GetMetricData")
    error_message = "GetMetricData stays denied (its cost and its data)"
  }
  assert {
    condition     = jsonencode(one([for s in local.collector_statements : s if s.Sid == "NamedBudgetsOnly"]).Resource) == jsonencode(["arn:aws:budgets::000000000000:budget/example-dev-monthly"])
    error_message = "budgets are readable by name only"
  }
}

run "queue_redrives_to_the_dlq" {
  command = plan
  assert {
    condition     = jsondecode(aws_sqs_queue.alarms.redrive_policy).maxReceiveCount == 20
    error_message = "20 receives, then the DLQ"
  }
  assert {
    condition     = aws_sqs_queue.alarms.sqs_managed_sse_enabled && aws_sqs_queue.dlq.sqs_managed_sse_enabled
    error_message = "both queues are encrypted"
  }
  assert {
    condition     = length(aws_sns_topic_subscription.email) == 0
    error_message = "no email subscription without an address"
  }
}

run "no_budgets_no_budget_statement" {
  command = plan
  variables {
    budget_names = []
  }
  assert {
    condition     = length([for s in local.collector_statements : s if s.Sid == "NamedBudgetsOnly"]) == 0
    error_message = "no budgets, no budget right"
  }
}

run "an_unpinned_collector_is_refused" {
  command = plan
  variables {
    collector_source_cidrs = []
  }
  expect_failures = [var.collector_source_cidrs]
}

run "a_wide_pin_is_refused" {
  command = plan
  variables {
    collector_source_cidrs = ["0.0.0.0/0"]
  }
  expect_failures = [var.collector_source_cidrs]
}

run "posture_identity_is_off_by_default" {
  command = plan
  assert {
    condition     = length(module.posture) == 0
    error_message = "the posture role and user exist only when enable_security_posture is true"
  }
}

# The identity's policies are asserted once, in generic/terraform/aws-posture/tests, on the same module.
run "posture_identity_comes_from_the_shared_module" {
  command = plan
  variables {
    enable_security_posture = true
  }
  assert {
    condition     = length(module.posture) == 1 && jsonencode(jsondecode(module.posture[0].policies.trust).Statement[0].Condition.IpAddress["aws:SourceIp"]) == jsonencode(["192.0.2.10/32"])
    error_message = "the alarm-path module pins the posture role to the server's address through the shared module"
  }
}
