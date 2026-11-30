# Only the AWS posture scan's identity (docs/setup/25-security-bot.md): for an account whose alarm path and collector
# are managed by another Terraform project, so applying generic/terraform/aws would collide with them. Same resources as
# that module's enable_security_posture, from the one shared module. Its own state file, outside git.
variable "prefix" {
  description = "Name prefix of the identity's resources, for example <project>-<env>."
  type        = string
}

variable "source_cidrs" {
  description = "The server's public addresses as /32."
  type        = list(string)
}

module "posture" {
  source       = "../aws/modules/posture"
  prefix       = var.prefix
  source_cidrs = var.source_cidrs
}

output "posture_role_arn" {
  description = "POSTURE_ROLE_ARN in the instance file."
  value       = module.posture.role_arn
}

output "posture_user" {
  description = "Make its one access key with generic/bootstrap/posture-key.sh."
  value       = module.posture.user_name
}
