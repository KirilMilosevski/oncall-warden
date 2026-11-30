# shellcheck shell=bash
# Sourced by the setup scripts that place files in a bot user's folders. Neither root nor the sudo user writes there:
# the folder's owner could put a symbolic link at the target, and the write would follow it with the writer's rights.
# The owner writes the file, from content the caller reads and sends on stdin.
#   put_as <user> <mode> <path>
put_as() {
  sudo -u "$1" sh -c 'umask 077; t=$(mktemp "$1.XXXXXX") || exit 1; cat >"$t" && chmod "$2" "$t" && mv -f "$t" "$1" || { rm -f "$t"; exit 1; }' _ "$3" "$2"
}
