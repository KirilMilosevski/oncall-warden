variable "prefix" {
  description = "Name prefix of every resource, for example <project>-<env>."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,40}$", var.prefix))
    error_message = "Lower-case letters, digits and hyphens."
  }
}

variable "source_cidrs" {
  description = "The server's public addresses as /32: the user's key and the role's sessions work from these only."
  type        = list(string)
  validation {
    condition     = length(var.source_cidrs) > 0 && alltrue([for c in var.source_cidrs : can(cidrhost(c, 0)) && endswith(c, "/32") && !strcontains(c, ":")])
    error_message = "Pin the posture identity to the server's addresses, each an IPv4 /32: a leaked key must not work from anywhere else."
  }
}
