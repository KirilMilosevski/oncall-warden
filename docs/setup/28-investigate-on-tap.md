# 28. Investigate on a tap (stage 4c.8)

When an alarm fires, a card with **Approve** and **Reject** arrives from the approver bot. Only a tap on Approve makes `chief` run one read-only investigation and post the evidence in its chat. Nothing starts by itself. The alarm notice and the SNS email stay first and untouched. Off by default (`INVESTIGATE_ON_TAP=no`). The reasoning, the threat model and what is unproven are in [the design](../design/auto-investigate.md).

## How it works

```mermaid
flowchart LR
  AW["alarm-watch<br/>reports/alarms.json"] --> ASK["alarm-investigate-ask.py<br/>--no-agent, every 5 min"]
  ASK -->|"fixed-text request note"| GATE["notes gate<br/>holds it, sends a card"]
  GATE -->|"Approve"| REQ["/srv/hermes-notes/requests/KEY.json<br/>gate-written"]
  REQ --> RUN["alarm-investigate.py<br/>pre-run script, every 5 min"]
  RUN -->|"facts, or wakeAgent false"| M["Haiku turn: todo + read-only MCP"]
  M --> T["chief's chat"]
```

- **The tap is the gate's.** No Hermes feature turns a button tap into a model turn, and a second poller on the approver bot's token would conflict. So the existing note gate holds the request and, on Approve, writes one small file into `requests/`. That folder belongs to the gate: the bots user can read it and cannot write it, and it sits outside the vault, so `vault_search` never lists it.
- **The request is a fixed text.** `generic/scripts/alarm-investigate-ask.py` drafts it from `alarms.json`: the alarm name (1 to 39 plain characters) and its time, nothing from a log or PR. The gate treats a note as a request only when the whole text matches, and only in chief's inbox. Held requests are capped at 6, expire when their alarm is 6 hours old (a tap after that is refused), and do not count toward the gate's 20 held notes. A full queue of 20 held notes does not block a request either (see [the request lane](#the-request-lane-2026-11-25)).
- **The run is a cron job with a quiet tick.** `generic/scripts/alarm-investigate.py` runs every 5 minutes as the pre-run script of `alarm-investigate`. It prints `{"wakeAgent": false}` unless the gate holds an approval not yet run, the alarm is under 6 hours old and fewer than 6 investigations ran today. It records the request as run before the model starts.
- **The turn can only read.** `todo` plus the AWS, GitHub and vault MCP servers (`vault_search` only). No shell, file, memory, web, browser, delegation, coder, `message_agent` or `cronjob`. A test pins it.
- **The reply** uses the shared layout ([message format](../design/message-format.md)), ends each claim with `[tool time]`, may say "unknown", and may include a `TASK DRAFT` the owner forwards by hand. No bot commands the coder; Approve and merge stay the owner's.
- **Flap rule and caps.** One card per alarm in 90 minutes, 3 cards a run, 6 a UTC day. Past the cap one plain notice says so and "reply investigate" still works by hand. The tool servers' own caps (300 calls an hour on AWS and GitHub, daily policy caps) are shared with the watchers; see the design's Volume table for the worst case.

## Before you turn it on

Check these three on your own server, in this order, then set `INVESTIGATE_ON_TAP=yes`. What one instance has seen is under [Rolled out](#rolled-out):

1. **`{"wakeAgent": false}` skips the model on the live gateway.** Watch `alarm-explain` on a quiet tick: `hermes cron runs <job id>` should show no model run. If not, a tick would wake a tool-holding turn 288 times a day.
2. **A cron turn stops at a turn limit.** Not tested yet. Run `alarm-investigate` once on a low-risk alarm and read how many tool calls it made against `agent.max_turns` (25). If cron ignores it, the daily caps are the only limit.
3. **A cron reply sends no link preview.** The setting is off. One scheduled message was checked and showed no preview, which is one message. The check for the connector's own messages is in [14](14-chief.md); look at your first investigation message for a preview card.

Also: `hermes tools list --platform cron` must show `todo` and the three MCP servers and nothing else.

## Install

```bash
set -a; source instances/<name>/<name>.env; set +a   # with INVESTIGATE_ON_TAP=yes
CONVERGE=yes generic/bootstrap/bootstrap-all.sh      # or: chief-setup.sh with yes as its sixth argument
```

`notes-setup.sh` must run **first**: it makes `/srv/hermes-notes/requests` and restarts the gate with the new rule. `bootstrap-all.sh` does the steps in order; do not run `chief-setup.sh` alone on a server whose gate is not updated, because an old gate would publish the request note straight into `vault/auto` with no card. Then `chief-setup.sh` installs the two scripts and creates the jobs `alarm-investigate-ask` and `alarm-investigate`. With the flag `no`, neither job is created.

## Verify

1. `hermes cron list` shows both jobs, every 5 minutes.
2. A dry run as the bots user: `python3 ~/.hermes/scripts/alarm-investigate-ask.py --dry-run` prints nothing on a quiet day; `python3 ~/.hermes/scripts/alarm-investigate.py --dry-run` prints `{"wakeAgent": false}`.
3. A real tap: put a low-risk alarm that has a runbook into ALARM (a write, so no bot does it), expect the relay's notice first, then the card within 5 minutes, then after Approve the evidence within about 10 minutes.
4. The bench, with replayed alarms only and no fault injected: `INSTANCE=<instance> python3 generic/bench/bench.py run <host> instances/<instance>/bench/cases.json instances/<instance>/bench/results/on-tap.json --mode approved --label on-tap`. It needs the server and uses the owner's subscription, so it is not run in the repo's tests. It measures time, tool calls and how many claims cite a tool line. It does not measure accuracy: most replayed alarms had the same cause and the checks were written after reading them.

## Rolled out

2026-11-24 on the live server, after a backup of `jobs.json`, the gate code and the notes folder. `INVESTIGATE_ON_TAP=yes` is in the instance file. Check 1 passed on `alarm-explain` before the switch (the run log says "Script gate returned wakeAgent=false — agent skipped"), and both new jobs were silent on their first tick. The feature has since run once end to end on a real alarm, on 2026-11-25: card, tap, one turn, evidence in the chat. It took about 5 minutes and 9 read-only tool calls, and one line of the answer was wrong or inconsistent. That is a single run: it shows the path works, not that the answers are accurate or the timing typical. Check 2, the turn limit, is untested. Check 3 rests on one scheduled message, which showed no preview.

Deploy with `--skip` for everything but `jobs` and `check` when only the jobs change: a full `bootstrap-all.sh` re-runs the install steps and its `start-gateway` step errors on the alias unit (the gateway itself stays up).

## Note hand-over (2026-11-25)

Both `alarm-investigate-ask.py` and `incident-record.py` hand a note to the gate with `generic/lib/hermes_note.py`. The note is written in a `.handover-*` folder inside chief's inbox and renamed out, so the rename stays in one mount. The first version wrote under `~/.hermes/reports/.outbox` and renamed into the inbox, which fails with `EXDEV` in the gateway's unit, where `ProtectSystem=strict` and `ReadWritePaths` make the home and `/srv/hermes-notes/inbox` separate mounts. The sign was `Investigation requests failed / OSError` every 5 minutes.

- The bots user may create the folder: `notes-setup.sh` gives it `rwx` on the inbox (`setfacl`). The gate counts a folder it finds and ignores it, so a hand-over caught mid-way can add one "inbox holds 1 folders" notice. A folder a killed run left is removed by the next hand-over after 10 minutes, so until the next alarm the gate may repeat that notice once a day.
- A request that cannot be handed over is not marked seen and not counted against the daily cap. It is tried again on the next run. Requests handed over earlier in the same run stay marked, so they are not drafted twice.
- The failure is said once per kind (`OSError EXDEV`, `PermissionError EACCES`), again if the kind changes, and a `work again` line follows the first request that goes through. A run that tries no hand-over says nothing about a hand-over failure. A request that could not be handed over for 3 hours is said once as lost ("Reply investigate"). The last kind said is in `~/.hermes/reports/investigate-ask.failing`; if that file cannot be written, the failure is said on every run.
- If only the state file cannot be written, the failure is said once, but requests handed over in that run are drafted again on the next run (the gate does not drop a repeated request; at most 6 wait for a tap), until the state can be written.
- `incident-record.py` did not repeat: it says one failure per incident and tries again. It now names the errno.

**Rollout (the owner's step, from an up-to-date `main`):** a full `bootstrap-all.sh <host> <instance-file>`, not `--skip`, so the gate code, the helper and both scripts all arrive together (an earlier partial run once left an old `notes_gate.py` on the server). Then compare the SHA-256 of `~/.hermes/scripts/hermes_note.py`, `alarm-investigate-ask.py`, `incident-record.py` and `/usr/local/lib/hermes-notes/notes_gate.py` on the server with the repo's files. Expected: all equal, `python3 ~/.hermes/scripts/alarm-investigate-ask.py --dry-run` prints nothing, and the next real alarm gives a request card and no `failed` message. Undo: run the bootstrap again from the previous commit; the new helper and the `.failing` file are harmless leftovers.

## Not proven yet

The turn limit; a link preview beyond the one message checked; anything that one real run cannot show, such as how good the answers are; that chief's SOUL loads in a cron turn (so the job prompt repeats its evidence rules); Haiku's wording and quality on cron (the bench measured chief's chat model only); that Telegram accepts a long cron reply. The unit tests cover both scripts, the gate rule, the setup flags and the toolset pin, not the model.

## Roll back

`INVESTIGATE_ON_TAP=no`, then as the bots user `hermes cron remove alarm-investigate-ask; hermes cron remove alarm-investigate`, and delete `~/.hermes/scripts/alarm-investigate*.py` and `~/.hermes/reports/investigate-*.json`. Held request cards can be rejected in the approver bot or expire in 6 hours. The relay, the email and every other job are unaffected.

## The request lane (2026-11-25)

When a large backlog of notes reaches `inbox/chief` at once, 20 are held and the gate used to stop reading that inbox before looking at any file, so a new investigation request waited behind them. The gate now has a request lane in `generic/notes/notes_gate.py` (`take_requests`) that runs before the 20-note check on chief's inbox only:

- It lists at most 1,000 names, opens at most 50 small regular files per scan (newest first) and takes a file only when its whole text is the request template, the alarm is still within the window a tap accepts, and fewer than 6 requests are held. The decision is on the text, never the file name, and it uses the same open handle that removes the file, so a file swapped in between is not taken.
- Ordinary notes, incident records, links, hard links, oversize files and special files are left exactly where they are. The 20-note cap still holds for them.
- The lane does not drop a request it leaves in the inbox (6 already held, or too old): it waits, and a too-old one is not offered by the lane. The normal pass, when the queue has room, still treats such a request as before: a seventh is dropped with a notice, and an old one is held and expires.
- A file the lane read and refused is skipped until its size, time or inode changes, so a pile of small decoys delays a request by at most a scan or two. Only names among the first 1,000 the folder lists are seen; past that, a request waits until the folder shrinks.

To see it work: `sudo ls /srv/hermes-notes/inbox/chief | wc -l` can stay high while `Approve a read-only investigation` cards still arrive. The backlog itself is the owner's to approve or reject (docs/troubleshooting.md).
