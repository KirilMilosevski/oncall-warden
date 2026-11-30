# Any Ubuntu 24.04 VPS

## Goal

Everything inside the server is provider-neutral: `bootstrap-all.sh` ([ORDER.md](ORDER.md)) needs only an Ubuntu 24.04 server, x86 or ARM, reachable over SSH with a key. The provider's own parts are one step before the script, done in its console or its Terraform provider.

| The provider must give | On Hetzner | Elsewhere |
|---|---|---|
| Ubuntu 24.04, 2 vCPU and 4 GB RAM or more, x86 or ARM | [18](18-terraform.md) creates it | the provider's image picker |
| SSH by key, as root or as a cloud-init user `opsadmin` with passwordless sudo | cloud-init from [18](18-terraform.md) | the provider's "SSH key" field gives root's key; `bootstrap-all.sh` creates `opsadmin` itself. Images that make an `ubuntu` user instead (AWS, OVH, Oracle and others) refuse root's login: there, paste [`cloud-init.yaml.tftpl`](../../generic/terraform/hetzner/cloud-init.yaml.tftpl), with the public key filled in, as user data. |
| A network firewall: inbound TCP 22 from the owner's address only, nothing else; after Tailscale, no inbound rule at all | `hcloud_firewall` in [18](18-terraform.md) | the provider's cloud firewall; if it has none, `ufw` on the server with the same rules |
| Backups | [17](17-backups.md) | the provider's snapshots, until the data-only backup (4.11) replaces them |

On ARM, [`notes-setup.sh`](../../generic/bootstrap/notes-setup.sh) downloads the ARM build of `gitleaks`, which the note gate's secret scan runs, and checks it against a pinned checksum. A test covers the choice of file with stand-in commands; the note gate has not run on an ARM server.

Nothing else is assumed by the scripts. The sandbox firewall blocks `169.254.169.254`, the metadata address every major cloud uses, and the private ranges.

## Steps

1. Create the server with the provider's console or Terraform, with the table above.
2. Set the `~/.ssh/config` alias's `HostName` to its address and `User opsadmin` ([00](00-prerequisites.md), step 2), then run `bootstrap-all.sh` ([ORDER.md](ORDER.md), step 2).

## Verify

The rebuild drill ([19](19-rebuild-drill.md)) can make a server in the shape most providers give: an ARM server with no cloud-init, only root's key.

```bash
tools/live.sh 'DRILL_TFVARS="-var server_type=cax11 -var cloud_init_admin=false" HCLOUD_TOKEN="$(security find-generic-password -s hermes-ops-hcloud-ci -w)" tools/ci-drill.sh'
```

Drill 8, 2026-11-22: an ARM server (`cax11`, `aarch64`) with no cloud-init user, also with `ENABLE_GITHUB=no`, `ENABLE_VAULT_SEARCH=no` and `HERMES_PROVIDER=anthropic`. `bootstrap-all.sh` logged in as root once to create `opsadmin`, both runs stopped at the API-key gate, the second changed nothing, and all 14 checks passed; 586 s from first boot. The same drill on x86 with the cloud-init user passes too (drill 7, 603 s).

Not tested: a second provider's account. The drill proves the two things that differ between providers (the CPU architecture and how the first login works); the provider's console and firewall are the step above.

## Lessons

- **Name what differs, then test only that.** Between providers, the inside of an Ubuntu server is the same; the CPU and the first login are not. One drill on ARM with root's key covers both, without an account at a second provider.
- **A fallback can hide the thing it falls back from.** Accepting root when `opsadmin` is missing made the default drill pass with a broken cloud-init; the drill now accepts root only when root-only was asked for.
- **Check what a test override may change.** `DRILL_TFVARS` could have removed the drill's own label, and the cleanup finds servers by that label: a leaked, billed server. It now takes four variables only.
