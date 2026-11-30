# The AWS posture scan's identity (docs/setup/25-security-bot.md), behind enable_security_posture. The resources live in
# modules/posture so the standalone root (generic/terraform/aws-posture) shares them. The moved blocks keep an applied
# account's state: moving into the module is a rename, not a destroy and create.
module "posture" {
  count        = var.enable_security_posture ? 1 : 0
  source       = "./modules/posture"
  prefix       = var.prefix
  source_cidrs = var.collector_source_cidrs
}

moved {
  from = aws_iam_user.posture_runner[0]
  to   = module.posture[0].aws_iam_user.runner
}
moved {
  from = aws_iam_role.posture[0]
  to   = module.posture[0].aws_iam_role.this
}
moved {
  from = aws_iam_user_policy.posture_runner[0]
  to   = module.posture[0].aws_iam_user_policy.runner
}
moved {
  from = aws_iam_role_policy_attachment.posture_security_audit[0]
  to   = module.posture[0].aws_iam_role_policy_attachment.security_audit
}
moved {
  from = aws_iam_role_policy_attachment.posture_view_only[0]
  to   = module.posture[0].aws_iam_role_policy_attachment.view_only
}
moved {
  from = aws_iam_role_policy.posture_never[0]
  to   = module.posture[0].aws_iam_role_policy.never
}
