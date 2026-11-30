#!/usr/bin/env bash
# Prompts for the GitHub fine-grained token on the Mac and writes it straight into the server's token
# file. The owner runs it in a real terminal, never through tools/live.sh. The token is read silently
# and travels over ssh stdin, so it stays out of the shell history, process lists and logs.
#   bash generic/bootstrap/github-tools-key.sh <ssh-host> [--replace]
# Without --replace it refuses to overwrite a token file that already has content.
set -euo pipefail
host="${1:?ssh host}"; replace="${2:-}"
[ -z "$replace" ] || [ "$replace" = --replace ] || { echo "second argument can only be --replace" >&2; exit 2; }

# Prove ssh, passwordless sudo and the install exist first, before the token is typed.
ssh -n "$host" sudo -n test -w /etc/hermes-github-tools || { echo "cannot write /etc/hermes-github-tools on $host; run github-tools-setup.sh first" >&2; exit 1; }
if [ "$replace" != --replace ] && ssh -n "$host" sudo -n test -s /etc/hermes-github-tools/token; then
  echo "the token file already has content; pass --replace to overwrite it" >&2; exit 1
fi

read -rsp "GitHub token (hidden): " value
echo
case "$value" in
  github_pat_*) ;;
  *) echo "not a fine-grained token (it starts with github_pat_); nothing changed" >&2; exit 1 ;;
esac
case "$value" in
  *[[:space:]\'\"\\\$\#]*) echo "value holds whitespace, a quote, backslash, \$ or #; nothing changed" >&2; exit 1 ;;
esac

# printf is a shell builtin, so the token never appears in a process's arguments.
remote='set -eu; umask 027; f=/etc/hermes-github-tools/token; IFS= read -r value
tmp=$(mktemp "$f.XXXXXX"); trap "rm -f \"\$tmp\"" EXIT
printf "%s\n" "$value" > "$tmp"; chown root:github-collector "$tmp"; chmod 640 "$tmp"; mv "$tmp" "$f"
echo "stored token ending ...$(tail -c 5 "$f" | tr -d "\n"), owner $(stat -c %U:%G "$f"), mode $(stat -c %a "$f")"'

printf '%s\n' "$value" | ssh "$host" "sudo -n bash -c $(printf %q "$remote")"
