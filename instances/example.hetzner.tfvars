# Copy to instances/<name>/hetzner.tfvars (docs/setup/18-terraform.md).
name                = "<host>"
firewall_name       = "<host>-ssh"
ssh_key_name        = "mac-<host>"
ssh_public_key_file = "~/.ssh/id_ed25519_<host>.pub"
server_type         = "cx23"
location            = "fsn1"
# A new server: your home IP until SSH moves to Tailscale (01-hardening.md step 5), then [].
ssh_allowed_cidrs = ["<home-ip>/32"]
