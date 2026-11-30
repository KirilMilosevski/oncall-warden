# shellcheck shell=bash disable=SC2154
# Sourced by chief-setup.sh, infra-digest-setup.sh and security-setup.sh; it runs nothing by itself.
#
# ensure_job <name> <schedule> [<prompt>] <hermes cron create options...>
#
# Creates the Hermes cron job when no job of that name exists. When one does, it is left exactly as it is,
# unless the caller asked to converge: then its schedule (and its prompt, for a model-worded job) are set to this
# release's. The default stays "leave it": the owner may have edited a job's prompt or schedule on purpose, and a
# rerun must not overwrite that without being told to. A prompt is the first argument after the schedule that
# does not start with "--".
#
# The caller defines: hermes_as (runs a command as the bots user), chat, tz, and converge (yes or no). It may set
# hermes_cli to a different command prefix, such as (hermes -p security); the default is (hermes).
ensure_job() {
  local name="$1" schedule="$2" prompt="" edit=()
  shift 2
  if [ $# -gt 0 ] && [[ "$1" != --* ]]; then prompt="$1"; shift; fi
  local -a cli=(hermes)
  if [ -n "${hermes_cli+set}" ]; then cli=("${hermes_cli[@]}"); fi
  # The name must stand alone: "alarm-watch" is not found inside "alarm-watch-2". No pipe: pipefail could misfire.
  if grep -qE "(^|[^A-Za-z0-9_-])${name}($|[^A-Za-z0-9_-])" <<<"$(hermes_as "${cli[@]}" cron list)"; then
    if [ "${converge:-no}" != yes ]; then
      echo "job $name exists; left unchanged (run again with converge to set it to this release's schedule and prompt)"
      return 0
    fi
    edit=(--schedule "$schedule")
    [ -n "$prompt" ] && edit+=(--prompt "$prompt")
    hermes_as "${cli[@]}" cron edit "$name" "${edit[@]}"
    echo "job $name set to this release's schedule${prompt:+ and prompt}"
    return 0
  fi
  if [ -n "$prompt" ]; then
    hermes_as "${cli[@]}" cron create "$schedule" "$prompt" "$@" --name "$name" --deliver "telegram:$chat" --timezone "$tz"
  else
    hermes_as "${cli[@]}" cron create "$schedule" "$@" --name "$name" --deliver "telegram:$chat" --timezone "$tz"
  fi
}
