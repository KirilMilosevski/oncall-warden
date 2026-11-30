mock_provider "aws" {
  override_during = plan
}

variables {
  prefix = "example-dev"
}

run "a_wide_pin_is_refused" {
  command = plan
  variables {
    source_cidrs = ["0.0.0.0/0"]
  }
  expect_failures = [var.source_cidrs]
}

run "an_ipv6_pin_is_refused" {
  command = plan
  variables {
    source_cidrs = ["2001:db8::1/128"]
  }
  expect_failures = [var.source_cidrs]
}

run "an_empty_list_is_refused" {
  command = plan
  variables {
    source_cidrs = []
  }
  expect_failures = [var.source_cidrs]
}
