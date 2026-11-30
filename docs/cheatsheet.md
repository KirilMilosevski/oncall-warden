# Cheat sheet

Everyday commands for the server. Run them on the Mac unless the heading says "on the server". Tailscale must be running on the Mac for any of them to work.

## Connect

| Task | Command |
|---|---|
| Log in (interactive shell) | `ssh <host>` |
| Log out | `exit` (or Ctrl-D) |
| Run one command and come back | `ssh <host> 'uptime'` |
| Run a local script on the server | `ssh <host> 'bash -s' < path/to/script.sh` |
| Keep a slow session from hanging silently | `ssh -o ServerAliveInterval=15 <host>` |
| See what the alias resolves to | `ssh -G <host> \| grep -E '^(hostname\|user\|identityfile) '` |
| Is Tailscale up on the Mac? | `/Applications/Tailscale.app/Contents/MacOS/Tailscale status` |

## Copy files

| Task | Command |
|---|---|
| Mac to server | `scp ./file.txt <host>:~/` |
| Server to Mac | `scp <host>:~/file.txt ./` |
| A whole folder | `scp -r ./folder <host>:~/` |

## Health (on the server)

| Task | Command |
|---|---|
| Uptime and load | `uptime` |
| Memory | `free -h` |
| Disk | `df -h /` |
| Biggest folders in the current directory | `sudo du -sh * \| sort -h \| tail` |
| Running services that failed | `systemctl --failed` |
| Last reboots | `last reboot \| head -n 5` |
| Does it need a reboot? | `cat /var/run/reboot-required 2>/dev/null \|\| echo no` |
| Tailscale peers | `tailscale status` |
| Who is logged in | `who` |

## Logs (on the server)

| Task | Command |
|---|---|
| SSH logins and failures | `sudo journalctl -u ssh --since today` |
| Follow a service's log live (Ctrl-C to stop) | `sudo journalctl -u <service> -f` |
| Everything from the last boot, errors only | `sudo journalctl -b -p err` |
| What automatic updates installed | `sudo less /var/log/unattended-upgrades/unattended-upgrades.log` |
| Every `sudo` command run | `sudo journalctl _COMM=sudo --since today` |

## Updates and reboot (on the server)

| Task | Command |
|---|---|
| Install all pending updates now | `sudo apt-get update && sudo apt-get -y full-upgrade` |
| Dry run of the automatic updater | `sudo unattended-upgrade --dry-run` |
| Reboot | `sudo systemctl reboot` |
| Wait from the Mac until it is back | `until ssh -o ConnectTimeout=4 <host> true; do sleep 3; done` |

## Docker (on the server)

| Task | Command |
|---|---|
| Running containers | `docker ps` |
| All containers, including stopped | `docker ps -a` |
| Container CPU and memory, live | `docker stats` (Ctrl-C to stop) |
| A container's log | `docker logs --tail 50 <name>` |
| Disk used by Docker | `docker system df` |
| Remove stopped containers and unused images | `docker system prune` (asks first) |

## Hermes (on the server)

The bots run as `bots`, whose shell is `nologin`, so `sudo -i` does not work. Define this once per SSH session:

```bash
asbots() { sudo -u bots -H env XDG_RUNTIME_DIR=/run/user/$(id -u bots) HERMES_DOCKER_BINARY=/usr/bin/podman PATH=/home/bots/.local/bin:/usr/local/bin:/usr/bin:/bin bash -c "cd ~ && $*"; }
```

| Task | Command |
|---|---|
| Health check | `asbots hermes doctor` |
| One question, then exit | `asbots hermes chat --oneshot -q "'say hi'"` |
| Is the bots' Claude login valid? | `asbots CLAUDE_CONFIG_DIR=/home/bots/.claude-bots claude auth status \| grep -oE '"(loggedIn\|subscriptionType)": *[^,}]+'` (the full output shows the account email) |
| Read or change a setting | `asbots hermes config get model.default` / `asbots hermes config set <key> <value>` |
| Which model answered | `sudo grep -oE 'model=[a-z0-9.-]+ provider=[a-z-]+' /home/bots/.hermes/logs/agent.log \| tail -3` |
| Errors and warnings | `sudo tail -20 /home/bots/.hermes/logs/errors.log` |
| The sandbox container and its mounts | `asbots podman ps`, then `asbots podman inspect <name> --format "'{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'"` |
| Installed plugins and versions | `asbots hermes plugins list` |
| Update Hermes | Stop the gateway, `asbots hermes update`, run `generic/bootstrap/gateway-refresh.sh`, start the gateway, then the live checks ([steps](setup/02-hermes-install.md#updating-hermes)) |

## Gateway (on the server)

Get the gateway unit's name with `systemctl list-unit-files 'hermes-gateway*'`. Manage it with `systemctl`: `hermes gateway status` run as `bots` does not recognize this unit.

| Task | Command |
|---|---|
| Is it running? | `systemctl is-active <gateway-unit>` |
| Restart the bot | `sudo systemctl restart <gateway-unit>` |
| Bot log | `sudo tail -20 /home/bots/.hermes/logs/gateway.log` |
| How many gateways? (expect 1) | `pgrep -u bots -fc "gateway run"` |
| Sandbox network limits and hit counts | `systemctl is-active hermes-sandbox-firewall; sudo iptables -t mangle -L HERMES-SANDBOX -nv` |
| Per-user network limits and hit counts | `sudo iptables -L HERMES-BOT-USERS -nv; sudo ip6tables -L HERMES-BOT-USERS -nv` |
| A bot user's sandbox | `sudo -u <bot-user> -H env XDG_RUNTIME_DIR=/run/user/$(id -u <bot-user>) bash -c 'cd ~ && podman ps -a'` |
| A bot user's disk use | `sudo du -sh /home/<bot-user>` |
| Replace a secret (from the Mac, in a separate tab) | `bash generic/bootstrap/set-secret.sh <host> <user> <KEY> [profile]`, then restart the service that reads it |
| AWS tools: status and recent calls | `systemctl status hermes-aws-tools`, `sudo tail -5 /var/log/hermes-aws-tools/calls.jsonl` |

## Vault and note gate (on the server)

```bash
systemctl status notes-gate --no-pager           # the gate and approver bot
sudo journalctl -u notes-gate -n 30 -o cat       # gate errors; "chat not found" means the bot was never started
sudo ls /srv/hermes-notes/inbox/*                # notes waiting for the next scan (every minute)
sudo sh -c 'ls /var/lib/hermes-notes/held'       # notes waiting for a tap
sudo -u notes-gate git -C /srv/hermes-notes/vault log --oneline -10   # what entered the vault
```

Run the gate's tests on the Mac with `python3 generic/notes/test_notes_gate.py`. In Telegram, `/memory pending`, `/memory approve <id>` and `/memory reject <id>` handle built-in memory.

## Break-glass

When `ssh <host>` fails, see [troubleshooting.md](troubleshooting.md) first. If nothing works:

1. **Hetzner web console:** Hetzner console, the server, **Console**. It gives a screen and keyboard on the server without SSH or Tailscale. Root has no password, so first use **Rescue, Reset root password** in the same page.
2. **Temporary public SSH:** add an inbound rule TCP 22 from your current IP (`curl -4 -s https://api.ipify.org`) as `/32` to the firewall `<host>-ssh`, then `ssh -o HostName=<SERVER_IP> <host>`. Delete the rule again when done.
