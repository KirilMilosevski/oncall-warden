terraform {
  required_version = ">= 1.9"
  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = "~> 1.70"
    }
  }
  # Local state outside the repo: `terraform init -backend-config=path=...` (docs/setup/18-terraform.md).
  backend "local" {}
}

# Reads HCLOUD_TOKEN from the environment; the token never goes in a file here.
provider "hcloud" {}
