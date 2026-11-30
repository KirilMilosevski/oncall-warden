#!/usr/bin/env bash
# Creates the collector's access key and writes it straight into the server's credentials file.
# The owner runs it in a real terminal, never through tools/live.sh. The key travels from the AWS CLI
# over stdin to the server and is never shown, logged or stored on the Mac.
#   bash generic/bootstrap/aws-tools-key.sh <ssh-host> <aws-profile> <iam-user>
set -euo pipefail
host="${1:?ssh host}"; profile="${2:?aws profile}"; user="${3:?iam user name}"

# Prove ssh, passwordless sudo and the install exist first: a key created before a failure here
# would be live with its secret lost, and the script refuses to run while a key exists.
ssh -n "$host" sudo -n test -w /etc/hermes-aws-tools || { echo "cannot write /etc/hermes-aws-tools on $host; run aws-tools-setup.sh first" >&2; exit 1; }

existing="$(aws iam list-access-keys --profile "$profile" --user-name "$user" --query 'length(AccessKeyMetadata)' --output text)"
[ "$existing" = 0 ] || { echo "$user already has $existing key(s); delete the old one first" >&2; exit 1; }

remote='set -eu; umask 027; f=/etc/hermes-aws-tools/credentials; tmp=$(mktemp "$f.XXXXXX"); trap "rm -f \"$tmp\"" EXIT
python3 -c "import json,sys; k=json.load(sys.stdin)[\"AccessKey\"]; print(\"[default]\"); print(\"aws_access_key_id=\"+k[\"AccessKeyId\"]); print(\"aws_secret_access_key=\"+k[\"SecretAccessKey\"])" > "$tmp"
chown root:aws-collector "$tmp"; chmod 640 "$tmp"; mv "$tmp" "$f"
echo "stored key ending ...$(grep aws_access_key_id "$f" | tail -c 5) in $f, mode $(stat -c %a "$f")"'

aws iam create-access-key --profile "$profile" --user-name "$user" --output json \
  | ssh "$host" "sudo -n bash -c $(printf %q "$remote")"
