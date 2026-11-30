variable "prefix" {
  description = "Name prefix of every resource, for example <project>-<env>. AWS_TOOLS_NAME_PREFIX in the instance file."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,40}$", var.prefix))
    error_message = "Lower-case letters, digits and hyphens."
  }
}

variable "collector_source_cidrs" {
  description = "The server's public addresses as /32: the collector's key works from these only."
  type        = list(string)
  validation {
    condition     = length(var.collector_source_cidrs) > 0 && alltrue([for c in var.collector_source_cidrs : can(cidrhost(c, 0)) && endswith(c, "/32") && !strcontains(c, ":")])
    error_message = "Pin the collector to the server's addresses, each an IPv4 /32: a leaked key must not work from anywhere else."
  }
}

variable "budget_names" {
  description = "Budgets the collector may read, by name. AWS_TOOLS_BUDGETS in the instance file."
  type        = list(string)
  default     = []
}

variable "alarm_email" {
  description = "Optional owner address on the alarm topic. AWS sends a confirmation mail that must be clicked."
  type        = string
  default     = ""
}

variable "enable_security_posture" {
  description = "Create the AWS posture scan's identity (ENABLE_SECURITY with SECURITY_POSTURE=yes): a read-only role and the one IAM user that may assume it. Nothing else changes."
  type        = bool
  default     = false
}
