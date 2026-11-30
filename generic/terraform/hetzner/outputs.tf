output "ipv4" {
  description = "The HostName for the ssh alias until SSH moves to Tailscale."
  value       = hcloud_server.this.ipv4_address
}

output "server_id" {
  value = hcloud_server.this.id
}
