#!/usr/bin/env bash
# Installs or refreshes the bots' gateway unit from the template below, and gives it the name the bots' CLI looks for.
#   ssh <host> 'bash -s' < generic/bootstrap/gateway-refresh.sh     (HERMES_USER=<user> bash -s for another user)
# `hermes gateway install --system` writes the same kind of unit, but needs root to run the program in the bots'
# home. The bots user can rewrite that program, so its code would get root. Root runs none of it here: the template
# is in this root-run script, and only systemd, as User=, runs the bots' Hermes. Do not run `hermes gateway
# install`, `start`, `restart` or `uninstall` with sudo on this server; use systemctl.
# The template follows the unit Hermes generates (hermes_cli/gateway.py, generate_systemd_unit, read 2026-11-29),
# with the stable `~/.local/bin/hermes` command in place of paths that change with each version. Compare the two
# after a Hermes update. `hermes gateway status` may call this unit outdated and suggest a sudo command that
# rewrites it. Do not run it.
# The unit is named hermes-gateway-<hash of the Hermes home>, as Hermes names it. The bots user's CLI looks for
# hermes-gateway.service. In Hermes v0.23 a CLI command that finds no gateway and no unit of that name starts its
# own gateway, outside the unit's sandboxing. With the alias, it refuses instead.
set -euo pipefail
dir="${UNIT_DIR:-/etc/systemd/system}"
user="${HERMES_USER:-bots}"
[[ "$user" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "bad HERMES_USER" >&2; exit 2; }
home="/home/$user"
alias_path="$dir/hermes-gateway.service"

units=()
for f in "$dir"/hermes-gateway-*.service; do
  [ -f "$f" ] && [ ! -L "$f" ] && grep -qx "User=$user" "$f" && units+=("$(basename "$f")")
done
[ "${#units[@]}" -le 1 ] || { echo "expected at most one $user gateway unit in $dir, found ${#units[@]}" >&2; exit 1; }
if [ "${#units[@]}" -eq 1 ]; then
  unit=${units[0]}
else
  unit="hermes-gateway-$(printf %s "$home/.hermes" | sha256sum | cut -c1-8).service"
fi
if [ -e "$alias_path" ] && [ ! -L "$alias_path" ]; then
  echo "$alias_path is a unit file, not an alias; leaving it alone" >&2; exit 1
fi
sudo -u "$user" test -x "$home/.local/bin/hermes" || { echo "no $home/.local/bin/hermes: install Hermes first" >&2; exit 1; }

# Drop-ins in $unit.d stay as they are. A temporary name that does not end in .service is no unit to systemd.
new="$dir/.$unit.new"
sudo tee "$new" >/dev/null <<UNIT
[Unit]
Description=Hermes Agent Gateway - Messaging Platform Integration
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=$user
Group=$user
ExecStart=$home/.local/bin/hermes gateway run
WorkingDirectory=$home/.hermes
Environment="HOME=$home"
Environment="USER=$user"
Environment="LOGNAME=$user"
Environment="PATH=$home/.hermes/node/bin:$home/.hermes/node_modules/.bin:$home/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
Environment="HERMES_HOME=$home/.hermes"
Environment="HERMES_SUPERVISED_CHILD=1"
Restart=always
RestartSec=5
RestartForceExitStatus=75
SuccessExitStatus=75
RestartPreventExitStatus=78
KillMode=mixed
KillSignal=SIGTERM
ExecReload=/bin/kill -USR1 \$MAINPID
ExecStop=-$home/.local/bin/hermes --run-module gateway.systemd_stop_mark
ExecStopPost=-$home/.local/bin/hermes --run-module gateway.cgroup_cleanup
TimeoutStopSec=70
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNIT
sudo chmod 644 "$new"
sudo mv -f "$new" "$dir/$unit"
sudo ln -sfn "$unit" "$alias_path"
sudo systemctl daemon-reload
sudo systemctl enable -q "$unit"

# Right after the link is made systemd can still answer with the alias's own name for a unit it loaded before
# the alias existed; one more reload settles it. Anything else, or a second miss, is a real mismatch.
resolved=$(systemctl show -p Id --value hermes-gateway.service)
if [ "$resolved" = "hermes-gateway.service" ]; then
  sudo systemctl daemon-reload
  resolved=$(systemctl show -p Id --value hermes-gateway.service)
fi
[ "$resolved" = "$unit" ] || { echo "hermes-gateway.service resolves to '$resolved', not $unit" >&2; exit 1; }
echo "hermes-gateway.service -> $unit. Load the refreshed definition: sudo systemctl restart $unit"
