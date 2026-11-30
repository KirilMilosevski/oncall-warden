output "queue_url" {
  description = "AWS_TOOLS_QUEUE_URL in the instance file."
  value       = aws_sqs_queue.alarms.id
}

output "topic_arn" {
  description = "Point other alarms and the ECS EventBridge rule here."
  value       = aws_sns_topic.alarms.arn
}

output "collector_user" {
  description = "Make its one access key with generic/bootstrap/aws-tools-key.sh."
  value       = aws_iam_user.collector.name
}

output "posture_role_arn" {
  description = "POSTURE_ROLE_ARN in the instance file (empty unless enable_security_posture is true)."
  value       = one(module.posture[*].role_arn)
}

output "posture_user" {
  description = "Make its one access key with generic/bootstrap/posture-key.sh (empty unless enable_security_posture is true)."
  value       = one(module.posture[*].user_name)
}
