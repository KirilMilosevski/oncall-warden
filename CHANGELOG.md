# Changelog

Dates are when the change merged. No release tags yet: the version is the commit. The numbers in brackets are the project's own stage numbers ([docs/setup/ORDER.md](docs/setup/ORDER.md) is the current order, not the history).

## 2026-11-30

- A fresh install finishes: the `jobs` step accepts the scheduled jobs' tool list as the pinned Hermes writes it.
- The notes setup downloads the secret scanner build that matches the server's CPU.
- A sandbox starts again after a gateway restart. Each start replaces Podman's helper process from outside the gateway unit's filesystem sandbox, as the bot user, and the install check fails on a helper no container can start from. Containers now get the host's filesystem view as the bot user sees it. An installed server needs the new gateway drop-in and a restart ([setup 04](docs/setup/04-separate-users.md)). Tried across two restarts, not across a reboot.

## 2026-11-29

- Setup, upgrade and restore no longer run a program a bot user owns as root. The gateway unit comes from a template in `gateway-refresh.sh` instead of `sudo hermes gateway install`, files in a bot user's folders are written by that user, and a restore unpacks each tree as its owner. Before, code running as `bots` would have become root at the next setup or upgrade. Tested on a pretend server and in a container before the merge; the new gateway unit has since run on the author's server and on a fresh install. A server set up before this should be rebuilt if its `bots` user may have run hostile code.
- An alarm notice keeps its runbook path readable instead of masking it.
- The public export's strict mode stops on a link from a kept page to a dropped one, instead of turning it into text.
- Documentation: the README leads with what Warden is, its status and the measured numbers with their method; the case study carries the problem, decisions, failures and limits. The setup pages no longer show `sudo hermes gateway install`. Three setup pages that were build histories of a retired layout leave the public copy.
- A coding job no longer sees the notes vault, which any user on the server could read. It fails if the clone's git config changed while Claude ran, and drops the login token from its environment once Claude exits. An installed server needs the coder setup again.
- `hermes-scanner-ignore` refuses a key from the last scan that does not have a key's shape. An installed server needs the scanner setup again.
- Documentation: what enforces each control, new known gaps (among them the root path through the bots user, fixed the same day), corrected claims about reviews, merges and measurements, and `SECURITY.md`.

## 2026-11-27

- The `security` bot's replies carry no link previews: its setup sets `disable_link_previews` on every run and the install check fails without it. An installed server needs a rerun and a gateway restart.
- The public export's strict mode, and so a release build, fails on a broken relative link or `#anchor` in the public copy. `check_links.py` now checks anchors.
- An MIT license. The exported docs no longer describe one operator's model account; they say what to set and to check your model provider's terms.
- Showcase documentation. The README presents Warden: the problem, two diagrams, the security boundaries, costs, measurements and limits. `docs/architecture.md` is the one reference for users, boundaries, gates, schedules, guardrails and known gaps (diagrams in Mermaid, the old SVG removed); `how-it-works.md` and the case study no longer repeat it. Claims that were wider than the code are narrowed, and the setup order gained a "before you start" list and the missing commands.

## 2026-11-25

- The docs call the product Warden (repo `oncall-warden`). Status lines match what ran: the AWS posture scan once on a real account, investigate on a tap once end to end on a real alarm.
- A full held queue (20 notes) or a backlog of more than 50 files no longer blocks an investigation request in chief's inbox: the gate looks for requests first, by their exact text, and takes only those, never more than the free request slots, and ordinary notes stay in the inbox as before ([setup 28](docs/setup/28-investigate-on-tap.md#the-request-lane-2026-11-25)).
- The note hand-over of the investigation request and the incident record works inside the gateway's sandbox: the note is written in a folder inside the inbox, not renamed across mounts (which failed with `EXDEV`). A failed hand-over is said once, not every 5 minutes, and the request is retried ([setup 28](docs/setup/28-investigate-on-tap.md#note-hand-over-2026-11-25)).

## 2026-11-24

- Investigate on a tap, off by default: a request card for a new alarm, and after your Approve one read-only turn that posts evidence in `chief`'s chat ([setup 28](docs/setup/28-investigate-on-tap.md), [design](docs/design/auto-investigate.md)). The note gate writes the approval record; the two cron scripts, the setup flag and the `bench.py --mode approved` replay are new. Doc 26 now says a cron turn keeps the MCP tools.

