# Terraform for the Hetzner layer

## Goal

The server, its cloud firewall and the admin's SSH key are declared in [`generic/terraform/hetzner/`](../../generic/terraform/hetzner/). `terraform plan` shows any change made by hand, and a new server is one `apply`. Everything inside the server stays with the scripts ([ORDER.md](ORDER.md)).

| Resource | What Terraform sets |
|---|---|
| `hcloud_ssh_key.admin` | the admin's public key, read from the Mac |
| `hcloud_firewall.this` | inbound TCP 22 from `ssh_allowed_cidrs` only; none once SSH runs over Tailscale |
| `hcloud_server.this` | type, location, the firewall, Hetzner backups on, resize without growing the disk, delete and rebuild protection, and cloud-init that creates `opsadmin` on first boot |

The image, the cloud-init and the key list matter only when the server is created; a change to any of them would replace it, so Terraform ignores them on a running server.

## Steps

### 1. The token (owner)

Hetzner console, the project, Security, API tokens: generate a **Read & Write** token named `terraform`, then store it in the Mac's Keychain. The prompt hides it, and it never reaches a file or the shell history:

```bash
security add-generic-password -a "$USER" -s hermes-ops-hcloud -w
```

The commands below read it into `HCLOUD_TOKEN`, which stays set until that shell closes.

### 2. The instance file

`./setup` writes this file for a new server when you give it a Hetzner token. Or copy [`instances/example.hetzner.tfvars`](../../instances/example.hetzner.tfvars) to `instances/<name>/hetzner.tfvars`. For an existing server, use the names it has in the console.

### 3. Init, with the state outside the repo

The state maps each resource to its Hetzner ID and holds the server's addresses, so it lives on the Mac, readable only by the owner. `.gitignore` refuses `*.tfstate` as a second guard.

```bash
mkdir -p ~/.local/state/hermes-ops && chmod 700 ~/.local/state/hermes-ops
terraform -chdir=generic/terraform/hetzner init -reconfigure -backend-config=path=$HOME/.local/state/hermes-ops/<name>-hetzner.tfstate
```

`-reconfigure` switches the folder to that instance's state; run it again before working on another instance.

Then, in the same shell, read the token and define `tf`, which steps 4a, 4b and Verify use:

```bash
export HCLOUD_TOKEN="$(security find-generic-password -s hermes-ops-hcloud -w)"
tf() { c=$1; shift; terraform -chdir=generic/terraform/hetzner "$c" -var-file="$PWD/instances/<name>/hetzner.tfvars" "$@"; }
```

Without the macOS Keychain, set the token with `read -rs HCLOUD_TOKEN && export HCLOUD_TOKEN`.

### 4a. An existing server: import

Find the IDs with `hcloud server list`, `hcloud firewall list` and `hcloud ssh-key list`, then:

```bash
tf import hcloud_ssh_key.admin <key-id>
tf import hcloud_firewall.this <firewall-id>
tf import hcloud_server.this <server-id>
tf plan -out=$HOME/.local/state/hermes-ops/<name>-hetzner.tfplan
```

**Expect:** `0 to add, 1 to change, 0 to destroy`, and the change turns `delete_protection` and `rebuild_protection` on. Three more lines are settings Terraform keeps in its state and uses on later changes, not now: `keep_disk = true` makes a `server_type` change resize CPU and RAM only, so it can be undone; `shutdown_before_deletion` and `ignore_remote_firewall_ids` keep their defaults. Anything that says **replace** or **destroy** means the code does not match the server: stop and fix the code.

The owner reads the plan and says "ok to apply", then:

```bash
tf apply $HOME/.local/state/hermes-ops/<name>-hetzner.tfplan
```

Applying the saved file applies exactly the plan that was read.

### 4b. A new server: create

First check that the server type is on sale in your location. The `hcloud` CLI reads the `HCLOUD_TOKEN` exported in step 3:

```bash
hcloud server-type describe cx23 -o json | jq -r '.locations[] | "\(.name) available=\(.available)"'
```

If your location says `available=false`, change `server_type` or `location` in the file: run the command again with the new type and pick a location that shows `available=true`. On 2026-11-30 CPX22 replaced a sold-out CX23, at a higher price ([00](00-prerequisites.md), step 6).

Set `ssh_allowed_cidrs` to the home IP, then `tf plan -out=…` and `tf apply` as above. The `ipv4` output goes into the alias's `HostName`. cloud-init has made `opsadmin` with the key, so `bootstrap-all.sh` starts without root's login. After step 5 of [01-hardening.md](01-hardening.md) (SSH over Tailscale), set `ssh_allowed_cidrs = []` and apply again: that closes port 22.

For a throwaway drill server, use its own instance file and state, and add `protect = false` to the file (`./setup` does not write it), so `terraform destroy` can delete it. The module always turns Hetzner backups on, which adds 20% to the server's price, on a throwaway server too.

## Verify

```bash
tf plan -detailed-exitcode   # 0: no differences, 2: a difference
hcloud server list -o columns=name,status,protection
```

Imported 2026-11-22: the three live resources, then one apply that turned protection on. A fresh plan afterwards found no differences, and `hcloud` shows `delete, rebuild`.

The drift test, the same day:

| Change made by hand | `terraform plan` |
|---|---|
| a label `drift=test` on the firewall | no change: the code sets no labels, so Terraform does not look at them |
| an inbound rule TCP 22 from `192.0.2.1/32` (a documentation address) | exit 2, the firewall updated in place to remove the rule |
| both removed by hand | no change |

Step 4b: the rebuild drill ([19](19-rebuild-drill.md)) creates a server from this module on every run; on 2026-11-22 cloud-init made `opsadmin` and `bootstrap-all.sh` started without root's login.

## Undo

- Stop managing it, keep everything: `terraform state rm` each resource, and delete the state file.
- Protection off: set `protect = false` and apply.
- The token: delete it in the console, then `security delete-generic-password -s hermes-ops-hcloud`.

## Lessons

- **Import, then plan, before any apply.** A plan right after the import shows every place the code and the real server disagree. Here it caught two: a key comment Hetzner does not store, which would have replaced the key, and the IP block that import does not read back, which showed the server's addresses as "known after apply".
- **Terraform checks only what the code sets.** A label added by hand passed unnoticed, and a firewall rule did not. Declare what has to stay true.
- **Protection turns an accident into an error.** With delete protection, deleting the server fails until someone turns the protection off on purpose.
