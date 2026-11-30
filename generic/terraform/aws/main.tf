data "aws_caller_identity" "this" {}

locals {
  account = data.aws_caller_identity.this.account_id
  # aws_tools.py reads /ecs/<prefix>/ log groups only.
  log_groups = "/ecs/${var.prefix}/"
}

# Alarms and ECS events publish here; the queue below feeds the server's alarm relay.
resource "aws_sns_topic" "alarms" {
  name = "${var.prefix}-alarms"
}

resource "aws_sns_topic_policy" "alarms" {
  arn    = aws_sns_topic.alarms.arn
  policy = local.topic_policy
}

resource "aws_sqs_queue" "dlq" {
  name                    = "${var.prefix}-hermes-alarms-dlq"
  sqs_managed_sse_enabled = true
}

resource "aws_sqs_queue" "alarms" {
  name                       = "${var.prefix}-hermes-alarms"
  visibility_timeout_seconds = 180
  sqs_managed_sse_enabled    = true
  # A message the relay cannot handle 20 times goes to the DLQ, which has its own alarm.
  redrive_policy = jsonencode({ deadLetterTargetArn = aws_sqs_queue.dlq.arn, maxReceiveCount = 20 })
}

resource "aws_sqs_queue_policy" "alarms" {
  queue_url = aws_sqs_queue.alarms.id
  policy    = local.queue_policy
}

resource "aws_sns_topic_subscription" "queue" {
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "sqs"
  endpoint  = aws_sqs_queue.alarms.arn
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alarm_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

# The relay itself can stop: these two page through the topic's email, not through the queue they watch.
resource "aws_cloudwatch_metric_alarm" "queue_age" {
  alarm_name          = "${var.prefix}-hermes-queue-age"
  alarm_description   = "An alarm waited over 15 minutes in the queue: the server's relay is not reading it."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.alarms.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 900
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "dlq" {
  alarm_name          = "${var.prefix}-hermes-dlq"
  alarm_description   = "A message reached the dead-letter queue: the relay failed on it 20 times."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

# The bot's AWS identity: read-only, the calls generic/aws-tools makes and nothing else, from the server only.
# Its access key is made outside Terraform (generic/bootstrap/aws-tools-key.sh), so the secret never sits in state.
resource "aws_iam_user" "collector" {
  name = "${var.prefix}-hermes-collector"
  path = "/hermes-collector/"
}

resource "aws_iam_user_policy" "collector" {
  name   = "read-only"
  user   = aws_iam_user.collector.name
  policy = local.collector_policy
}
