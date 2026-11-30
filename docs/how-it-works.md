# How the agents work

This page explains the agents: what each part may do, how the system remembers, and how its answers improve. The picture of the credential boundaries and the path from alarm to answer are in the [README](../README.md#how-it-works). Boundaries, gates, schedules, guardrails and known gaps are in [architecture.md](architecture.md). The reasons behind each choice are in [case-study.md](case-study.md).

- [The cast](#the-cast)
- [Code computes, the model words](#code-computes-the-model-words)
- [The security bot](#the-security-bot)
- [Memory](#memory)
- [Getting better over time](#getting-better-over-time)
- [What the system does not do](#what-the-system-does-not-do)

## The cast

The agents run on [Hermes Agent](https://hermes-agent.nousresearch.com/docs) from [Nous Research](https://nousresearch.com/): its profiles, Telegram gateway, scheduled jobs and MCP tool connections. Everything runs on one small server. Some parts use a model and some deliberately do not. The parts are listed in the [README](../README.md#how-it-works), and each Linux user with what it holds and cannot do in [who runs what](architecture.md#who-runs-what). `chief` and the optional `security` bot use Sonnet in chat and Haiku in scheduled jobs; the coding job runs Claude Code with the model set per instance.

Two rules decide how the cast is split. Bots are separated by what they may touch, not by topic. And writing the vault and pushing code belong to two separate programs with no model, each with its own Approve bot built in.

## Code computes, the model words

Most scheduled work uses no model. A script gathers the facts, and where a message needs wording, Haiku words them.

The alarm explanation shows the pattern. A script gathers the alarm, your runbook, the pull requests merged just before and earlier incidents. When nothing is new it prints `{"wakeAgent": false}`, which skips the model run (the Hermes docs say so, and the live gateway's run log showed it on one job, [28](setup/28-investigate-on-tap.md#rolled-out)). When the facts give no cause, the model is told to say "unknown".

Some reports (the morning summary, the weekly report and the digest) call Haiku on every run. [Scheduled jobs](architecture.md#scheduled-jobs) lists each job, its schedule and its model.

An "investigate" reply, or a tap on Approve where that is switched on, starts a real look through the read-only tools. The tap path has run once end to end on a real alarm: about 5 minutes, 9 read-only tool calls, and one wrong or inconsistent line in the answer ([setup 28](setup/28-investigate-on-tap.md#rolled-out)). The bot is instructed to end each claim with its tool and time, or `[no evidence]`; nothing enforces it.

## The security bot

`security` is the second chat bot, optional and separate from `chief`. It has its own Telegram bot and profile, and only read-only tools.

```mermaid
flowchart LR
  R["Server copies of your repos"] --> SC["scanner, no model<br/>OSV-Scanner, Trivy, gitleaks, Semgrep"]
  F["CISA known-exploited list<br/>EPSS scores"] --> SC
  A["AWS account, read-only role"] --> PO["posture scan, no model<br/>Prowler, optional"]
  SC --> RK["Rules in code<br/>urgent, digest or note"]
  PO --> RK
  RK --> M["security bot words the news<br/>Haiku, only when there is some"]
  M --> O["You"]
  O -->|"/scan repo, then Approve"| CG["coder gate<br/>dependency upgrade as a pull request"]
```

1. **Scan.** Four tools read each repo's server copy offline: dependencies, Dockerfile and Terraform settings, secrets in the git history, and a few unsafe code patterns. The coder gate fetches the copy every hour, and a stale copy is reported as a problem.
2. **Weigh.** Dependency findings get the CISA known-exploited flag and the EPSS score. With the posture scan on, AWS findings join the same list.
3. **Decide.** Code picks the urgent items, the Monday digest and the rest. An item is announced once, until it becomes more urgent, and urgent messages stop at two a day. A stale scan or a failed tool is reported, never shown as all clear.
4. **Ask.** You can ask what needs attention and why. The bot answers from three read-only tools and the vault.
5. **Fix.** The bot cannot start a fix. You send `/scan <repo>` to the coder bot and approve a card. Only dependency upgrades become cards.

A repo finding you decide to live with goes on a root-owned ignore list with your reason, and comes back after 90 days. The exact rules are in [setup 25](setup/25-security-bot.md) and [setup 23](setup/23-scanner.md).

## Memory

The system has several kinds of memory. A bot can read them freely. It can write long-term notes only through a check it does not control.

How a note enters the vault is drawn in [the notes gate](architecture.md#the-notes-gate-how-a-note-enters-the-vault).

- **Built-in memory** is a small set of facts in every prompt. Every write through the memory tool is staged and held until you approve it with `/memory approve`, so memory does not change silently.
- **Session history** lets the bot search what was said before.
- **Script state** holds the facts a script computed: alarm changes with their order, pull-request leads (without titles, so titles never reach the vault), open incidents.
- **The vault** is the long-term memory. Notes have types (Incident, Fix, Runbook, Service card, Decision) and link to each other. A bot mounts the vault read-only and writes only to its own inbox. The gate scans each note. A clean note goes to `auto/`, labelled unreviewed. A flagged note, or any incident record, waits for your Approve. A note that looks like it holds a secret is withheld and can only be rejected. Counts come from scripts, not from the model.
- **What the gate does not catch.** It catches instructions to a bot, commands, links and secrets. It cannot catch a believable false fact. A false note passes, stays labelled unreviewed, and the daily digest offers a Remove button.
- **Backups.** The vault is backed up daily to its own private repo, after a scan of the full history for secrets, and Hetzner keeps seven daily server images.

## Getting better over time

The model does not learn. Its weights never change. What improves is the knowledge around it. Runbooks, incident records and code changes pass your tap. Clean notes enter the vault without one, labelled unreviewed.

```mermaid
flowchart LR
  AL["Alarm fires"] --> IR["Incident record opens<br/>your tap = acknowledged"]
  IR --> PM["Resolved: postmortem draft<br/>Root cause: unknown"]
  PM --> INV["You ask chief to investigate"]
  INV --> REV["Revised record:<br/>root cause, findings,<br/>fixes tried and how each went"]
  REV -->|"Approve"| V[("Vault")]
  V -->|"seen before?"| AL
  V --> RB["A recurring cause becomes<br/>a runbook, written as a PR"]
  RB -->|"Approve at the gate"| V
  BN["Bench: replay real alarms,<br/>grade against the real cause"] -.->|"shows what changed the answers"| RB
```

1. **Every alarm leaves a record.** A script (no model) opens one incident record per alarm. Your Approve tap is the acknowledgement, and the time comes from the gate, so a note cannot set its own. After 15 minutes of OK it drafts a postmortem with a timeline, time to acknowledge and time to resolve, and `Root cause: unknown`.
2. **The record gets a cause.** On your ask, `chief` investigates and writes a revised record with the root cause, a findings list and the fixes tried. The prompt, the gate's replace rule and the parser exist and the last two are tested; the whole step has not run live. The parser counts a fix as "worked" only from a bare positive, and a hedge or a recurrence lowers it.
3. **The next alarm benefits.** `chief` is instructed to search the vault before it explains an alarm, to cite matching notes by path and date, to say whether you reviewed them, and never to propose a fix a note marks as failed. These are requests in its prompt, not guarantees.
4. **Knowledge becomes a runbook.** A runbook is your checklist for one alarm: what it means, read-only checks the bot can run, fix options for you, and when to escalate. It is an ordinary pull request in your repo, held at the notes gate for your tap, then filed under a fixed name so the alarm message can link it. The bot is told to cite it, run only its read-only checks and quote its fixes as your options.
5. **A bench measures whether it helps.** Real alarms are replayed through the bot and graded against the real cause. Runbooks alone changed the answers, some for the worse. The larger gain also needed a check line, a time window and a prompt line, written after reading those cases. [The evaluation](case-study.md#evaluation) has the details.
6. **Code can improve too.** Failed CI on a bot's pull request becomes a fix card (at most two follow-ups per pull request), and the security bot stays quiet by announcing an item once and remembering accepted risks.

The system gets better as fast as you approve notes and runbooks. It does not teach itself.

## What the system does not do

It does not learn from use. It remembers what passes a gate: you approve memory and incidents, and other notes are filed as unreviewed. By design it does not change AWS resources, merge code or approve itself. The other limits are in the [README](../README.md#current-limits) and the [case study](case-study.md#limits).
