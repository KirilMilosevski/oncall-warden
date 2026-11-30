locals {
  # Type and key only: Hetzner drops the comment, and a different string replaces the key.
  public_key = join(" ", slice(split(" ", trimspace(file(pathexpand(var.ssh_public_key_file)))), 0, 2))
}

resource "hcloud_ssh_key" "admin" {
  name       = var.ssh_key_name
  public_key = local.public_key
  labels     = var.labels
}

resource "hcloud_firewall" "this" {
  name   = var.firewall_name
  labels = var.labels

  dynamic "rule" {
    for_each = length(var.ssh_allowed_cidrs) > 0 ? [1] : []
    content {
      direction  = "in"
      protocol   = "tcp"
      port       = "22"
      source_ips = var.ssh_allowed_cidrs
    }
  }
}

resource "hcloud_server" "this" {
  name         = var.name
  server_type  = var.server_type
  location     = var.location
  image        = var.image
  ssh_keys     = [hcloud_ssh_key.admin.id]
  firewall_ids = [hcloud_firewall.this.id]
  labels       = var.labels
  backups      = true
  # A resize changes CPU and RAM only, so it can be undone (docs/decisions.md).
  keep_disk = true

  delete_protection  = var.protect
  rebuild_protection = var.protect

  # The admin user exists on first boot, so bootstrap-all.sh never needs root's login.
  user_data = var.cloud_init_admin ? templatefile("${path.module}/cloud-init.yaml.tftpl", {
    public_key = local.public_key
  }) : null

  lifecycle {
    # Each of these replaces the server when it changes. They only matter at creation,
    # and an imported server has no user_data to compare.
    ignore_changes = [image, user_data, ssh_keys]
  }
}
