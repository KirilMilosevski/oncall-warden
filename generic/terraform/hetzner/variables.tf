variable "name" {
  description = "The server's name in Hetzner (not its hostname)."
  type        = string
}

variable "firewall_name" {
  type = string
}

variable "server_type" {
  type    = string
  default = "cx23"
}

variable "location" {
  type    = string
  default = "fsn1"
}

variable "image" {
  description = "Used only when the server is created; a running server keeps its disk."
  type        = string
  default     = "ubuntu-24.04"
}

variable "ssh_key_name" {
  type = string
}

variable "ssh_public_key_file" {
  description = "Path to the admin's public key on the Mac."
  type        = string
}

variable "ssh_allowed_cidrs" {
  description = "Sources allowed to reach port 22. Empty once SSH runs over Tailscale (01-hardening.md step 5)."
  type        = list(string)
  default     = []
}

variable "protect" {
  description = "Hetzner's delete and rebuild protection. false only for a throwaway drill server."
  type        = bool
  default     = true
}

variable "labels" {
  description = "Hetzner labels on all three resources. The CI drill sets role = ci-drill, which its cleanup selects on."
  type        = map(string)
  default     = {}
}

variable "cloud_init_admin" {
  description = "Create opsadmin with cloud-init on first boot. false gives root with the key only, as many providers do; bootstrap-all.sh then creates opsadmin itself."
  type        = bool
  default     = true
}