## 2026-11-23

- A live probe (`generic/vault-tools/probe_live.py`) asks the vault search a question inside the running gateway's sandbox. It fails when the tool cannot start, answer or write its audit log, which the unit checks could not see. It uses `sudo -n nsenter` only, calls no model and writes no note.
- The `gateway` step makes the tool servers' log folders (`/var/log/hermes-guard`, and `/var/log/hermes-security` when the security bot is on) before the gateway starts, so a fresh build cannot leave its sandbox read-only to them. A full run restarts a running gateway in the `tools` step, after the folders exist; a partial run that skips `tools` prints `RESTART NEEDED` (the script restarts nothing) and `install-check.sh` fails until the owner restarts it. The live probe covers the security bot's tool server as well as the vault search.
- Releases can be built in a repo that has no export tool.
- A release you can download: `tools/build-release.sh` makes a tarball from the public export (no private instance files, no history) with a `.sha256` file and a `VERSION`, a `release` workflow builds and attaches it when a `vX.Y.Z` tag is pushed, and `install.sh` checks the checksum, refuses unsafe paths and links, unpacks and prints the next commands. Nothing is published yet.
- `CONVERGE=yes` on `bootstrap-all.sh` (or `converge` on the setup scripts) sets every existing cron job to this release's schedule and prompt. Without it a rerun still leaves existing jobs alone, which is why a changed prompt never reached a running server before.
- Every Telegram message now opens the same way: a status icon and what happened, then what to do, then at most three labelled lines. Alarm notices, incident and deploy notices, the weekly scan, approval cards, job reports and vault notices use one shared template, and the model-worded messages carry the same layout in their prompts ([design](docs/design/message-format.md)).
- A second alarm message in plain words (what it means, likely cause, seen before, next step), a demo script and the measured numbers in the README; "collector" is now "tool server" in the docs.
- `./setup` remembers your answers if a run stops, lists your AWS profiles, reports the profile's region, writes `hetzner.tfvars`, and `./setup --check <name>` re-validates an instance file later.
- `asg_activity`, a read-only tool that lists an Auto Scaling group's recent activity.
- A security scanner that runs weekly, with upgrade cards through the coder gate.
- A flag that hides AWS account IDs and ARN names from the model.
- A runbook for every alarm, found and cited by the bot; an AI test bench that replays real alarms and grades the answers.
- `./setup`, a wizard that checks your credentials with read-only calls and writes the instance file.
- A public export: a clean copy with no private instance files and no history.
- `upgrade.sh`, `uninstall.sh` and a data-only backup, tested on a throwaway server up to the logins ([setup 22](docs/setup/22-life-cycle.md)).

## 2026-11-22

- The server, its firewall and its key in Terraform; the AWS side (read-only user, alarm queue) in Terraform with tests on a mocked provider.
- `bootstrap-all.sh` reports what each run changed and ends with a check. It works on any Ubuntu 24.04 VPS, x86 or ARM.
- A rebuild drill that builds a throwaway server from the repo, checks it and deletes it.
- Optional modules (`ENABLE_*`), the model source as a choice (subscription or API), pinned Claude Code and Hermes versions.

## 2026-11-21

- One bot instead of two, shared gate helpers, the coder frozen and its docs split, the desktop backend removed.
- Ruff and shellcheck in CI, a complete `instances/example.env`, and a deny-list test that keeps a private instance's names out of the template.

## 2026-11-20

- Queue alarms for a stalled alarm relay, a test of `hermes update`, and Hetzner backups with an isolated restore drill.

## 2026-11-14 to 2026-11-19

- Vault search ("seen before?"), a prompt rule asking for the tool and time behind each claim, `/review` for pull requests, alarm links to recent merges, an incident record with a lifecycle, tests run in a sandbox for coder jobs, systemd sandboxing for the gateway.

## 2026-11-02 to 2026-11-13

- The server (hardened, Tailscale), Hermes on rootless Podman under a separate user, the Telegram gateway, the notes vault with a rules gate, read-only AWS and GitHub tools, the alarm relay, digests and the morning and weekly reports, the coder with its approval gate and CI feedback on pull requests.
