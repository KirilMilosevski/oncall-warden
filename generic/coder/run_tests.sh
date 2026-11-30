#!/usr/bin/env bash
# run-tests: runs the repo's test command, pinned by the owner, in a sandbox. Installed root-owned on the job's
# PATH, and the one shell command Claude may run besides three exact git commands. Takes no arguments: the
# command and the clone come from the environment run_job.sh sets, which Claude cannot change.
# Test code is the repo's code, so it is treated as hostile. The sandbox (bwrap, its own user, network, pid and
# mount namespaces, and no further user namespace inside) gets a cleared environment, so no
# CLAUDE_CODE_OAUTH_TOKEN; no /run, so no credentials folder; no home, so no ~/.claude; only a loopback with
# nothing on it, so no Anthropic, no DNS stub, no internet. The clone is mounted read-only at /source and copied
# into a size-capped tmpfs at its own path: tests see Claude's edits, cannot fill the server's disk, and
# whatever they write, .git included, is gone when they end.
set -uo pipefail
TIMEOUT=480  # Claude has 42 minutes and this run ends the job, inside the unit's 60.
# Fixed paths, never the caller's PATH or variables. The unit tests swap these three lines in a copy.
BWRAP=/usr/bin/bwrap
TIMEOUT_BIN=/usr/bin/timeout
WORK_RE='^/home/claude-runner/work/t[0-9]{8}-[0-9a-f]{4}$'
[ $# -eq 0 ] || { echo "run-tests takes no arguments: it runs the command the owner set for this repo" >&2; exit 2; }
cmd="${CODER_TEST_CMD:-}"; work="${CODER_TEST_WORK:-}"
[ -n "$cmd" ] || { echo "run-tests: no test command is set for this repo" >&2; exit 2; }
if ! [[ "$work" =~ $WORK_RE ]] || [ ! -d "$work/.git" ] || [ -L "$work" ]; then
  echo "run-tests: no clone to test" >&2; exit 2
fi
args=(--unshare-all --unshare-user --disable-userns --die-with-parent --new-session --cap-drop ALL --clearenv
  --setenv PATH /usr/local/bin:/usr/bin:/bin --setenv HOME /tmp/home --setenv TMPDIR /tmp
  --setenv LANG C.UTF-8 --setenv CI 1
  --ro-bind /usr /usr --ro-bind /etc /etc --proc /proc --dev /dev
  --size 268435456 --tmpfs /tmp --dir /tmp/home)
# The merged-/usr links (/bin -> usr/bin and so on), as the host has them.
for link in /bin /sbin /lib /lib32 /lib64 /libx32; do
  [ ! -L "$link" ] || args+=(--symlink "$(readlink "$link")" "$link")
done
args+=(--ro-bind "$work" /source --size 1073741824 --tmpfs "$work" --chdir "$work")
started=$SECONDS
# bwrap's own process is pid 1 inside the sandbox, and --clearenv cleans only the command it starts, so a test
# could read the token from /proc/1/environ (found live). env -i starts timeout and bwrap with nothing in theirs.
# Output is cut by bytes first, so one endless line cannot fill memory, then to the last 200 lines.
# shellcheck disable=SC2016  # $1 is expanded by the inner bash, inside the sandbox.
env -i "$TIMEOUT_BIN" --kill-after=10 "$TIMEOUT" "$BWRAP" "${args[@]}" \
  bash -c 'cp -a /source/. . && exec bash -c "$1"' run-tests "$cmd" 2>&1 | tail -c 200000 | tail -n 200
rc=${PIPESTATUS[0]}
echo "run-tests: exit $rc after $((SECONDS - started))s"
exit "$rc"
