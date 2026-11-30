# Decisions

The current decisions, one line each. A line that starts with **Replaced** names the decision that took its place. **History** marks a finished choice about build order. **Dropped** marks a decision undone with nothing in its place, **Resolved** a question that was answered, and **Open** one that is not yet.

To add a decision, add a line under its heading, or a new heading with the date.

## SSH access

- A dedicated ed25519 key, used only for this server, with no passphrase. Removing one `authorized_keys` line revokes it.
- The SSH alias sets `IdentitiesOnly yes` and the user `opsadmin`. A changed host key means stop and investigate.
- Root login and password login are off. `opsadmin` has `sudo` without a password, so the key is the only lock.

## Server

- A Hetzner CX23 (2 vCPU, 4 GB RAM, 40 GB disk, x86, Ubuntu 24.04) in its own Hetzner project. Rescale with "CPU and RAM only".
- Each gateway start replaces Podman's helper process from outside the unit's filesystem sandbox, as the bot user, never as root (2026-11-30). A helper created inside the sandbox starts no container. The trade-off: containers get the host's filesystem view as the bot user, not the unit's restricted one; the sandbox's own limits (rootless Podman, the configured mounts, no network, the firewall) stay. Code running as the bot user could already start programs outside the unit through its user systemd manager (not tested).
- The server, its cloud firewall and the SSH key are Terraform resources ([18](setup/18-terraform.md)), imported 2026-11-22, with delete and rebuild protection on. The state stays on the owner's Mac; only the owner applies, after reading the plan. Inside the server, the scripts stay: Ansible would add a second way to do what they already do safely on rerun. cloud-init only creates `opsadmin`.
- The rebuild drill ([19](setup/19-rebuild-drill.md)) runs in its own Hetzner project, `hermes-ci`, so its CI token cannot reach the live server; the script also refuses a project with any server not labelled `role=ci-drill`. The token is a GitHub environment secret that only `main` can read. The drill runs only when the owner presses Run: pressing it is the approval for that one server, which is created and deleted inside the run.
- The AWS side for a new account is the module in [20](setup/20-aws-terraform.md). An account whose resources another Terraform project already manages keeps that owner: one resource, one owner. The tool server's key and the deploy roles' OIDC refusal stay outside the module (a key in state is a secret in plain text; the roles belong to the application's infrastructure).
- The posture identity is a shared module (2026-11-24): `generic/terraform/aws/modules/posture` is called by the alarm-path module and by the standalone root `aws-posture`, which an account with another project's alarm path applies alone (6 resources). The scan unit is capped at 1.2 GB (throttle) and 1.6 GB (kill), no swap, first for the OOM killer; a killed scan is recorded as failed, never clean. See [25](setup/25-security-bot.md#the-aws-posture-scan).
- The digest groups AWS findings by check (2026-11-24): one line with a count and a few resource names per check and severity, so a check that fails on many resources does not fill the digest. Each finding is still tracked and announced once on its own; only the wording is grouped (`grouped` in `security_rank.py`).
- A fresh install gets pinned versions (2026-11-22): `CLAUDE_VERSION` and `HERMES_COMMIT` in the instance file, checked by `install-check.sh`; the installers' sha256 stay pinned too. Empty means the latest. `upgrade.sh` moves an installed server to new pins and refuses a Hermes pin that is not the latest stable release, since `hermes update` can go nowhere else. The data-only backup leaves every secret out: a restore needs the owner's tokens and logins again, the same as a rebuild ([22](setup/22-life-cycle.md)).
- The model source is a choice in the instance file (2026-11-22): the subscription plugin, or `HERMES_PROVIDER=anthropic`, Hermes' built-in API provider with a key the owner places as `ANTHROPIC_API_KEY`. The API mode avoids the experimental plugin.
- Two modules are optional (2026-11-22): `ENABLE_GITHUB` and `ENABLE_VAULT_SEARCH`. The AWS tools, the alarm relay, the notes inbox and incident records are the core, since incident records go through the inbox. The coder is optional already: `bootstrap-all.sh` never installs it. With GitHub off, the morning and weekly reports show their GitHub section as no data.
- 2026-11-22: the drill runs from the Mac only for now. The `ci-drill` environment and its secret are not created, so the token never sits in GitHub; the workflow stays, and a run without the secret stops at the token check before creating anything.
- Automatic security updates with a nightly reboot at 04:00 UTC. The clock stays on UTC.
- Docker comes from Docker's apt repository. Install steps are scripts in `generic/bootstrap/` that take host values as environment variables.

## Network

- The cloud firewall has no inbound rules, and SSH runs over Tailscale only. Tailscale SSH is not used.
- The server's Tailscale key never expires and the Mac's does. The tailnet's login needs 2FA.
- Break-glass is the Hetzner web console, or a temporary `/32` rule for port 22.
- Devices added to the tailnet can reach the server. Add Tailscale ACLs if the tailnet grows.

## Bots and models

- Bots are split by what they may touch, not by topic. Today there are two chat bots: `chief`, which reads GitHub, AWS and the vault, and the optional `security`, which reads scan results. The two approver bots (notes, and the coder's `app`) have no model.
- **Replaced** by [One bot](#one-bot-stage-31-2026-11-20): the three-bot team with a separate `infra`, and the rule for `message_agent` between bots.
- Only the owner applies Terraform, after the merge, from the Mac or from a CI apply workflow on `main`. No bot holds an AWS write role or state access.
- `chief`'s GitHub token has no Actions permission, because CI logs can hold values that were never masked.
- Every bot's model comes from `HERMES_PROVIDER`, with Haiku for scheduled jobs and Sonnet for chats. Check that your model provider's terms allow this use.
- The bots share one Claude login in the `bots` user's home. The coder runs `claude -p` as `claude-runner`, with its own login.
- The owner sits between bots. `chief` drafts, and the owner approves each coder task and merges each PR.
- The Docker terminal backend is required, so bot commands run where neither Claude login can be read.
- Telegram is the front end on the phone, and the browser web app is optional. **Replaced** by [Desktop backend removed](#desktop-backend-removed-2026-11-20): the desktop app and its display names.

## Hermes install

- **Replaced** by the `bots` user ([Telegram gateway and desktop backend](#telegram-gateway-and-desktop-backend)): the first install as the Linux user `hermes`, removed on 2026-11-10.
- The sandbox is the isolation boundary. Never mount `~/.hermes`, `~/.claude-bots` or the Docker socket into it, keep `docker_mount_cwd_to_workspace: false`, and forward no secret.
- The bots' login is `/home/bots/.claude-bots` (mode 700, set with `claude_config_dir`), and `auth.adopt_external_logins` is `false`.
- Sandbox caps are 1.5 GB RAM and 10 GB disk (the disk cap is not enforced on ext4). The gateway has `MemoryMax=1400M`.
- Installers are downloaded, read and pinned by SHA-256 before they run. Hermes skips the browser, computer use and the setup wizard, and the plugin comes from the catalog pin.
- Chats run Sonnet 5.5 at medium effort with a 400k context limit, and scheduled jobs run Haiku 5.5. A hung call fails after 900 seconds, and shared metrics stay off.

## Telegram gateway and desktop backend

- Telegram is the channel. Only the owner's numeric ID may talk to a bot, and strangers are ignored. A second account was not tested live.
- The gateway is a system service with `User=bots`, generated by Hermes, with systemd sandboxing in a drop-in.
- Every bot is a Hermes profile under one Linux user, `bots`, which is not in the `docker` group. Profiles under one user can read each other's files, and one gateway serves them all.
- Sandboxes cannot reach the server, private networks, the metadata address or the tailnet, and Docker refuses to start without those rules. A per-user rule covers rootless sandboxes, and Tailscale's socket is an allow-list.
- The group chat runs with Group Privacy off and the mention gate on. **Replaced** in part by [One bot](#one-bot-stage-31-2026-11-20): with one chat bot, the checks between bots no longer apply.
- **Replaced** by [Desktop backend removed](#desktop-backend-removed-2026-11-20): the desktop backend on the Tailscale address, and the app's Bot Mode.
- **Replaced** by [One bot](#one-bot-stage-31-2026-11-20): `chief` asking `infra` through `message_agent`.

## Scope

- The dev AWS account only. An empty alarm list is reported as "no alarms configured", never as "all OK".
- The bots' AWS use stays inside the free tier. Budgets are read by name, and Cost Explorer is not used. The AWS key reaches the server without passing through chat, logs or the Mac's disk.
- **Replaced** by [One bot](#one-bot-stage-31-2026-11-20): `infra` as its own bot with the AWS tools and almost nothing else. The merged bot has more tools, so it keeps the safety goal (alarm and log text can't reach the internet) another way.
- The AWS tools service has `MemoryMax=160M` and refuses a tools token under 32 characters. The token is generated on the server and never shown.
- The AWS digest comes every 2 days at 09:00 in the DIGEST_TIMEZONE zone, written by Haiku from facts a script computes.
- GitHub reads cover the two project repos and every author's open PRs, with one read-only fine-grained token. CI state comes from GraphQL, because fine-grained tokens get no Checks permission.
- The GitHub token sits with its own host-side tool server, `github-collector`, not in the bot's profile, and its client can only read.
- Messages are detailed, and a long digest opens with a headline.

## Repository

- A private repo on the owner's own GitHub account, so only the owner reads it.

## Build order and knowledge vault

- **History.** The vault came before the AWS bot, and `chief` before `app`.
- Three kinds of memory: built-in memory (small, in every prompt, each write held for `/memory approve`), session history, and the vault for long notes.
- The vault is a folder on the server, read-only to bots. Clean notes enter `auto/` unreviewed, and flagged notes wait for a tap on a separate approver bot with no AI.
- Text that looks like a secret stays off Telegram. Inboxes sit outside the vault, one per sandbox, and the backup goes to its own repo.
- The coder's Claude gets a trimmed copy of the owner's rules from this repo, never `~/.claude` itself.

## Chief of Staff (phase 12, 2026-11-10)

- **Replaced** by [One bot](#one-bot-stage-31-2026-11-20): `chief` reading `infra`'s report files, and the deploy watcher running in `infra`.
- Scheduled summary turns run with only `todo`, because their prompt holds text that outsiders can shape.
- No billed AWS calls. Only describe, list and `FilterLogEvents` run, and the cost trend comes from daily budget snapshots.
- The morning summary comes at 09:00 in the DIGEST_TIMEZONE zone, and its "open tasks" are computed, never stored.
- The vault pattern report waits until incident notes exist.

## Coder PRs on the free plan (phase 11)

- The coder is frozen to fixes only ([Coder frozen](#coder-frozen-stage-33-2026-11-20)). The lines below describe how it works.
- The free GitHub plan stays. The gate pushes only `hermes/<job id>` branches and refuses changes under `.github/` and to files CI runs. Merging stays human.
- `app` is the coder gate's own Telegram bot, with no model. Its Approve card comes from that bot, and the owner taps every task.
- Two users: `coder-gate` holds the App key and the mirrors, and `claude-runner` runs each job as a one-shot unit that reaches only Anthropic's API.
- The gate treats a job's output as untrusted. It checks the bundle's pack and the symlinks across the whole tree itself.
- Accepted risk: a job that swaps the login file for another account's. A target repo's PR CI runs with its own secrets; see [15](setup/15-coder.md).
- A failed PR gets a fix card from CI logs the App reads, with at most 2 follow-ups per PR. A fix to a teammate's PR is a stacked PR.
- Runbooks are markdown notes of `Type: Runbook`, written as pull requests in `instances/<name>/runbooks/`, held by the gate for the owner's tap and filed under a fixed name so alarm messages can point at them. The bot cites them and runs only their read-only checks. [Setup](setup/05-vault.md#runbooks)
- The AWS account ID and ARN resource names can be hidden from the model with `MASK_IDENTIFIERS=yes`: one flag in the shared mask, applied to the AWS, GitHub and vault tools and the alarm relay, and tested end to end. Bare resource names stay, because the bot needs them as tool arguments. Off by default. [Setup](setup/06-aws-tools.md)
- Code review on request is read-only, with masked findings sent to Telegram. One mask serves every reader, and no call with a token follows a redirect.
- Jobs run the repo's pinned test command under bubblewrap, with no network.
- A GitHub App, not per-repo tokens. AWS deploy trust policies should refuse a run with the App's `actor_id`.
- Deploy roles should accept only `main` in their OIDC trust; check it before giving the App a key.
- **Open**: what counts as an important alarm.
- A coding job does not see the notes vault (2026-11-29): the vault is readable by any user, and a job pushes what it writes, so the job unit hides `/srv/hermes-notes`.
- A job fails when the clone's git config changed while Claude ran (2026-11-29): git runs what that file names, as the user that holds the login.

## Incident manager (2026-11-10)

- Four levels: L1 triage, L2 context, L3 a draft-fix PR after the owner's tap, and L4 close-out with a postmortem draft. The game day is not built.
- For L3, the evidence pack is untrusted data, with at most one fix PR per incident and none below the alarm threshold.
- Each AWS claim cites the tool and the UTC time of its line, or ends with `[no evidence]` (gap 4).
- Two jobs with no model name the PRs merged 0 to 90 minutes before each new ALARM, and their files (gap 2).

## Incident memory (2026-11-10)

- Triage reads the vault with a text search and no model call ("seen before?"). Notes reach the vault only through the inbox and the approver tap.
- The note types are Incident, Fix, Runbook, Service card and Decision, linked to each other. Counts come from scripts.
- `vault_search` runs as `bots`, started by the gateway over stdio (gap 1).
- `chief` drafts incident records into its inbox. The ack is the owner's tap on the open record, and resolved means 15 minutes of OK (gap 3).

## Watching the watchers (stage 2.1, 2026-11-19)

- **Dropped**: the outside dead-man ping, removed on 2026-11-20. [Queue alarms](#queue-alarms-stage-22-2026-11-20) cover a stalled relay; a dead server or gateway is a known gap.

## Backups and the restore drill (stage 2.3, 2026-11-20)

- Hetzner's automated backups (7 daily images), kept until a rebuild from the repo is proven.
- A restored copy is inspected with its own OS never booted. A real restore keeps the image as a snapshot and deletes the broken server last.
- `hcloud` uses a short-lived project token, and the drill is a diff from `tools/restore-inventory.sh`.

## Queue alarms (stage 2.2, 2026-11-20)

- Two alarms watch the relay: the oldest notice in the main queue over 15 minutes, and any dead letter.
- They were created by CLI from a saved Terraform plan, and Terraform owns them after the merge.

## Testing `hermes update` (stage 2.5, 2026-11-20)

- Test an update on a restored copy first, and stop the gateway before updating.
- `hermes-gateway.service` stays an alias for the bots' unit, so a bots CLI command cannot start its own gateway. The refresh script removes it around the installer.

## Desktop backend removed (2026-11-20)

- `hermes serve` is gone (stage 3.2), with its unit, its firewall rule and its password. Telegram covers daily use.

## One bot (stage 3.1, 2026-11-20)

- `chief` and `infra` are one bot, the default profile `chief`, with the GitHub, AWS and vault tools and every scheduled job.
- It gets only the toolsets either bot ever used (`terminal`, `file`, `todo`, `clarify`, `memory`, `session_search`), a sandbox with no network, and Telegram link previews switched off, so alarm and log text has no direct way to the internet. One scheduled message was checked and showed no preview; that is one message.
- `message_agent` and Bot Mode are gone, and `agent.bot_mode_protocol: false` stays set.
- The `infra` and `coder-bot` profiles sit in a root-only archive folder. The two approver bots and the two tool server users stay apart on purpose.

## Shared code, and the coder gate in modules (stage 3.4, 2026-11-20)

- Code the gates and the tools had copied lives once in `generic/lib/`. The seven cron scripts keep their copies on purpose.
- `coder_gate.py` is five modules, run as `gate.py`.

## Coder frozen (stage 3.3, 2026-11-20)

- The coder gets fixes only: security fixes, fixes for breakage, and changes that keep it working through updates.

## Security scanner (stage 4b, 2026-11-23)

- A scanner user with no network and no token reads the coder's mirrors, runs OSV-Scanner, Trivy, gitleaks and Semgrep offline, and writes files. No model is in the scan, and it can never start a job: dependency upgrades become cards only when the owner sends `/scan <repo>` to the coder bot, and Approve is still the only start. [Setup](setup/23-scanner.md)
- Its one network is the refresh unit's, by user ID, to the vulnerability database's addresses, closed again when the unit ends. Trivy runs with its built-in checks only, so the Trivy database host is not needed. The limit is an address (Google storage), not a bucket; the doc says so.
- Findings reach the vault through the notes gate like any bot's note, in a fixed vocabulary that the gate's rules pass without a tap. Accepted findings go in a root-owned ignore list that needs a reason; a dependency is ignored only for the advisories it has today.
- Off by default (`ENABLE_SCANNER=no`), because it needs the coder.

## The AI test bench (stage 4c.5, 2026-11-23)

- Chief is measured by replaying alarms that really fired, offline and read-only (chief's MCP read tools only), and grading each answer against a real cause taken from sources the bot cannot see (such as the Auto Scaling history and deploy runs). The grade rubric is right, partly, wrong. Most replayed alarms had the same cause, so this is not an accuracy claim. The first runs were graded by a person, because a model grading a model would share the model's blind spot. Later every run was regraded by a fresh model reader that saw only the answer and the real cause, under one strict rule, because a person cannot grade that many answers consistently in an afternoon. The readers' disagreement is reported, not hidden.
- Grades are stored per run label, so a rerun after a change is graded beside the baseline.

## The security bot (stage 4b part 2, 2026-11-23)

- Rules decide what interrupts the owner, a model only words it: known exploited or a secret the day it is seen, a likely-exploited flaw only on a repo the owner marked as internet-facing, the rest in a Monday digest or the vault. At most 2 messages a day, an item announced once, and a docs-only pin never alerts. A quiet day prints `{"wakeAgent": false}`, so no model runs and nothing is sent. [Setup](setup/25-security-bot.md)
- The bot is read-only by construction: its tool server reads one file the scanner wrote, its sandbox has no network and no terminal, and "fix?" goes only through the coder gate and the owner's Approve.
- Guardrails are code, not prompt: a policy file that fails closed, a per-day cap counted from the log, an append-only audit log (`chattr +a`), and a start-up check of the files against pinned sums (it catches drift, not an attacker with root). The paths are constants in the code, so the bot's own config cannot move them. The policy is the owner's file: a rerun of the setup never overwrites it.
- A stranger's message gets silence (`unauthorized_dm_behavior: ignore`, as for chief), not a reply: a reply confirms the bot exists. Hermes can send a fixed decline message instead; this is the owner's call.
- The scanner runs daily when the bot is on (the vault note stays weekly), and its refresh opens three more hosts for the scanner user only, and only while the refresh runs: `www.cisa.gov` (the known-exploited list), `epss.empiricalsecurity.com` (EPSS scores) and `raw.githubusercontent.com` (CISA's own GitHub copy of the list, the fallback).
- Why GitHub's raw host: `cisa.gov` answered 403 to a Hetzner server's address in a drill (200 from a home address), and a retry cannot fix an address block. That host serves anyone's files, so the risk was weighed: the scanner reads it with a size cap, keeps only a `CVE-…` id and a date from each entry, refuses a list under 100 entries or shorter than its last copy, and records which source it used. The worst a poisoned list can do is add or hide a known-exploited mark, which moves at most 2 alerts a day. A redirect is followed only to the host that was asked.
- GitHub alerts stay off (the read token keeps its scopes), the dev AWS account is the only one in scope, and the server's own packages are not inventoried yet.

### The AWS posture scan and the guardrails on chief (part two, 2026-11-23)

- Prowler runs as its own `posture` user with a separate read-only identity: a role with only `SecurityAudit` and `ViewOnlyAccess`, assumed by one IAM user from the server's address only. Not the tool server's identity, so the two read paths can be revoked separately. The IAM is optional Terraform behind `enable_security_posture`, applied only after the owner reads the plan. The runner's key is made outside Terraform so it never sits in state.
- Prowler's network is closed except for its own run, then HTTPS to any address: AWS has too many endpoints to list, so the wide rule is paired with a read-only role whose session works from the server's address only (a deny on the role itself) and a root-owned, hash-locked install. The role can still read configuration that holds values (a Lambda's environment variables), which Prowler's secret checks need; that is the cost of those checks. Alternative rejected: an allow-list of AWS hosts that would silently break a scan whenever AWS adds one.
- The first full scan is a baseline (digest only, never an interruption), so enabling the scan on an account with old findings does not flood the owner. After that only a new open door of high or critical severity interrupts. A failed run keeps the last good items and says so; a result from another account is thrown away. The scan stores only checked fields, never ARNs, account numbers or Prowler's free text.
- The same guardrails as the security bot (policy that fails closed, per-day cap, append-only audit log, pinned code) now wrap chief's three tool servers, and chief gets no reply to strangers and a turn cap (`max_turns` 25). A bug in the first part was found on the way: the gateway runs under `ProtectSystem=strict`, so its tool servers could not write the audit-log folder. The gateway's drop-in now lists it, and the drills run the tools inside the gateway's own sandbox.
- The code and repo scan (4b.8) is the scanner's Semgrep, Trivy and gitleaks items through the same ranking. GitHub Dependabot and code-scanning alerts stay off (the owner default).

## Fresh repo copies for the scan (2026-11-30)

- The coder gate fetches `main` of every repo each hour and records the result beside the copy. The scan reports a failed, missing or over-3-hour-old record. Before this, the copies moved only when a coding job started, so the daily scan could read old code and say nothing.
- The gate does the fetch because it already owns the copies and the App key. The scanner gets no token and no new network access.
- Rejected: a separate timer unit. It would add a second writer to the same copies, which a coding job reads.
- The gate skips the fetch while a job runs, because the job's bundle check needs its base commit to stay reachable from the copy's `main`.

## Alarm explanation (stage 4c.2, 2026-11-23)

- The alarm relay stays the page and has no model. The plain-words explanation is a second message from a cron job: a script reads the facts from files (the alarm watch, the PR leads, the owner's runbook, earlier incidents in the vault) and prints `{"wakeAgent": false}` on a quiet tick, so the model runs only for a new alarm. [Detail](setup/26-alarm-explain.md)
- The prompt tells the model to call no tools and the job has no network. Hermes keeps MCP servers on in a cron turn, so the read-only tools are reachable and only the prompt says not to use them. It words facts and says "unknown" for a cause the facts do not give; a PR lead is a lead, not a cause. A deeper look is the owner's ask, by hand or, once switched on, by tap (below).
- The tool servers keep their `*-collector` Linux users and the IAM user `hermes-collector`: only prose was renamed, because renaming a live user or IAM identity needs the rebuild drill first.

## Investigate on a tap (stage 4c.8, 2026-11-24)

- An investigation of a new alarm starts only when the owner taps Approve, never from the alarm itself. The tap goes through the existing note gate because no Hermes feature turns a button tap into a model turn. The gate writes a small record into `/srv/hermes-notes/requests/`, outside the vault, and a cron job with a quiet tick reads it. Off by default (`INVESTIGATE_ON_TAP`). Reasons, limits and the unproven parts: [design](design/auto-investigate.md).
- The turn gets `todo` and the read-only MCP tools, and no more. A request is only the gate's exact fixed text from chief's inbox, so a note cannot be both a request and a runbook or incident record. It has run once end to end on a real alarm; one run is no accuracy claim, and a cron turn's turn limit is untested ([setup 28](setup/28-investigate-on-tap.md#rolled-out)).
- A note for the gate is written inside the inbox it is for, in a short-lived `.handover-*` folder (the gate ignores folders), and renamed out: never in the bot's home and then renamed across. The gateway's `ProtectSystem=strict` makes the home and the inbox separate mounts, so that rename fails with `EXDEV`. One helper does it, `generic/lib/hermes_note.py`; the scanner has its own copy of the idea, for the scan unit. A failed hand-over is not marked seen, and is said once per kind. Hardening stays as it is. (2026-11-25, [setup 28](setup/28-investigate-on-tap.md#note-hand-over-2026-11-25))
- A cap on one kind of note must not stop another kind that has its own cap. The 20-note hold does not block an investigation request in chief's inbox: a request lane runs first and takes only a file whose text is the exact template (never by file name), at most 6 held, at most 50 files opened per scan, and leaves every other file in place. (2026-11-25, [setup 28](setup/28-investigate-on-tap.md#the-request-lane-2026-11-25))

## The AWS posture result is not cut in silence (2026-11-25)

- A cap on a list the bot relies on needs three things: a fair order (one repeated check must not take every slot), a record of what was seen that does not depend on what is listed (the baseline comes from every scanned finding, not from the kept ones), and a plain statement of what was left out. Without the second, fixing one finding made a cut one look new; without the third, a cut read as all clear.
- Every critical is listed whatever the cap. The rest fill 2,000 slots, new before baseline, then by severity, one finding per check in turn. Rejected: one fixed cap per check (the digest line would count the wrong number) and a bigger silent cap (the same bug later).
- A result written by the older version (no `schema` field) that holds the full 300 items is read as cut: on the first run after the change, what sorts after the old cut is baseline and what sorts before it is new. Rejected: re-baselining everything (hides a real new finding for a week) and treating every unseen finding as new (floods the owner with old ones). Cost accepted: a new finding that sorts after the old cut, until the first full scan (up to a week), is in the digest and does not interrupt; an open-door check is exempt after the first run, because that run read it with no cut. ([setup 25](setup/25-security-bot.md#known-limits-of-the-posture-scan))

## One message shape (2026-11-23)

- Every message the owner reads in Telegram opens with a status icon and what happened, then what to do, then at most three labelled lines (Why, Impact, Seen before), evidence last, at most eight visible lines. One module (`generic/lib/hermes_msg.py`) holds the icons, the labels and the limits; scripts and gates build their text with it, and the model prompts repeat the layout word for word (a test compares them).
- The format changes words, not behaviour: masking, the `RELAYED` data marker, an approval card's whole task or note, the scan finding ids and the `HEALTHY` / `REGRESSED` / `UNKNOWN` / `NO DATA` / `STALE` words stay as they were.
- Cron-delivered text cannot be folded, so those messages stay short instead; only the two gates fold, and never the thing being approved.
- Chat replies from chief and security (their SOUL files) are not changed here: they are answers rather than notices, and chief's prompt is edited elsewhere. The relay marker stays line 1 until that prompt can move it.

## Release tarball and converge mode (2026-11-23)

- A fork gets a release tarball, not a package or a chart: the product is host hardening done by scripts, and the comparable projects ship an artifact only because theirs is one binary or one image. `install.sh` downloads or takes a tarball, checks its SHA-256, refuses `..`, absolute paths, links and a second top folder, unpacks, and prints the next commands. It runs nothing from the release.
- The tarball is built by CI from the strict public export (in the public repo, from the tree itself), so a private string stops the build instead of being dropped quietly. The workflow runs in the repo that holds the deny-lists; attaching the files to the public repo's release is the owner's step until a token for it exists.
- A rerun leaves an existing cron job alone by default, because the owner may have edited it. `CONVERGE=yes` sets the schedule and prompt in place (`hermes cron edit`), so history stays and jobs this repo does not know are never touched. Rejected: removing and recreating (loses history), and converging by default (overwrites a hand edit without being asked).

## Compared with other AI on-call tools (2026-11-10)

- In the industry, agents investigate and open a PR, and a human merges. This setup puts its weight elsewhere: prompt injection through telemetry, alarm noise, paging without the AI, credentials the model cannot cross, and cost. The other tools investigate better.

## Showcase (phase 10, 2026-11-10)

- The public repo is `oncall-warden` (Warden), a separate repo with its own history. A one-way scrubbed export fills it. The private working repo, with its instance and its records, stays private, and nothing flows back from the public copy into it by itself.
