#!/usr/bin/env bash
# Installs the AWS posture scan: the `posture` user, a hash-locked Prowler, the nightly timer and the network that is
# closed except for the run. Run as root after security-setup.sh (docs/setup/25-security-bot.md). Safe to run again.
#   sudo POSTURE_SRC=<dir> NOTES_BOT_USER=<bots user> POSTURE_ACCOUNT_ID=<12 digits> POSTURE_ROLE_ARN=<arn> \
#     POSTURE_REGIONS=<eu-central-1,...> bash posture-setup.sh
# <dir> is a copy of generic/. The runner's access key is made afterwards with posture-key.sh; this script holds none.
set -euo pipefail
: "${POSTURE_SRC:?}" "${NOTES_BOT_USER:?}" "${POSTURE_ACCOUNT_ID:?}" "${POSTURE_ROLE_ARN:?}"
regions="${POSTURE_REGIONS:-eu-central-1}"; region="${regions%%,*}"
[[ "$NOTES_BOT_USER" =~ ^[a-z][a-z0-9_-]*$ && "$POSTURE_ACCOUNT_ID" =~ ^[0-9]{12}$ ]] || { echo "bad user or account id" >&2; exit 2; }
[[ "$regions" =~ ^[a-z]{2}-[a-z]+-[0-9](,[a-z]{2}-[a-z]+-[0-9])*$ ]] || { echo "bad POSTURE_REGIONS: $regions" >&2; exit 2; }
[[ "$POSTURE_ROLE_ARN" =~ ^arn:aws:iam::${POSTURE_ACCOUNT_ID}:role/[A-Za-z0-9+=,.@_/-]+$ ]] || { echo "POSTURE_ROLE_ARN must be a role in account $POSTURE_ACCOUNT_ID" >&2; exit 2; }
state=/var/lib/hermes-posture; lib=/usr/local/lib/hermes-posture; etc=/etc/hermes-posture
[ -d /var/lib/hermes-scanner/results/security ] || { echo "the security bot is not installed: run security-setup.sh first" >&2; exit 1; }

# Root installs code from $POSTURE_SRC, so a folder another user could write to would run code as root.
bad="$(find "$POSTURE_SRC" \( -type l -o \( ! -user 0 ! -user "${SUDO_UID:-0}" \) -o -perm /022 \) -print -quit)"
[ -z "$bad" ] || { echo "refusing: $bad is a link, is not owned by root or the sudo user, or others can write to it" >&2; exit 1; }

# 1. The user, and its folders. Root never writes inside a tree the user controls (a link planted there would be
# followed with root's rights).
id posture >/dev/null 2>&1 || useradd --system --home-dir "$state" --shell /usr/sbin/nologin posture
install -d -m 755 -o root -g root "$state"
as_posture() { sudo -u posture "$@"; }
# The two folders are made by root inside root's own parent (the user cannot create entries there), owned by the user;
# root touches nothing inside them, and the user sets the ACL on its own folder.
install -d -m 700 -o posture -g posture "$state/work"
install -d -m 750 -o posture -g posture "$state/results"
as_posture setfacl -m "u:$NOTES_BOT_USER:rx" "$state/results"
as_posture setfacl -d -m "u:$NOTES_BOT_USER:r" "$state/results"

# 2. The code: root-owned, so the posture user cannot change what it runs. Prowler is installed from a lock file
# with every file's hash, so pip refuses anything that differs. (About 1.2 GB on disk.)
apt-get install -y -q python3-venv >/dev/null
install -d -m 755 "$lib"
install -m 644 "$POSTURE_SRC/security/posture_run.py" "$POSTURE_SRC/security/posture_parse.py" "$POSTURE_SRC/security/posture-requirements.txt" "$lib/"
[ -x "$lib/venv/bin/python" ] || python3 -m venv "$lib/venv"
# Every run: a bumped lock file takes effect, and a satisfied one changes nothing.
"$lib/venv/bin/pip" install -q --require-hashes --no-cache-dir -r "$lib/posture-requirements.txt"
echo "prowler: $(sudo -u posture env HOME="$state/work" "$lib/venv/bin/prowler" --version 2>&1 | tail -n1)"

# 3. The settings. The credentials file is the runner's key, placed by posture-key.sh; empty until then. The profile
# assumes the read-only role with that key.
install -d -m 755 "$etc"
[ -e "$etc/credentials" ] || install -m 640 -o root -g posture /dev/null "$etc/credentials"
printf '[profile posture]\nrole_arn = %s\nsource_profile = runner\nregion = %s\nrole_session_name = hermes-posture\n' \
  "$POSTURE_ROLE_ARN" "$region" | install -m 640 -o root -g posture /dev/stdin "$etc/aws-config"
printf 'POSTURE_ACCOUNT_ID=%s\nPOSTURE_REGIONS=%s\n' "$POSTURE_ACCOUNT_ID" "$regions" | install -m 640 -o root -g posture /dev/stdin "$etc/posture.env"
for f in "$lib" "$lib/posture_run.py" "$etc/aws-config" "$etc/posture.env"; do
  if sudo -u posture test -w "$f"; then echo "posture can write $f; refusing" >&2; exit 1; fi
done

# 4. The network, the unit and the timer. The scan opens the network for its own run and closes it after.
install -m 755 "$POSTURE_SRC/bootstrap/posture-egress.sh" /usr/local/sbin/hermes-posture-egress
for u in hermes-posture-egress.service hermes-posture-scan.service hermes-posture.timer; do
  install -m 644 "$POSTURE_SRC/services/$u" "/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl enable --now hermes-posture-egress.service >/dev/null
systemctl enable --now hermes-posture.timer >/dev/null
echo "posture scan installed. Next: make the runner's key with posture-key.sh (docs/setup/25-security-bot.md)."
