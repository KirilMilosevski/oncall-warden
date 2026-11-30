# Phase 4, the rest: read-only AWS tools

> **Since 2026-11-20 (stage 3.1)** the `infra` bot named below is merged into `chief` ([14](14-chief.md#one-bot-stage-31-2026-11-20)). The tool server, its user and its key are as described.

Status: running since 2026-11-09, serving `chief`. The key and the live policy checks date from 2026-11-08.

## Goal

The `infra` bot can read the dev AWS account, but it never holds the key. The read-only tools run on the host as `aws-collector`, the only user that can read the key. The bot's gateway calls them over MCP on `127.0.0.1` with a bearer token. The IAM user behind the key can read only, only from the VPS address, and only calls inside the free tier.

```mermaid
flowchart LR
  B["infra sandbox<br/>no network"] -.-x K["/etc/hermes-aws-tools/credentials<br/>root:aws-collector 640"]
  G["infra gateway<br/>(bots)"] -->|MCP, bearer token,<br/>127.0.0.1:47321| T["hermes-aws-tools<br/>(aws-collector)"]
  T -->|reads| K
  T -->|read-only, free tier,<br/>VPS address only| A["Dev AWS account"]
```

| Path | Owner, mode | Holds |
|---|---|---|
| `/usr/local/lib/hermes-aws-tools/` | `root`, `755` | `aws_tools.py`, the lock file, a venv |
| `/etc/hermes-aws-tools/` | `root:aws-collector`, `750` | the two files below |
| `/etc/hermes-aws-tools/credentials` | `root:aws-collector`, `640` | the tool server's access key |
| `/etc/hermes-aws-tools/tools.env` | `root:aws-collector`, `640` | account ID, name prefix, port, budget names; the token and webhook lines later |
| `/var/log/hermes-aws-tools/calls.jsonl` | `aws-collector`, `640` | one line per AWS call: time, source, operation, outcome; rotated daily, 14 days kept (`/etc/logrotate.d/hermes-aws-tools`) |

The IAM user and its policy come from the AWS module ([20](20-aws-terraform.md)). The module does not create a budget: if you want the budget tool, make a budget in AWS and list its name in `AWS_TOOLS_BUDGETS` and in the module's `budget_names`; otherwise leave both empty. That user starts with no access key.

## Steps

### 1. Copy the template to the server

```bash
rsync -a --delete --exclude __pycache__ generic/ <host>:aws-tools-src/
ssh <host> 'chmod -R go= ~/aws-tools-src'
```

- **Why not `/tmp`:** root runs the script and installs the code from this folder. Any user can create a folder under `/tmp` first, so a bot that escaped its sandbox could swap the files and get root. The setup script refuses a folder that is not mode 700, or whose files are not owned by root or the sudo user, or that others can write to.

### 2. Install the tools

```bash
ssh <host> "sudo AWS_TOOLS_SRC=\$HOME/aws-tools-src AWS_ACCOUNT_ID=<account-id> \
  AWS_TOOLS_NAME_PREFIX=<project>-<env> AWS_TOOLS_PORT=47321 \
  AWS_TOOLS_BUDGETS=<project>-<env>-cost-cap,<project>-<env>-usage-alert \
  bash \$HOME/aws-tools-src/bootstrap/aws-tools-setup.sh"
```

- This creates `aws-collector` as a system user with no home and a `nologin` shell, so nobody can log in as it.
- It installs `aws_tools.py` with `hermes_mask.py` and `hermes_mcp.py` beside it. `hermes_mask.py` is the one mask the AWS, GitHub and vault tools and the coder gate share. `hermes_mcp.py` holds what the AWS and GitHub tools share: the token guard, the hourly call cap and the result clip. Both are in `generic/lib/`, and the tool imports them from its own folder.
- It builds a venv and installs packages with `--require-hashes`, so pip refuses any package that isn't in the lock file with the same hash.
- It creates the folder and files in the table above, and the systemd unit, which it doesn't enable.
- It reserves the port with `net.ipv4.ip_local_reserved_ports`. The port sits in the ephemeral range, where the bot user may reach loopback, so the kernel must not hand it out as a source port.
- Safe to run again. Running it again updates the code and the `tools.env` lines, and keeps the credentials.
- `MASK_IDENTIFIERS=yes` in the instance file (the bootstrap passes it on) writes `HERMES_MASK_IDENTIFIERS=1` to `tools.env`, and the GitHub tools and the vault search get the same value. The shared mask then replaces every 12-digit account ID with `[account]` and every ARN's account and resource name (`arn:aws:sqs:eu-west-1:[account]:[name]`) before tool output or a relayed alarm reaches the model. A bare resource name stays, because the bot passes names back to its tools. It is off by default. After changing the flag, restart `hermes-aws-tools`, `hermes-github-tools` and the gateway: the setup scripts only reload systemd, and the services read the flag at start.
- The `debconf: unable to initialize frontend` lines come from apt running without a terminal. They're harmless.

### 3. The owner creates the key (real terminal, not logged)

```bash
bash generic/bootstrap/aws-tools-key.sh <host> <aws-profile> <iam-user>
```

`<iam-user>` is the AWS module's `collector_user` output, `<prefix>-hermes-collector`.

The script first checks that it can write `/etc/hermes-aws-tools` on the server through `sudo`, and refuses to run if the user already has a key. `aws iam create-access-key` sends its output over a pipe to the server, which writes the file as `root:aws-collector 640`. The script prints only the last four characters of the key ID. The key never appears on screen, in a log or on the Mac's disk.

### 4. Start the service (phase 5)

`generic/bootstrap/aws-tools-token.sh` generates `AWS_TOOLS_TOKEN` on the server and writes it to `tools.env` and to the bot's `.env`. Then run `sudo systemctl enable --now hermes-aws-tools`. Without the token, or with one shorter than 32 characters, the service refuses to start, and `Restart=always` retries it every 30 seconds.

The bot's limited toolsets are set by `generic/bootstrap/chief-config.sh`. Before the alarm relay starts (phase 5, part 2), these are still needed:

- **Done (2026-11-09, [08-alarm-relay.md](08-alarm-relay.md)):** the alarm topic's policy was checked (CloudWatch and EventBridge from this account only), and the queue has a dead-letter queue after 20 receives.
- **Done (2026-11-09):** log rotation for `calls.jsonl`, a 32-character minimum for the token, and `MemoryMax=160M`, about twice the 80 MiB peak measured with every tool called once and three `recent_logs` searches that each read all 5 pages. The hourly cap lives in memory, so a restart resets it.

| Hardening check (2026-11-09) | Result |
|---|---|
| `logrotate -d /etc/logrotate.d/hermes-aws-tools` | `rotating pattern ... after 1 days (14 rotations)`, no errors |
| `logrotate -f`, then a question to Infra | old lines in `calls.jsonl.1`; new calls went to the new `calls.jsonl` (`aws-collector`, `640`) |
| A one-off copy as `aws-collector` with a 3-character token | `AWS_TOOLS_TOKEN is shorter than 32 characters; refusing to start`, exit 1 |
| Every tool over loopback under `MemoryMax=160M` | all answered; peak 77 MiB, no restart |

## Verify

Run as `aws-collector` with the real key, using only the key file and no other config:

```bash
sudo -u aws-collector env -i AWS_SHARED_CREDENTIALS_FILE=/etc/hermes-aws-tools/credentials \
  AWS_CONFIG_FILE=/dev/null /usr/local/lib/hermes-aws-tools/venv/bin/python -I <check-script>
```

Results on 2026-11-08 from the VPS:

| Call | Expected | Result |
|---|---|---|
| `sts GetCallerIdentity` | allowed | `user/hermes-collector/<iam-user>` |
| `cloudwatch DescribeAlarms` | allowed | OK |
| `logs FilterLogEvents` on `/ecs/<project>-<env>/<service>` | allowed | OK. The policy covers every dev ECS log group (`/ecs/<project>-<env>/*`) |
| `cloudwatch GetMetricStatistics` | allowed | OK |
| `budgets DescribeBudget` for each budget, by name | allowed | OK |
| `budgets DescribeBudgets` (list all) | unknown | `AccessDeniedException`, so the tool reads budgets by name |
| `logs FilterLogEvents` on a group outside `/ecs/<project>-<env>/` | denied | `AccessDeniedException` |
| `cloudwatch GetMetricData` (billed) | denied | `AccessDenied` |
| `ce GetCostAndUsage` (billed) | denied | `AccessDeniedException` |
| `secretsmanager GetSecretValue` | denied | `AccessDeniedException` |
| `logs DeleteLogGroup` on a group that doesn't exist | denied | `AccessDeniedException` |
| `iam CreateUser` | denied | `AccessDenied` |
| `cat` of the key file as `bots` | denied | `Permission denied` |
| `cloudwatch DescribeAlarms` from the Mac, with the same key | denied | `AccessDenied ... with an explicit deny` (`DenyOutsideVps`) |

For the call from the Mac, `ssh <host> "sudo cat /etc/hermes-aws-tools/credentials"` was piped into a single `aws` process as environment variables, with `AWS_PROFILE` unset and the config files set to `/dev/null`. The key never touched the Mac's disk or screen, and existed only for that one command (the owner's choice, 2026-11-08). Each write test targets something that doesn't exist, so it would change nothing even if a policy mistake allowed it. The installed tools also ran once against the real account: `budget`, `list_alarms`, `ecs_services` and `log_groups` returned real data. The unit tests passed in the server's venv (18 tests).

### What was not tested

- The MCP server itself, the bearer token, and the hourly cap against real AWS. Those wait for phase 5.

## Scaling activity (asg_activity)

`asg_activity(group, count)` returns the last scaling activities (max 20, newest first) of one Auto Scaling group: UTC time, status, description, cause text and status message, masked like the other tools. The group name must start with the dev prefix, so the tool cannot read other groups. It needs one extra IAM action (a user with AWS's `ViewOnlyAccess` already has it), `autoscaling:DescribeScalingActivities` (resource `*`; the action takes no resource limits), in `generic/terraform/aws/policies.tf`. `test_iam_policy.py` keeps the policy and the code's calls equal. Where the policy does not allow it, AWS refuses the call and the tool says "AWS refused this call: the bot's IAM policy does not allow it" (AWS's own text names the account and is never passed on).

## A window for an old alarm (the `end` argument)

`metric` and `asg_activity` take an optional `end`, an ISO time such as `2026-01-02T10:15:00Z` (no zone means UTC; empty means now). `metric` then reads its hours up to `end`, at one-minute points for windows up to 4 hours, so a notice from three days ago gets its own hour and not today's. `asg_activity` reads up to 300 activities (3 pages) and shows the ones at or before `end`, and says how far it read when none that old turned up. A time in the future is cut to now, and a time more than 336 hours back is refused before any AWS call, as is text that is not a time. No IAM change: both calls were already allowed. If your infrastructure counts an event with an EventBridge rule, for example an EC2 event rule, read it with `metric AWS/Events TriggeredRules` and that rule's `RuleName`, statistic Sum, up to the alarm's time.

## Computed totals

The list tools put the counts the code computed on the first line, where `clip()` can't cut them: per cluster for `ecs_services` ("M services, N running as desired (S of them scaled to 0), K not: <names>"), per state for `list_alarms` (metric alarms only), and "at least N ..., more exist" wherever a list stops early, so a page size is never read as a total. `ecs_services` and `list_alarms` follow pagination for up to 5 pages before counting.

## Evidence in every answer

Every statement of fact in `chief`'s answers ends with its source in square brackets: the tool and the line's UTC time as the tool printed it. A guess says "likely" and cites what it rests on, and a statement nothing supports ends with `[no evidence]` plus the tool call that would check it. The rule is in the prompt; the tools only print the fields it cites.

| What | Where | Change |
|---|---|---|
| Citation rule | [`generic/profiles/chief/SOUL.md`](../../generic/profiles/chief/SOUL.md), Evidence | cite tool and time, copy the line's own words, never make up a time, `[no evidence]` when nothing supports it |
| Log lines | `recent_logs` in `aws_tools.py` | each line starts `MM-DD HH:MM:SSZ`; a search spans up to a day, so a time alone was ambiguous; a cut log starts on a whole line, so its first time can be cited |
| Metrics | `metric` in `aws_tools.py` | the summary line names its statistic and gives the time of the min, the max and the last value: `Maximum: min 4.2 at …, max 91.5 at 2026-01-02 10:15Z, last …` |

Examples: `[recent_logs api 01-02 10:15:30Z]`, `[metric AWS/ECS CPUUtilization Maximum: max 91.5 at 2026-01-02 10:15Z]`, `[alarm_history <alarm> 2026-01-02 10:10Z]`, `[ecs_services api 2026-01-02 10:16Z]`, `[vault auto/<note>.md]`.

`deploy-watch.py` ([14](14-chief.md)) reads the time at the start of each log line, so reinstall it whenever `recent_logs` changes what it prints: an old copy silently counts 0 error lines on every deploy.

Limits: nothing in code rejects an answer without citations, and a citation can point at a real line that does not support the claim. A sampled check found 6 of 6 citations real, and one CPU figure taken from the Maximum where the Average was much lower, which is why the metric line names its statistic.

## Undo

```bash
aws iam list-access-keys --profile <aws-profile> --user-name <iam-user>
aws iam delete-access-key --profile <aws-profile> --user-name <iam-user> --access-key-id <id>
```

On the server, run `sudo systemctl disable --now hermes-aws-tools`, then remove `/etc/systemd/system/hermes-aws-tools.service`, `/etc/sysctl.d/60-hermes-aws-tools.conf`, `/etc/hermes-aws-tools`, `/usr/local/lib/hermes-aws-tools` and `/var/log/hermes-aws-tools`, and finally run `sudo userdel aws-collector`. Deleting the key is the one-step revoke. The IAM user and its policy stay until you remove them where you created them.

## Lessons

- AWS refuses `DescribeBudgets` under a policy that allows `budgets:ViewBudget` on named budgets only. Listing needs access to all budgets, so the tool reads each budget by name instead (`AWS_TOOLS_BUDGETS`).
- EC2 checks an instance ID's format before it checks permissions, even with `DryRun`, so a fake ID returns `InvalidInstanceID.Malformed` and proves nothing about IAM. Use a write against a missing resource in a service that checks permissions first, such as `logs DeleteLogGroup`.
- `FilterLogEvents` can return a partial or empty page while more lines exist. `recent_logs` asks for full pages (10,000 events), follows `nextToken` for up to 5 pages and keeps the newest lines read. If it stops early, it names the last time it read, so a busy log is never reported as empty or as more recent than it is.
- A rename-based log rotation is safe when the writer opens the file for every line. A writer that keeps the file open would go on writing to the renamed file, and would need `copytruncate` or a reopen signal.
- `env -i` with `AWS_CONFIG_FILE=/dev/null` makes the check use only the key file, so a stray profile or environment variable can't make a call pass.
