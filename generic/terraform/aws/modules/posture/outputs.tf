output "role_arn" {
  description = "POSTURE_ROLE_ARN in the instance file."
  value       = aws_iam_role.this.arn
}

output "user_name" {
  description = "Make its one access key with generic/bootstrap/posture-key.sh."
  value       = aws_iam_user.runner.name
}

output "user_arn" {
  value = aws_iam_user.runner.arn
}

output "policies" {
  description = "Every policy document of the identity, for tests."
  value = {
    trust              = aws_iam_role.this.assume_role_policy
    user               = aws_iam_user_policy.runner.policy
    never              = aws_iam_role_policy.never.policy
    managed_attachment = [aws_iam_role_policy_attachment.security_audit.policy_arn, aws_iam_role_policy_attachment.view_only.policy_arn]
  }
}
