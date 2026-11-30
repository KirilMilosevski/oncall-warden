# Plain jsonencode, not aws_iam_policy_document: the statements are then ordinary values that
# tests/policies.tftest.hcl checks with a mocked provider, without an AWS account.
locals {
  topic_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AlarmsFromThisAccount"
      Effect    = "Allow"
      Principal = { Service = ["cloudwatch.amazonaws.com", "events.amazonaws.com"] }
      Action    = "sns:Publish"
      Resource  = aws_sns_topic.alarms.arn
      Condition = { StringEquals = { "aws:SourceAccount" = local.account } }
    }]
  })

  queue_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "FromTheAlarmTopicOnly"
      Effect    = "Allow"
      Principal = { Service = "sns.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = aws_sqs_queue.alarms.arn
      Condition = { ArnEquals = { "aws:SourceArn" = aws_sns_topic.alarms.arn } }
    }]
  })

  # The bot's AWS identity: the calls generic/aws-tools makes and nothing else, from the server only.
  # generic/aws-tools/test_iam_policy.py fails when this list and the code's calls differ.
  collector_statements = concat(
    [
      {
        Sid    = "ReadWhatTheToolsRead"
        Effect = "Allow"
        Action = [
          "cloudwatch:DescribeAlarms", "cloudwatch:DescribeAlarmHistory", "cloudwatch:ListMetrics",
          "cloudwatch:GetMetricStatistics",
          "cloudwatch:ListDashboards", "cloudwatch:GetDashboard",
          "ecs:ListClusters", "ecs:ListServices", "ecs:DescribeServices",
          "autoscaling:DescribeScalingActivities",
          "logs:DescribeLogGroups",
        ]
        Resource = "*"
      },
      {
        Sid      = "SearchOwnLogs"
        Effect   = "Allow"
        Action   = "logs:FilterLogEvents"
        Resource = "arn:aws:logs:*:${local.account}:log-group:${local.log_groups}*"
      },
      {
        Sid      = "ReadTheAlarmQueue"
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = aws_sqs_queue.alarms.arn
      },
    ],
    length(var.budget_names) > 0 ? [{
      Sid      = "NamedBudgetsOnly"
      Effect   = "Allow"
      Action   = "budgets:ViewBudget"
      Resource = [for b in var.budget_names : "arn:aws:budgets::${local.account}:budget/${b}"]
    }] : [],
    [
      # Kept even if a broader policy is attached to the user later: metric data, costs, secrets, IAM.
      {
        Sid    = "NeverThese"
        Effect = "Deny"
        Action = [
          "cloudwatch:GetMetricData", "cloudwatch:GetMetricWidgetImage", "cloudwatch:GetInsightRuleReport",
          "logs:StartQuery", "logs:StartLiveTail", "ce:*", "secretsmanager:*", "ssm:GetParameter*",
          "kms:Decrypt", "iam:*",
        ]
        Resource = "*"
      },
      # A leaked key is useless anywhere but the server.
      {
        Sid       = "DenyOutsideServer"
        Effect    = "Deny"
        Action    = "*"
        Resource  = "*"
        Condition = { NotIpAddress = { "aws:SourceIp" = var.collector_source_cidrs } }
      },
    ],
  )
  collector_policy = jsonencode({ Version = "2012-10-17", Statement = local.collector_statements })
}
