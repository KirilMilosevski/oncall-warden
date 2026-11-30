#!/usr/bin/env bash
# Replay the alarms that really fired through chief's triage and print the graded table.
#   INSTANCE=<instance> tools/bench.sh run <ssh-host> <label> [c02,c03]   run all cases (or some), save instances/<instance>/bench/results/<label>.json
#   INSTANCE=<instance> tools/bench.sh report                             print the table for every saved run
# Reads only: the replay gives chief only its read-only MCP tools (no shell, files or memory), nothing in AWS is
# created or changed, and nothing is posted to Telegram.
set -euo pipefail
cd "$(dirname "$0")/.."
name="${INSTANCE:?set INSTANCE to the instance folder name under instances/}"
dir="instances/$name/bench"
case "${1:-}" in
run)
  host="${2:?ssh host}"; label="${3:?label, for example with-runbooks}"
  [[ "$label" =~ ^[a-z0-9-]+$ ]] || { echo "label is lowercase letters, digits and dashes" >&2; exit 2; }
  extra=()
  [ -z "${4:-}" ] || extra=(--only "$4")
  python3 generic/bench/bench.py run "$host" "$dir/cases.json" "$dir/results/$label.json" ${extra[@]+"${extra[@]}"} --label "$label" ;;
report)
  python3 generic/bench/bench.py report "$dir/cases.json" "$dir"/results/*.json ;;
*) echo "usage: INSTANCE=<instance> tools/bench.sh run <ssh-host> <label> [ids] | report" >&2; exit 2 ;;
esac
