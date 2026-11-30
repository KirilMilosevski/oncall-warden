#!/usr/bin/env bash
# Installs infra's read-only vault search. Safe to run again. Run as root on the server with
# VAULT_TOOLS_SRC set to a copy of the repo's generic/ folder in the sudo user's own 700 folder.
# No user, port, token or unit: infra's gateway starts vault_tools.py as a stdio MCP server, as bots,
# which can already read the vault. Root owns the code, so bots can run it but not change it.
set -euo pipefail
src="${VAULT_TOOLS_SRC:?set VAULT_TOOLS_SRC to a copy of the repo generic/ folder}"
lib=/usr/local/lib/hermes-vault-tools

# Root installs code from $src, so a folder another user could write to (such as one under /tmp
# that a bot pre-created) would let that user run code as root.
# install follows links, so a link is refused rather than skipped.
bad="$(find "$src" \( -type l -o \( ! -user 0 ! -user "${SUDO_UID:-0}" \) -o -perm /022 \) -print -quit)"
[ -z "$bad" ] || { echo "refusing: $bad is a link, is not owned by root or the sudo user, or others can write to it" >&2; exit 1; }
[ "$(stat -c %a "$src")" = 700 ] || { echo "refusing: $src must be mode 700" >&2; exit 1; }

apt-get install -y -q python3-venv >/dev/null
install -d -m 755 "$lib"
# hermes_mask.py is the mask every tool shares; vault_tools.py imports it from its own folder.
install -m 644 "$src/vault-tools/vault_tools.py" "$src/lib/hermes_mask.py" "$src/vault-tools/requirements.txt" "$lib/"
[ -x "$lib/venv/bin/python" ] || python3 -m venv "$lib/venv"
# --require-hashes refuses any package whose hash is not in the lock file.
"$lib/venv/bin/pip" install -q --no-deps --require-hashes -r "$lib/requirements.txt"
# bots must read the vault and must not be able to write here.
for d in reviewed auto; do
  sudo -u bots test -r "/srv/hermes-notes/vault/$d" -a -x "/srv/hermes-notes/vault/$d" \
    || { echo "bots cannot read the vault's $d/ folder" >&2; exit 1; }
done
# The folder too: a user who can write it could put a module beside the tool, where its imports look first.
for f in "$lib" "$lib/vault_tools.py" "$lib/hermes_mask.py"; do
  if sudo -u bots test -w "$f"; then echo "bots can write $f; refusing" >&2; exit 1; fi
done
# Policy, pinned code and the append-only audit log of every search (see guard-lib.sh). bots runs the tool.
# shellcheck source=generic/bootstrap/guard-lib.sh
. "$src/bootstrap/guard-lib.sh"
install_guard vault-tools "$lib" /etc/hermes-vault-tools bots "$src"
echo "installed; add the vault entry under chief's mcp_servers (generic/bootstrap/chief-config.sh)"
