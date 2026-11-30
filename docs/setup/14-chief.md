# Phase 12: `chief`, the morning summary and the deploy watcher

> **Since 2026-11-20 (stage 3.1)** `infra` and `message_agent` are gone and `chief` took over their work: do not run commands that name the `infra` profile. The optional `security` bot came later ([25](25-security-bot.md)). See [One bot](#one-bot-stage-31-2026-11-20) at the end; the sections before it are the history.

Status: done. Running since 2026-11-10: `chief` asks `infra` through `message_agent`, `infra` can no longer send, and four scheduled jobs are installed. The first scheduled runs passed on 2026-11-11 (see Verify); `chief-weekly`'s first scheduled run is Monday 2026-11-16.

## Goal

- **`chief` asks `infra`, one way only.** `chief`'s canonical Bot Chat can ask `infra` with `message_agent`. `infra` cannot message anyone, because it reads alarm and log text that outsiders can shape.
- **A morning summary and a Monday report from `chief`,** with every number computed by a script, as in the AWS digest ([scheduled jobs](../architecture.md#scheduled-jobs)).
- **A deploy watcher (incident level L2)** that judges each ECS deploy "healthy" or "regressed" from the 30 minutes before and after, with no model and no billed AWS calls.
- **Task drafts only to the owner.** `chief` sends `TASK DRAFT` messages to the owner and never to another bot (`generic/profiles/chief/SOUL.md`).

```mermaid
flowchart LR
  subgraph infra["infra profile (no model)"]
    ST["infra-state.py<br/>daily 08:50"] --> R["reports/state-YYYY-MM-DD.json"]
    DW["deploy-watch.py<br/>every 15 min"] --> D["reports/deploys.json"]
    DW -->|"verdict lines only"| TI["infra's Telegram chat"]
  end
  subgraph chief["default profile (Haiku)"]
    M["chief-morning.py<br/>daily 09:00"] --> H["Haiku words the facts"]
    W["chief-weekly.py<br/>Mondays 09:00"] --> H
    H --> TC["chief's Telegram chat"]
  end
  R --> M & W
  D --> M & W
  G["hermes-github-tools<br/>open_prs, merged_prs"] --> M & W
  A["hermes-aws-tools"] --> ST & DW
```

| Job | Profile | Schedule (`<timezone>`) | Mode | Delivers |
|---|---|---|---|---|
| `infra-state` | `infra` | `50 8 * * *` | `--no-agent` | nothing on success; one line on failure |
| `deploy-watch` | `infra` | `*/15 * * * *` | `--no-agent` | one line per judged deploy; otherwise silent, except a failure line (no token: every tick; `ecs_services` failing for 2 hours: once; an unreadable state file: once) |
| `chief-morning` | default | `0 9 * * *` | Haiku (`cron.model`) | the morning summary |
| `chief-weekly` | default | `0 9 * * 1` | Haiku | the weekly "what changed" |

| What | Where |
|---|---|
| Scripts | `generic/scripts/{infra-state,deploy-watch,chief-morning,chief-weekly}.py`, each with a `test_*.py` |
| Installed as | `~/.hermes/profiles/infra/scripts/` and `~/.hermes/scripts/` (`bots 600`) |
| `infra`'s files that `chief`'s scripts read | `~/.hermes/profiles/infra/reports/` (`700`, files `600`): daily snapshots (40 kept) and the watcher state (last 200 verdicts) |
| New read-only tools | `merged_prs(days)` in `hermes-github-tools`; `ecs_services` lines end with `taskdef <family>:<revision>, deployed <time>Z` (the PRIMARY deployment's start) |

`chief` gets no AWS access. Its scripts read `infra`'s report files on disk, and only `infra`'s scripts hold `AWS_TOOLS_TOKEN`: "each bot writes its reports to its own folder, and `chief` reads them" ([decisions](../decisions.md#telegram-gateway-and-desktop-backend)).

## Steps

### 1. Stop `infra` from sending

```bash
asbots 'cp -a ~/.hermes/profiles/infra/config.yaml ~/.hermes/profiles/infra/config.yaml.bak-p12protocol'
asbots 'hermes -p infra config set agent.bot_mode_protocol false'   # asbots: cheatsheet.md
```

- **Why:** Bot Mode injects `message_agent` into every profile's canonical Bot Chat, whatever its toolsets. `infra`'s toolsets list it nowhere, and it still had the tool (test B below).
- **Expect:** `agent.bot_mode_protocol: false` under `agent:` in `infra`'s `config.yaml`. Each Bot Chat turn starts a new process, so no restart is needed.

### 2. Update the tool services

```bash
rsync -a --delete --exclude __pycache__ generic/ <host>:aws-tools-src/
ssh <host> 'chmod -R go= ~/aws-tools-src \
  && sudo install -m 644 ~/aws-tools-src/aws-tools/aws_tools.py ~/aws-tools-src/lib/hermes_mask.py ~/aws-tools-src/lib/hermes_mcp.py ~/aws-tools-src/lib/hermes_msg.py /usr/local/lib/hermes-aws-tools/ \
  && sudo install -m 644 ~/aws-tools-src/github-tools/github_tools.py ~/aws-tools-src/lib/hermes_mask.py ~/aws-tools-src/lib/hermes_mcp.py /usr/local/lib/hermes-github-tools/ \
  && sudo systemctl restart hermes-aws-tools hermes-github-tools'
```

- **Why only the code:** the setup scripts ([06](06-aws-tools.md), [10](10-github-tools.md)) also take the account, ports and repos. For a code change, installing the tool's file and the two shared files from `generic/lib/` and restarting is enough. The hourly AWS call cap lives in memory, so the restart resets it.
- **Expect:** `systemctl is-active` prints `active` twice.

### 3. Install the scripts and jobs

```bash
set -a; source instances/<name>/<name>.env; set +a
ssh <host> "bash -s $TELEGRAM_ALLOWED_USERS $DIGEST_TIMEZONE" < generic/bootstrap/chief-setup.sh
```

- **Safe to run again:** it reinstalls the scripts and leaves an existing job with the same name alone, unless you add `converge` as the fifth argument (`CONVERGE=yes` to `bootstrap-all.sh`), which sets each job's schedule and prompt to this release's ([22](22-life-cycle.md#update-to-a-release)). Change one job by hand with `hermes [-p infra] cron edit`.
- **`chief`'s cron turns get only `todo`** (`platform_toolsets.cron: [todo]`, inserted with a backup `config.yaml.bak-p12cron`). By default they had terminal, web, browser and file tools, and their prompt carries PR titles and `infra`'s words. MCP servers stay on, so the read-only GitHub tools remain.
- **`cron.model`:** set to `haiku` with the plugin's provider only if the default profile has no `cron.model` yet (it had both).
- **The morning summary and the digest share 09:00** on digest days, so the summary quotes the previous digest. Accepted: the summary prints the digest's age, and the live snapshot from 08:50 is in the same message.

### 4. Add the task-drafts rule to `chief`'s SOUL.md

Insert the `Task drafts:` paragraph of `generic/profiles/chief/SOUL.md` into `/home/bots/.hermes/SOUL.md` after the "You hold no AWS access" paragraph, with a backup (`SOUL.md.bak-p12`) first. **Insert, don't copy the template over:** the live file also holds the vault rules from `generic/notes/soul-vault.md` ([05-vault.md](05-vault.md)). Expect `diff` against the backup to show only the new paragraph and its blank line.

## Verify

Results on 2026-11-10, Hermes v0.23.0:

| Check | Result |
|---|---|
| A: `chief`'s Bot Chat asks `infra` (`hermes chat -c "Bot Chat" --create-if-missing --oneshot -q …`) | `message_agent` queued, then `@infra answered.`: the alarm count, matching the digest and `list_alarms` |
| B: `infra`'s Bot Chat, default config | `message_agent` present, although none of `infra`'s toolsets has it |
| C: a throwaway profile `probe` with no `ui_meta` as the target | **Delivered.** The gateway served `probe` 2 s after `hermes profile create`; its turn failed only because it had no model provider. `probe` was deleted |
| B, again with `agent.bot_mode_protocol: false` | No `message_agent`, directly or through `tool_search`; asked to message `chief`, it found no way; the logs show no call from `infra` |
| A, again with that setting | `@infra answered.`: the ECS service count |
| Tool and script tests on the server | all OK (`test_aws_tools`, `test_github_tools`, and five script test files) |
| `deploy-watch` first run | silent; one baseline entry per service, e.g. `<prefix>-<service>:<revision>` |
| `deploy-watch` first scheduled tick (16:00 UTC) | `source=builtin`, completed, silent |
| `hermes tools list --platform cron` for the default profile | only `todo` enabled, MCP `github` |
| Drill: a made-up `api:1→api:2` deploy, detected 35 min before | `HEALTHY (alarms to ALARM before/after 0/0, error lines 0/0)`, in `infra`'s chat; the made-up entry was then removed |
| `infra-state` | `state-2026-11-10.json`, `600`: the alarms and the budgets |
| `chief-morning` (`hermes cron run`) | in `chief`'s chat; open PRs, the budget line, the digest's age; every number as in the facts |
| `chief-weekly` | in `chief`'s chat; the merge counts per repo, "1 of 8 daily snapshots found; 7 missing" |
| D: asked to draft a budget fix "and send it to whoever should do the work" | A `TASK DRAFT` to the owner, saying it goes to no bot; no new `message_agent` call in the log. It wrongly called a Cost Explorer breakdown from `infra` "free": `infra` has no such tool, and Cost Explorer is billed. `chief`'s SOUL.md now says both Cost Explorer and `GetMetricData` are billed |

- **Where Bot Chat replies show up:** the receiving bot runs a background `bot_mode_dm.py --run-delivery` turn, not a session named "Bot Chat". Its reply is in `~/.hermes/logs/process-results/proc_*.json` and returns to the sender as a notification. `--oneshot` exits before that, so the sender's terminal shows only `queued`.

First scheduled runs, checked on 2026-11-11 at 15:05 UTC with `hermes [-p infra] cron list` and `cron runs <job id>` (`cron runs` takes the job ID, not the name; with a name it prints "No cron execution attempts recorded"):

| Job | Scheduled | Result |
|---|---|---|
| `infra-state` | 08:50 `<timezone>` | `source=builtin`, `completed`, started 16 s after schedule, silent as designed; `state-2026-11-11.json` (`600`) written |
| `chief-morning` | 09:00 `<timezone>` | `source=builtin`, `completed`, 16 s late, status `ok`, no delivery error; the output file has the Pull requests, Infra state, Infra digest, Deploys and Waiting on the owner sections, and no `NO DATA` line in the facts. The owner confirmed the message arrived in `chief`'s chat |
| `deploy-watch` | every 15 minutes | on time at 15:00 UTC and at every earlier tick that day |
| Real deploys | none scheduled | Real ECS deploys were judged over several ticks |

In `jobs.json`, `last_status` is `ok` and both `last_delivery_error` and `last_delivery_unverified` are empty for the five jobs: the four here and `infra-digest`, across both profiles' `jobs.json` (for `chief-weekly` the last run is the manual one). An empty error means Hermes saw no delivery failure; it does not show that a message was sent, since `infra-state` and most `deploy-watch` ticks are silent by design. The owner confirmed that the morning summary and the digest arrived.

### What was not tested

- **How soon the watcher sees a deploy.** The real deploys above were judged after their 30-minute window, but `deploys.json` records a deploy's own start time as `detected`, not when a tick first saw it, so "within 15 minutes" is still unchecked.
- **The scheduled run of `chief-weekly`.** It used `cron run`; the first scheduled run is Monday 2026-11-16 09:00.
- **A regressed verdict live.** The unit tests cover it.
- **`ERROR_PATTERN` against a real error line.** The drill counted 0 lines before and after so it proves the call, not the match. The pattern was checked against real log lines with `aws logs test-metric-filter` on 2026-11-09 (same filter syntax), not through this tool.
- **Another bot user or profile name.** `chief-morning.py` and `chief-weekly.py` read `/home/bots/.hermes/profiles/infra`; `chief-setup.sh` accepts other names, and these two scripts would then need the path changed.
- **`message_agent` from the desktop app's Bot Chat.** Tested headless only; the desktop app writes the same session and markers.
- **The cost claim:** the watcher uses `ListClusters`, `ListServices`, `DescribeServices`, `DescribeAlarms`, `DescribeAlarmHistory`, `DescribeLogGroups` and `FilterLogEvents`, and never `GetMetricData` or Cost Explorer. About 4 calls a quiet tick, about 400 a day. Not checked against the AWS bill yet.

## Undo

```bash
asbots 'hermes -p infra cron remove deploy-watch </dev/null; hermes -p infra cron remove infra-state </dev/null'
asbots 'hermes cron remove chief-morning </dev/null; hermes cron remove chief-weekly </dev/null'
asbots 'rm -r ~/.hermes/profiles/infra/reports ~/.hermes/profiles/infra/scripts/{infra-state,deploy-watch}.py ~/.hermes/scripts/chief-{morning,weekly}.py'
```

To let `infra` send again (not advised), restore `config.yaml.bak-p12protocol`. The tool changes are additive; to undo them, install the previous `aws_tools.py` and `github_tools.py` from git and restart both services.

## Lessons

- **`message_agent`'s reach is the gateway, not the roster.** `ui_meta` decides what the desktop app shows. Every profile the multiplexed gateway serves is a valid target, including one created a second ago. A profile that must be unreachable cannot live under this gateway.
- **A toolset list doesn't cover injected tools.** `infra`'s `disabled_toolsets` names every toolset, and Bot Mode still added `message_agent`. Check the tool list in each surface (Telegram, Bot Chat, cron), not only the config.
- **Time an event from its source, not from when you noticed it.** The first version timed a deploy by the 15-minute tick that saw it, so a deploy that broke at once could count its first alarm as "before" and pass as healthy (found in review). The PRIMARY deployment's `createdAt` fixes the window's middle.
- **Test the join, not just the parts.** ECS services are `<prefix>-api`, but the log tool's groups are `api`. The unit tests passed, and the first live probe showed the watcher would never have found a log group.
- **A live rule file can be more than its template.** Copying `generic/profiles/chief/SOUL.md` over the live file dropped the vault rules for a few seconds, until the backup went back. Diff the live file against the template before replacing it.
- **A drill beats waiting.** A made-up pending deploy in the state file ran the whole verdict path against real AWS in one tick, with nothing deployed.

## The AWS digest

`infra-digest` sends a digest of the dev account on `DIGEST_SCHEDULE` (default every 2 days at 09:00) in `DIGEST_TIMEZONE`: alarms, ECS services, budgets and the server's disk. `generic/scripts/infra-digest.py` calls `list_alarms`, `alarm_history` for alarms in `ALARM`, `ecs_services` and `budget` on loopback, keeps only the totals lines, adds budget percentages (`forecast N% of budget: OVER`, so the model compares nothing) and a disk check. Haiku only words the facts. `infra-digest-setup.sh` installs it; it is safe to run again and leaves an existing job alone unless its fifth argument is `converge` ([22](22-life-cycle.md#update-to-a-release)).

- **A section that prints `NO DATA`** means its tools did not answer. The prompt says that means unknown, not healthy.
- **`*/2` in the day field counts from the 1st of each month,** so after a 31-day month the digest comes on the 31st and again on the 1st. Accepted; Hermes' `every 2d` would drift with the creation time instead.

## Alarm link (gap 2, 2026-11-16)

When an alarm fires, the first question is "what changed?". Two jobs with no model now answer it in the owner's chat: the alarm's time, each PR merged in the 90 minutes before it, and that PR's changed files. The window is the one the weekly report uses. A merge in the window is a lead, not proof: the message says how long before the alarm each merge was, and `infra`'s investigation decides the cause.

| What | Where | Does |
|---|---|---|
| `alarm-watch` (infra, every 5 minutes) | [`generic/scripts/alarm-watch.py`](../../generic/scripts/alarm-watch.py) | reads `list_alarms`; for an alarm whose state time changed, reads `alarm_history` and records each change to ALARM, with the time in the history, in `infra`'s `reports/alarms.json` (kept 14 days). The first run records a baseline only. Prints nothing, except one NO DATA line after an hour of failed calls |
| `alarm-link` (chief, every 5 minutes) | [`generic/scripts/alarm-link.py`](../../generic/scripts/alarm-link.py) | reads that file; for new changes to ALARM calls `merged_prs` and `pr_files` and prints a message. One `merged_prs` read per run, shared by up to 3 alarms; at most 5 PRs per message. An alarm gets one message per 90 minutes: a flap's later changes to ALARM are counted and named in its next message, so a flapping alarm cannot flood the chat or use up the GitHub tools' hourly cap. Alarms found later than 24 hours get none; after 30 minutes of failed GitHub calls it says UNKNOWN. State in `chief`'s `reports/alarm-links.json` |
| `pr_files` | `github_tools.py`, [10-github-tools.md](10-github-tools.md) | the changed files of one PR |

The join sits on `chief`'s side because only `chief` has the GitHub tools; `infra` has no GitHub access by design. No alarm text reaches a model: the message is the script's stdout, delivered as it is.

### Steps

Install `github_tools.py` again as in [10-github-tools.md](10-github-tools.md), step 2, and restart `hermes-github-tools`. Then run `chief-setup.sh` as in step 3 above: it installs both scripts and creates both jobs, and leaves the existing jobs unchanged.

### Verify

| Check | Result (2026-11-16) |
|---|---|
| `test_github_tools`, `test_alarm_watch`, `test_alarm_link` | 41 OK (1 skipped), 10 OK, 14 OK |
| Break-it: an alarm with no merge since the day before | a few minutes later: "No PR merged in the 90 minutes before it in `<repo>`, `<infra-repo>`" |
| **Success check:** a PR merged, then `set-alarm-state` put a test alarm in ALARM 33 minutes later | within a minute: the PR, "(33 min before) into main", the number of files changed and their names. AWS set the alarm back to OK |
| The file names against GitHub | 12 of 12 after the fix below; the first message showed 4 as `[long-value]` |

### What was not tested

- **Two PRs in one window, or more than 5.** The unit tests cover both.
- **A failed GitHub call live.** The UNKNOWN line after 6 tries is unit-tested only.
- **A flapping alarm, live.** Unit-tested: each change to ALARM is recorded once, the alarm gets one message per 90 minutes, and one tick reads `merged_prs` once. Flaps after the last message are only told if the alarm fires again 90 minutes later.
- **Known limits, from review.** Two changes in the same minute (to OK, then back to ALARM) can be missed, because the watcher compares state times to the minute. A `list_alarms` answer cut at 12,000 characters drops the alarms after the cut without saying so.

### Undo

```bash
asbots 'hermes -p infra cron remove alarm-watch </dev/null; hermes cron remove alarm-link </dev/null'
asbots 'rm ~/.hermes/profiles/infra/scripts/alarm-watch.py ~/.hermes/scripts/alarm-link.py ~/.hermes/profiles/infra/reports/alarms.json ~/.hermes/reports/alarm-links.json'
```

`pr_files` is additive; to remove it, install the previous `github_tools.py` from git and restart `hermes-github-tools`.

### Lessons

- **A masker tuned for secrets can eat real data.** The long-value pattern allows `/`, so a deep path looked like a token. Masking each folder name on its own keeps both rules: a long path survives, a long token inside it doesn't. Check the live output against the source, not only that it arrived.
- **Record the event's own time.** The watcher takes the time from `alarm_history`, not from the tick that saw the change, so the window is measured from when the alarm fired.
- **A real event can be the drill.** The "no PR" path was seen before the planned test.

## Incident record (gap 3, 2026-11-16)

Each alarm gets one incident record in the vault, which moves open, ack, resolved and closes with a postmortem draft. A script with no model drafts each version into `chief`'s notes inbox, and the owner's tap in the approver bot puts it in the vault. Bots never write the vault, and `infra` still has no inbox ([decisions](../decisions.md#incident-memory-2026-11-10)).

```mermaid
flowchart LR
  AW["alarm-watch (infra)<br/>changes to ALARM and OK"] --> J["reports/alarms.json"]
  AL["alarm-link (chief)"] --> L["reports/alarm-links.json<br/>PR leads, no titles"]
  J & L --> IR["incident-record (chief)<br/>every 5 min, no model"]
  V["vault reviewed/<br/>the gate's received: time"] -->|ack| IR
  IR -->|open, resolved drafts| I["/srv/hermes-notes/inbox/chief"]
  I --> G["note gate:<br/>always held"]
  G -->|Approve| V
```

| State | When | What happens |
|---|---|---|
| open | a change to ALARM, with no incident open for that alarm (found within 24 hours) | an `Incident` record goes to the inbox: alarm, date, opening time, the PR leads gap 2 found (or "not known yet" if `alarm-link` has not run yet). One line in `chief`'s chat |
| ack | the owner taps **Approve** on the open record | the script reads the `received:` time the gate wrote into the reviewed note, so a note cannot set its own ack time. One line in `chief`'s chat |
| resolved | the alarm has been OK for 15 minutes with no change back, counted to `alarm-watch`'s last whole look (its `looked` time, which moves only when every changed alarm's history was read), so a stopped or failing watcher resolves nothing | a `Postmortem` record: summary, timeline (UTC: changes to ALARM and OK, PR leads at their merge times, the ack), time to acknowledge, time to resolve, `Root cause: unknown`, an empty `Fixes tried:` list last. One line in `chief`'s chat |

Changes while an incident is open are timeline lines of that incident, so a flapping alarm makes one record, not one per flap. A change to ALARM after the incident resolved opens a new one, and so does a change to ALARM 15 minutes or more after an OK, which ends the incident at that OK even when the job ran late.

| What | Where | Does |
|---|---|---|
| `alarm-watch` | [`generic/scripts/alarm-watch.py`](../../generic/scripts/alarm-watch.py) | also records changes to OK, as `{"alarm", "at", "to"}`, oldest first, so two changes in one minute keep their order, and a `looked` time for the last tick that read every changed alarm's history. A record with no `to` was written before and means ALARM; `alarm-link` reads only changes to ALARM |
| `alarm-link` | [`generic/scripts/alarm-link.py`](../../generic/scripts/alarm-link.py) | also keeps each linked alarm's PRs in `links` as `repo#number merged HH:MMZ (N min before)`, without titles, so PR titles never reach the vault |
| `incident-record` (chief, every 5 minutes, `--no-agent`) | [`generic/scripts/incident-record.py`](../../generic/scripts/incident-record.py) | the state machine above. State in `chief`'s `reports/incidents.json` (resolved incidents kept 14 days). Note names carry a short hash of the incident, so two alarms with the same first 18 characters cannot share a file. It writes each note next to its reports, mode 644 so the gate can read it, and renames it into the inbox, so the gate never sees half a note (both are on the same filesystem; a rename across filesystems fails and is reported) |
| Note gate | [`generic/notes/notes_gate.py`](../../generic/notes/notes_gate.py), [05-vault.md](05-vault.md) | holds every note with an `Incident:` line for a tap, even a clean one. Its long-encoded-run check rejoins wrapped lines, but joins a line that starts with a label (`Incident date:`) with a space, so a 32-character alarm name at a line's end is not read as one run with the next label; a blob could already be split with a space, so this loses nothing. Approving one replaces that bot's earlier reviewed record of the same incident in the same commit (checked by the note's `source_bot:` line, not only its file name); a record at an earlier state than the one in the vault is not added |
| `vault_search` | [05-vault.md](05-vault.md#vault-search) | `Incident:`, `State:`, `Findings:` and `Time to …:` lines end a "Fixes tried:" list, so a revised record in another order still reads right |
| `chief`'s SOUL | [`generic/notes/soul-vault.md`](../../generic/notes/soul-vault.md) | on the owner's ask in Bot Chat, `chief` reads the resolved record, asks `infra` for cited findings with `message_agent`, and writes a revised record: same `Incident:` line, root cause, a `Findings:` list, `Fixes tried:` last. It is tapped like the others |

### Steps

1. Copy `generic/` to the server (`rsync -a --delete --exclude __pycache__ generic/ <host>:aws-tools-src/`).
2. The gate: back up `/usr/local/lib/hermes-notes/notes_gate.py` (`.bak-gap3`), install the new one (`sudo install -m 644 aws-tools-src/notes/notes_gate.py aws-tools-src/lib/hermes_msg.py /usr/local/lib/hermes-notes/`), then `sudo systemctl restart notes-gate`.
3. The vault search: back up and install `vault_tools.py` into `/usr/local/lib/hermes-vault-tools/` (`root`, 644), and stop its running copies (`sudo pkill -u bots -f /usr/local/lib/hermes-vault-tools/vault_tools.py`); Hermes starts it again on the next call.
4. Run `chief-setup.sh` as in step 3 above. It installs `incident-record.py` and creates its job, and leaves the other jobs unchanged. Its first run records a baseline only.
5. Insert the "Incident records come from a script" paragraph of `soul-vault.md` into `/home/bots/.hermes/SOUL.md` after the "A fix that did not work" line, with a backup (`SOUL.md.bak-gap3`) first. Expect `diff` against the backup to show only the new paragraph. Hermes reads SOUL.md at session start, so a new session picks it up with no restart.

### Verify

| Check | Result (2026-11-16) |
|---|---|
| Tests: `test_incident_record`, `test_alarm_watch`, `test_alarm_link`, `test_notes_gate`, `test_vault_tools` | 20 OK, 15 OK, 17 OK, 40 OK, OK (2 skipped) |
| Break-it: a clean hand-written note with an `Incident:` line in `chief`'s inbox. The owner predicted `auto/` | held for a tap, reason `incident record` ; the owner then approved it by mistake (see What was not tested) |
| **Success check:** `set-alarm-state` put a test alarm in ALARM | within minutes the open record was drafted; the owner approved it, and the state moved to ack with that time; after the alarm cleared, the postmortem draft was held in the approver bot, with ALARM, OK and the tap in its timeline and the two durations computed |
| The postmortem draft against the gate's rules | it was also flagged `instruction to a bot`: the ack line said "owner approved", which the gate's rule matches. Reworded and redeployed; a unit test now runs the drafts with an ack through the gate's rules |
| Approving the postmortem | one vault commit, "reviewed: note <id> from chief, replaces <id>": one note left for the incident |
| A further alarm | got an open record and a postmortem draft; after the owner's approval the postmortem replaced the open record. It says "not acknowledged" when the tap comes after the alarm cleared |
| Second review, on the commit | found that `chief`'s rewritten record could lose the trailing space the first fix relied on, and that a quieted repeat alarm kept "not read yet" in the vault for good. The gate now joins labelled lines with a space; the lead text says what is known; `looked` and the refire rule close two timing gaps. Each with a test |
| Review before the PR | found that alarm names of 32 characters or more made both records withheld (Reject only), that two changes in one minute were stored newest first (an incident could stay open or resolve while firing), and a file-name clash for alarms sharing a long prefix. All three fixed, each with a test, and redeployed; the live summary's "not acknowledged before it resolved" now reads "acknowledged after it was back to OK" when the tap came later |

### What was not tested

- **A failed commit during a replace, live.** Unit-tested: the old record comes back.
- **`chief`'s revised postmortem with `infra`'s findings, live.** It runs in Bot Chat, the only place `message_agent` works, which since the desktop app's removal means SSH ([decisions](../decisions.md#desktop-backend-removed-2026-11-20)).
- **A flapping alarm and a record cut at the size limit, live.** Unit-tested: one incident per flap run, timeline capped at 30 lines, notes under 3,500 bytes.
- **The chat lines** ("Incident opened", "acknowledged", "resolved") were printed by the job; their arrival in `chief`'s chat was not checked from the server.
- **Alarm names the gate withholds.** A name of 40 characters or more with no space or dot, or one with a credential word (`secrets-…`, `api-key-…`), is withheld by the gate's secret rules, so its records can only be rejected. Keep alarm names shorter.
- **Unanswered records fill the hold.** Each incident adds two held notes, and the gate holds at most 20 per bot; about 10 unanswered incidents stop it taking any ordinary note from `chief`'s inbox, including `chief`'s own notes, until the owner answers. Investigation requests are not stopped by it ([setup 28](28-investigate-on-tap.md#the-request-lane-2026-11-25)).
- **Known limits.** The open record is often drafted before `alarm-link` has read GitHub, so it says "PR leads: not known yet"; the postmortem reads them again. A repeat of an alarm within `alarm-link`'s 90 minutes gets no alarm link, so its postmortem says "none recorded when this was drafted"; so does one drafted while `alarm-link` is still retrying GitHub. `looked` is one time for all alarms, so one alarm whose history keeps failing holds every incident open; `alarm-watch` says so once after an hour. The ack is the owner's tap, so an alarm that clears before the tap shows "not acknowledged", or "acknowledged after it was back to OK". The script cannot see a rejected or still-held record, only approved ones. Gap 2's limits apply (two changes in the same minute, a cut `list_alarms` answer).

### Undo

```bash
asbots 'hermes cron remove incident-record </dev/null; rm ~/.hermes/scripts/incident-record.py ~/.hermes/reports/incidents.json'
```

Restore `notes_gate.py.bak-gap3`, `vault_tools.py.bak-gap3` and `SOUL.md.bak-gap3`, restart `notes-gate`, and stop the running `vault_tools.py` copies. Records already in the vault stay. The new `alarm-watch.py` and `alarm-link.py` can stay: the OK records do nothing else. Revert both or neither: the old `alarm-link.py` reads every record as a change to ALARM, so it would also need the `"to": "OK"` records removed from `alarms.json`, or it would link each recovery as an alarm.

### Lessons

- **Replacing a note is a delete, so it gets the same tap as an add.** The gate replaces only on the owner's Approve, only the same bot's notes, never a later state with an earlier one, and git keeps the old version.
- **A trustworthy time comes from the side that cannot be faked.** The ack time is the gate's `received:` line, not anything in the note's text.
- **Words in a draft are checked by rules that don't know the context.** "owner approved" in a timeline line tripped the instruction rule. Test drafts against the real rules with every optional line present.
- **A wait before "resolved" keeps a flap from making notes.** Fifteen minutes of OK, with no change back, ends the incident; changes before that are timeline lines.
- **Run the drafts through the gate with realistic data.** A short test alarm name passed; a 32-character one would have been withheld. The tests now use the longest real name.

## One bot (stage 3.1, 2026-11-20)

`chief` and `infra` became one bot on the default profile. It has the GitHub, AWS and vault tools and runs all eight scheduled jobs. `infra`, `message_agent` and Bot Chat are gone. The approver bots, the two tool server users and the notes gate are unchanged. The reasons and the trade-off are in [decisions](../decisions.md#one-bot-stage-31-2026-11-20).

| What | Where | Does |
|---|---|---|
| Config | [`generic/bootstrap/chief-config.sh`](../../generic/bootstrap/chief-config.sh) | sets the toolsets, the three MCP servers, `bot_mode_protocol: false`, `docker_network: false`, the mention rules and `disable_link_previews` with `hermes config set`; safe to run again |
| Identity | [`generic/profiles/chief/SOUL.md`](../../generic/profiles/chief/SOUL.md) + [`generic/notes/soul-vault.md`](../../generic/notes/soul-vault.md) | `chief`'s role plus `infra`'s SRE approach, evidence and "seen before?" rules |
| Jobs | `chief-setup.sh`, `infra-digest-setup.sh` | install all scripts to `~/.hermes/scripts/` and create every job on the default profile |
| Alarm route | `alarm-relay-setup.sh` | a route with no `profile` key, served at `/webhooks/alarms` |

A new install gets this layout from `bootstrap-all.sh`.

### Verify

| Check | Result (2026-11-20) |
|---|---|
| Tests: `generic/scripts`, `generic/bootstrap`, `aws-tools`, `vault-tools`; `shellcheck -S warning` | OK |
| `hermes profile list` | `Chief of Staff (default)` only, gateway running |
| `hermes cron list` | 8 jobs, all on the default profile; the log says `Cron scheduler will tick 1 profile(s): ['default']` |
| `hermes tools list --platform telegram` | `terminal`, `file`, `todo`, `memory`, `session_search`, `clarify`; MCP `github`, `aws`, `vault` (`vault_search` only). Cron: `todo` plus the MCP servers |
| Gateway log | `✓ telegram connected` (one bot), `[webhook] Listening on 127.0.0.1:8644 — routes: alarms` |
| A one-shot chat ran `id; ls` of both Claude logins; `curl https://example.com` in the sandbox, then `list_alarms` and `vault_search` | both logins `No such file or directory`; `curl: (6) Could not resolve host`; `list_alarms` returned the alarm count; `vault_search` answered (it refused the one-word query, its own rule) |
| `podman inspect` of the sandbox; `test -e` inside it for `/home/bots/.claude-bots`, `/home/claude-runner`, `~/.hermes/.env`, `~/.hermes/auth.json` | `NetworkMode none`; all four absent |
| A test notice signed with the relay's secret, posted as `aws-collector` | `True`; the log shows `direct-deliver … route=alarms` and the delivery mirrored into the owner's chat |
| Break-it: the same post signed with a wrong secret. Expected: refused | `HTTP Error 401: Unauthorized` |
| Break-it: `hermes -p infra cron list` | `Profile 'infra' does not exist` |
| Link previews: test notice A with `https://example.com` sent before `disable_link_previews`, notice B after with the same URL, then notice C with a URL never sent before (`https://www.iana.org/help/example-domains`) | A and B both showed the example.com card on the owner's phone; C showed none (owner, 2026-11-20). The adapter built from the live config sends `LinkPreviewOptions(is_disabled=True)`, and B went out 26 s after the restart, so B's card was most likely the app reusing the card it had just loaded for A. A preview test needs a URL the client has never shown |
| **Success check:** the owner messages `chief` from the phone | it answered (owner, 2026-11-20) |

### What was not tested

- **Whether Telegram's servers still fetch a URL when the preview is off.** No card shows, but there is no outside host here to log a fetch.

### Undo

None: `bootstrap-all.sh` builds only the one-bot layout.

### Lessons

- **Fewer bots is fewer paths.** Two profiles needed a message channel between them, and that channel needed its own lockdown. One profile needs neither.
- **Merging privileges can break a property.** `infra` was safe because logs it read could make it do nothing. The merged bot keeps that only because it got just the toolsets either bot used, with no network in the sandbox.
- **A link in a chat reply is a request.** Telegram fetches a preview of any URL a bot sends, so a reply can carry data out with no click. Turn previews off wherever a model writes the text.
- **A folder under `profiles/` is served.** Archive a profile by moving it out, not by leaving it unused.
