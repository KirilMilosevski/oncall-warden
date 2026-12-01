# Warden

**On-call and security agents on Hermes Agent, with the keys kept away from the model.**

Warden is a self-hosted set of operations agents built on [Hermes Agent](https://hermes-agent.nousresearch.com/docs) from [Nous Research](https://nousresearch.com/). In every one of them the model holds no AWS key and no GitHub write credential. The first deployment covers AWS alarms and security findings on one server.

| Agent | What it does |
|---|---|
| **On-call** (`chief`) | A script sends each CloudWatch alarm to Telegram. The model explains it, and investigates on request with read-only tools |
| **[Security](#the-security-bot)** (`security`, optional) | Scans your repos for vulnerable dependencies, committed secrets and risky code and config, and your AWS settings if you switch that on. Code decides what is urgent |
| **Coder** | A fix becomes a pull request only after you approve the exact task, and you merge it |

**Status:** a reference implementation for one operator and one server, running on Hermes Agent and Claude. The [case study](docs/case-study.md) covers the decisions, the failures and the limits; [what enforces each control](docs/architecture.md#what-enforces-each-control) and the [known gaps](docs/architecture.md#known-gaps) say how far each boundary holds.

## Start here

1. **2 minutes:** the animation and the measured table below.
2. **10 minutes:** the [case study](docs/case-study.md): the problem, the decisions, the failures and the limits.
3. **The security claim:** [what enforces each control](docs/architecture.md#what-enforces-each-control), as Linux users, mounts and programs with no model.
4. **Why not a hosted agent:** [why self-hosted](docs/why-self-hosted.md), compared with Grok Bot, dots and AWS DevOps Agent.
5. **Run it:** [set it up](#set-it-up).

![Animated reconstruction with sample data, not a recording: an alarm to a pull request waiting for your merge](docs/img/demo.gif)

## What was measured

| What | Result | How it was measured | Limit |
|---|---|---|---|
| Time for the model to investigate an alarm, once asked | Median about 40 s, slowest about 73 s | 112 replayed answers: 16 alarms, each answered once in each of 7 setups, through the chat path (Sonnet), timed from the author's Mac over SSH with a fresh chat session each time | Not the tap-started path, and not the time from alarm to explanation, which [follows a schedule](#from-alarm-to-answer) and was not measured |
| First real tap-started investigation | About 5 min, 9 read-only tool calls, one wrong or inconsistent line in the answer | One run on 2026-11-25 on a real alarm: card, tap, one read-only turn, evidence in the chat ([setup 28](docs/setup/28-investigate-on-tap.md#rolled-out)). | A single run: it shows the path works, not that answers are accurate or the time typical |
| Coding job to an open pull request | 32 s | The job's run time on the server, in two runs, each a one-file change to a small test repo | The time from your tap was not measured, nor a real repository |
| Rebuild from the repo | 1066 s to install a throwaway server twice with every check passing | The latest passing rebuild drill, 2026-11-23, started from the author's Mac. Earlier passing drills took 522 to 1,508 s with different steps | Stops at the logins and tokens, which are yours. The GitHub Actions version of the drill has never run |
| Finding the cause | With a runbook that names the usual cause, plus a check line and a time window written for it, the model commits to that cause. Without them it mostly lists candidates and says it cannot confirm | The same replay, each answer graded against a cause written down from evidence outside the bot's first toolset, such as the Auto Scaling history and deploy runs | Not an accuracy claim: most replayed alarms had the same cause, and the runbook lines were written after reading them. Totals are left out on purpose ([why](docs/case-study.md#why-the-result-is-not-an-accuracy-claim)) |

Model usage and cost per alarm were not measured.

- [What it does](#what-it-does)
- [The security bot](#the-security-bot)
- [Where it can go](#where-it-can-go)
- [How it works](#how-it-works)
- [Security boundaries](#security-boundaries)
- [What it costs to run](#what-it-costs-to-run)
- [Current limits](#current-limits)
- [Set it up](#set-it-up)
- [How it was made](#how-it-was-made)
- [Repository layout](#repository-layout)
- [Read more](#read-more)

## What it does

When an alarm fires, someone has to work out what it means, which pull requests merged just before, what the logs and the Auto Scaling history say, and what fixed it last time. That reading is slow when you are half awake, and a language model is good at it.

A model is also a bad place to keep a production credential. Alarm names, log lines and pull-request titles are written by people and systems you do not control, and any of them can try to give the model instructions. Warden is built on the assumption that one day some of that text will succeed.

| Need | What Warden does |
|---|---|
| Context for an alarm, fast | A bot reads AWS, GitHub and your notes, and explains the alarm in Telegram |
| Not solving the same incident twice | Incidents, fixes and runbooks are notes the bot searches ("seen before?") |
| Keys out of reach of a fooled model | The model holds no AWS key and no GitHub write credential. Programs with no model hold the keys and do the writes |
| Paging that does not wait for a model | The first alarm message comes from a script, and AWS can email you as well |
| Security findings you do not mute | Code ranks the findings and caps urgent messages at two a day. A model only words them |

## The security bot

The second pillar is a chat bot of its own, `security` (off by default). Scanners with no model find things, code ranks them, and a model only words what a script printed. A quiet day sends nothing.

| Capability | How |
|---|---|
| Vulnerable dependencies | OSV-Scanner reads the dependency files of your GitHub repos, offline |
| Committed secrets | gitleaks reads the git history, with secret values redacted |
| Risky config | Trivy checks Dockerfile and Terraform settings |
| Unsafe code | Semgrep runs seven local rules, among them `shell=True`, `eval`, unsafe YAML and TLS verification switched off |
| What is being exploited | Each dependency finding gets its CISA known-exploited flag and EPSS score |
| AWS settings, optional | Prowler with a read-only role: an open-door list daily, everything of medium severity or worse on Sundays |
| Announce once | An item is announced when it is new or becomes more urgent |
| Accepted risks | You accept a repo finding with a reason, as root. It comes back after 90 days |
| Questions | Three read-only tools (status, findings, explain) and the vault search |
| Fixes | `/scan <repo>` in the coder bot offers up to three dependency upgrades as cards. Each runs only after your Approve tap |

What is urgent is a rule in code:

- A committed secret, a vulnerability on the CISA known-exploited list, a severe and likely-exploited flaw in a repo you mark as internet-facing, or a new high-risk open door in AWS is a message at the next daily run. At most two such messages a day.
- Other serious findings go in a Monday digest, and the rest only into a note.
- A vulnerable pin that only a test, example or top-level docs folder uses never alerts.

It scans the server's copy of each repo. The coder gate fetches that copy every hour, and a scan of a copy that is stale or failed to fetch reports a problem. Only dependency findings become cards, and GitHub's Dependabot and code-scanning alerts are not read. Design: [docs/design/security-bot.md](docs/design/security-bot.md). What is proven and what is not: [docs/setup/25-security-bot.md](docs/setup/25-security-bot.md).

## Where it can go

AWS alarms and repo security on one server is the first deployment. The pieces are separate, so the design can extend further. None of this is built yet, and today there is one operator:

- **More teams and on-call rotations.** Can extend to a chat and a set of approvers per team. Today the approver bots obey one Telegram ID.
- **More clouds and alert sources.** A new source can plug in as another read-only tool server over MCP, with its credential under its own Linux user.
- **More bots.** Can extend to other operations jobs as further Hermes Agent profiles, under the same rules: no bot holds a write key, and a person approves changes.
- **More chat platforms.** Hermes Agent's gateway [supports many](https://hermes-agent.nousresearch.com/docs/user-guide/messaging/). Warden's approver bots would need porting from Telegram.

## How it works

Warden runs for one operator on one small Ubuntu server, with no Kubernetes and no Slack.

Every part with a model is in the first box, with no AWS key and no GitHub write credential. Every AWS key and GitHub write credential sits in the second box, with a program that has no model. A boundary here is something Linux or the cloud enforces: a user, a file mode, a mount, a network namespace or a firewall rule. The model's instructions are not on this picture. [What each boundary enforces](docs/architecture.md#sandbox-and-credential-boundaries).

```mermaid
flowchart LR
  subgraph NOKEY["No AWS key, no GitHub write credential"]
    direction TB
    subgraph GWB["user bots: gateway. Holds the Telegram tokens, tool tokens and the bots' Claude login"]
      M["Model turn<br/>assumed foolable"]
      subgraph SBX["Sandbox: rootless Podman, network none"]
        SH["shell and file commands<br/>vault read-only, own inbox writable"]
      end
    end
    subgraph JOB["user claude-runner: coding job. Holds its own Claude login"]
      CC["Claude Code<br/>network: Anthropic ranges and local DNS"]
      TS["the repo's tests in bubblewrap<br/>no network, no login"]
    end
  end
  subgraph KEYS["Programs with no model that hold credentials"]
    direction TB
    AC["aws-collector<br/>AWS key: reads, plus its own queue"]
    GC["github-collector<br/>read-only GitHub token"]
    NG["notes-gate<br/>vault write, backup deploy key"]
    CG["coder-gate<br/>GitHub App key"]
    PO["posture, optional<br/>AWS key that may only assume a read-only role"]
  end
  M --> SH
  M -->|"tool calls on localhost, bearer token"| AC
  M -->|"tool calls on localhost, bearer token"| GC
  SH -->|"note drafts"| NG
  CG -->|"starts one job after Approve"| CC
  CC --> TS
  CC -->|"git bundle, untrusted"| CG
```

| Kind of part | Parts | Rule |
|---|---|---|
| Has a model | `chief` (the chat bot), `security` (optional second bot), the coding job (Claude Code) | Holds no AWS key and no GitHub write credential |
| Has no model | AWS and GitHub tool servers, alarm relay, cron scripts, notes gate, coder gate | Holds the keys, computes the facts, does the writes |
| You | Telegram and GitHub | Approve what needs approval, and merge every pull request |

### From alarm to answer

```mermaid
sequenceDiagram
  autonumber
  participant A as AWS<br/>CloudWatch, SNS, SQS
  participant S as Relay and scripts<br/>no model
  actor O as You
  participant C as chief<br/>model
  participant T as Read-only tools<br/>and vault search
  A->>O: email from SNS, if you set an address
  A->>S: the relay pulls the alarm from the queue
  S->>O: alarm notice in Telegram, no model call
  S->>C: facts: runbook, recent PRs, earlier incidents
  C->>O: plain-words explanation, or "unknown"
  O->>C: "investigate"
  C->>T: alarms, logs, metrics, PRs, notes
  T-->>C: masked results, marked as data
  C->>O: findings, with tool and time
```

1. **The page is a script's.** It needs no model, so a slow or broken model cannot hold it up. It reaches Telegram through the bots' gateway. With the gateway or the server down, only the SNS email reaches you, and only if you set `alarm_email`.
2. **The explanation is a second, optional message.** It usually arrives within 10 minutes, at most about 15. That bound comes from the schedule and is not a measurement.
3. **The model is told to name its sources.** Each claim should carry the tool and the time it came from, or `[no evidence]`. That is an instruction in its prompt, and no code enforces it.
4. **A fix is a separate path.** You describe the change, a gate shows the exact task, you tap Approve, one job runs, the gate checks the result and opens a pull request, and you merge. See [the approval gate](docs/architecture.md#the-approval-gate-from-request-to-pull-request).

## Security boundaries

The design assumes the chat model will be fooled some day. So the main controls are Linux users, mounts, network rules and programs with no model, not requests in a prompt. Some are enforced by the operating system or the cloud, some only by this repo's code, and a few only by a prompt: [which is which](docs/architecture.md#what-enforces-each-control). The aim is that a wrong or tricked answer costs a bad message, not a bad deploy.

| The model cannot | What stops it |
|---|---|
| Change your AWS resources | Its tools use an identity that reads, plus receive and delete on its own alarm queue. Secrets, SSM parameters, KMS decrypt, IAM and per-use billed calls such as Cost Explorer and Logs Insights are explicitly denied, and every call from another address is refused. Another Linux user owns the key |
| Push or merge code | The coding job holds no Git credential and returns a git bundle. A gate checks it, pushes only `hermes/` branches and has no merge step. You merge |
| Rewrite the shared notes | Bots mount the vault read-only. A notes gate decides what enters. Flagged notes and incident records wait for your tap |
| Start a coding job or approve its own note | The Approve buttons belong to separate Telegram bots with no model, which obey one Telegram ID |
| Reach the internet from a command | The shell sandbox has no network, the bots have no web, browser or code-execution tools, and each bot's setup switches link previews off |
| Stop the paging | The first message needs no model. With `alarm_email` set, SNS emails you each alarm, and the queue alarms email you when the relay stalls |

### What it does not protect against

Read these before you trust it with a repo that matters.

- **Your CI runs before you review.** The gate's push starts the repo's CI with the repo's CI secrets. A job may not touch `.github/` or the paths you list, and nothing else is protected. Keep secrets you cannot afford to lose out of CI that runs on a branch push or a pull request.
- **GitHub permissions are wider than the gate.** The GitHub App can write contents and pull requests. The gate's code is what keeps it to `hermes/` branches.
- **Data can leave through the chat, the notes, and a coding job's pushed branch and pull-request text.** Tool output is masked before the chat model sees it, masking is best effort, and Claude's summary in a job's pull request is not masked.
- **A believable false fact passes the notes gate.** The note stays labelled unreviewed.
- **The coding job's user holds a Claude login.** Claude's file tools are denied it by Claude Code's permission rules, and the test sandbox by the kernel. The job process runs as that user, an accepted risk.
- **The root path through the bots user is fixed.** Until 2026-11-29, setup and upgrade ran the bots user's own Hermes install under `sudo`, and that user can rewrite it, so code running as `bots` would have become root at the next run. Setup, upgrade and restore now run no bot-owned program as root and write into bot folders as their owner. Tests check this on a pretend server. On the author's server (2026-11-29) the new gateway unit started as `bots`, and `bots` could not write it. A fresh install on a new server (2026-11-30) started it too, with no root-owned file in the bots' home. The upgrade and restore scripts have not run on a real server since the fix. A server set up before that date should be rebuilt if its `bots` user may have run hostile code.

The full list is in [known gaps](docs/architecture.md#known-gaps).

## What it costs to run

These are the figures recorded in this repo. Check current prices before you rely on them. No AWS bill and no model usage per alarm were measured.

| Item | Recorded cost | Note |
|---|---|---|
| Server: Hetzner CX23 (2 vCPU, 4 GB, 40 GB) | about €6.49 a month with IPv4 | October 2026 ([setup 00](docs/setup/00-prerequisites.md)) |
| Hetzner backups, switched on by the Terraform | 20% of the server price, about €1.30 a month | [setup 17](docs/setup/17-backups.md) |
| AWS: SNS, two SQS queues, two alarms, an IAM user | not measured | CloudWatch charges for alarms beyond its free allowance. The tools' policy denies Cost Explorer, `GetMetricData` and Logs Insights, which bill per use |
| Model: a Claude subscription (default) or any subscription you have | your plan, or per token | The coding job needs a login either way |
| A rebuild drill, when you run one | cents of server time, about 20 Actions minutes | [setup 19](docs/setup/19-rebuild-drill.md) |

## Current limits

- **One operator, one server.** The AWS tools read `eu-central-1` only.
- **It does not find root causes on its own.** It names a cause when your runbook says what to look for.
- **It does not learn from use.** It remembers what passes a gate: you approve memory and incidents, and other notes are filed as unreviewed.
- **Nothing outside the server notices a dead server or gateway.** The bots go quiet.
- **No release tags yet.**

## Set it up

You need a Mac (or Linux with a few changes), a Hetzner or other Ubuntu 24.04 server, an AWS account, a Telegram account and a Claude subscription or API key. [**docs/setup/ORDER.md**](docs/setup/ORDER.md) lists everything, then walks the build in order. Section 5 is the shortest path to a first alarm. Check that your model provider's terms allow this use.

```bash
./setup                  # asks for each value, checks credentials with read-only calls, writes instances/<name>/<name>.env
```

```bash
./setup --check <name>   # checks that file again later
```

## How it was made

- Built for an AWS development environment with CloudWatch alarms and no on-call tooling.
- The public history starts as one snapshot commit, because the working history holds details of a real environment. [CHANGELOG.md](CHANGELOG.md) lists what changed and when.
- CI runs on every pull request: lint, unit and property tests, shellcheck, Terraform checks on a mocked provider, and a secret scan of the history (it skips the test files, which hold made-up secrets).
- A rebuild drill builds a throwaway server from the repo, installs it twice, checks it and deletes it ([setup 19](docs/setup/19-rebuild-drill.md)). It runs when someone starts it. So far every run was started from the author's Mac; the GitHub Actions workflow has never run, and its weekly schedule is off.

## Repository layout

Paths, release files and systemd units use the name `hermes-ops`.

| Path | What is there |
|---|---|
| `generic/` | Everything that is the same for every install: the tool servers, gates, scripts, systemd units, Terraform modules and their tests |
| `instances/` | Your values: copy `example.env`; `ci` is the instance the drill uses |
| `setup`, `install.sh` | The wizard that writes your instance file; the unpacker for a release tarball (none is published yet) |
| `tools/` | The drill, release and benchmark helpers |
| `docs/` | Architecture, case study, setup steps, troubleshooting |

Report a security problem as [SECURITY.md](SECURITY.md) says.

## License

[MIT](LICENSE).

## Read more

| Page | Read it for |
|---|---|
| [Case study](docs/case-study.md) | The problem, the decisions and the alternatives rejected, the evaluation, what went wrong, the lessons |
| [Architecture](docs/architecture.md) | The reference: Linux users, boundaries, the gates, scheduled jobs, what enforces each control, known gaps |
| [How the agents work](docs/how-it-works.md) | Each agent and what it may do, memory, and how answers improve |
| [Setup](docs/setup/ORDER.md) | Build it, step by step |
| [Demo](docs/demo.md) | Three short animations with invented data |
| [Why self-hosted](docs/why-self-hosted.md) | Why this runs on Hermes Agent on your own server, not as a hosted service |
| [Troubleshooting](docs/troubleshooting.md) | Symptom, cause, fix |
