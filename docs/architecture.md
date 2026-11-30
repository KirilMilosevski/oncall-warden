# Architecture

Warden's agents run on [Hermes Agent](https://hermes-agent.nousresearch.com/docs) from Nous Research. This page is the reference for engineers who want to check the design: who runs what, where the boundaries are, how the gates work, what runs when, and every guardrail and known gap. For the picture of the credential boundaries and the path from alarm to answer, start at the [README](../README.md#how-it-works). The build steps are in [setup/](setup/ORDER.md), and the reasons behind each choice are in the [case study](case-study.md) and [decisions](decisions.md).

- [Sandbox and credential boundaries](#sandbox-and-credential-boundaries)
- [Who runs what](#who-runs-what)
- [The server and the AWS side](#the-server-and-the-aws-side)
- [The approval gate: from request to pull request](#the-approval-gate-from-request-to-pull-request)
- [The notes gate: how a note enters the vault](#the-notes-gate-how-a-note-enters-the-vault)
- [The security bot: from scan to message](#the-security-bot-from-scan-to-message)
- [Scheduled jobs](#scheduled-jobs)
- [What enforces each control](#what-enforces-each-control)
- [Guardrails](#guardrails)
- [Known gaps](#known-gaps)

## Sandbox and credential boundaries

The picture is in the [README](../README.md#how-it-works). A boundary here is something Linux or the cloud enforces: a user, a file mode, a mount, a network namespace or a firewall rule. The model's instructions are not a boundary.

| Boundary | What it enforces |
|---|---|
| Linux users | The AWS key, the GitHub token, the App key and vault write access are each readable by one service user, and not by the bots. The tool bearer tokens and the relay's webhook secret are shared, by design, between `bots` and the tool user |
| Bot shell sandbox | `--network=none`. It sees the vault (read-only) and the bot's own inbox, and neither Claude login |
| Bot user's firewall rule | Traffic from `bots` is dropped to private ranges, the metadata address, the tailnet and the server's own ports, over IPv4 and IPv6. The gateway will not start without the rule. Two things stay open to the gateway's own processes: the local DNS resolver, and loopback services on high (ephemeral) ports, which is how the tool servers are reached. The public internet stays open to the gateway, which needs Telegram and the model |
| Coding job unit | An IP allow-list: Anthropic's published ranges and the local DNS stub. Other users' homes and the notes vault are hidden, and the home folder is reset before and after each job |
| Test sandbox | bubblewrap: no network, an empty environment, no home or `/run`, a throwaway copy of the clone |

## Who runs what

| Linux user | Runs | Holds | Cannot |
|---|---|---|---|
| `bots` | Hermes gateway (`chief`, optional `security`) | Each bot's Telegram token and memory, the tool servers' bearer tokens, the bots' Claude login | read AWS, GitHub, App or vault-write credentials |
| `aws-collector` | AWS tools (`127.0.0.1:47321`) and the alarm relay | The AWS key, pinned to the server's address | change AWS resources. It can receive and delete messages on its own alarm queue |
| `github-collector` | GitHub tools (`127.0.0.1:47322`) | A fine-grained read-only token | push, comment or trigger Actions |
| `notes-gate` | Notes gate and its approver bot | Vault write access, the backup deploy key | read AWS. Its only GitHub credential writes the backup repo |
| `coder-gate` | Coder gate and its `app` approver bot | GitHub App key | run job code: it only checks and pushes the job's output |
| `claude-runner` | One coding job at a time (`hermes-coder-job@<id>`) | The coder's Claude login | push (no Git credential), see the notes vault |
| `scanner` (optional) | Weekly or daily repo scan | no token | use the network during the scan. A separate refresh step downloads the databases |
| `posture` (optional) | Nightly AWS settings scan (Prowler) | The key of a user that may only assume a read-only role | reach the network outside its own run |
| `opsadmin` | The owner's admin login over SSH | sudo | be reached from the public internet once SSH is on Tailscale |

Both Claude logins are created on the server by the owner. Neither is a copy of the laptop's login.

## The server and the AWS side

**The server.** One Ubuntu 24.04 VPS, built and measured on a Hetzner CX23 (2 vCPU, 4 GB RAM, 40 GB disk). The Hetzner firewall ends with no inbound rule: Telegram is polled, alarms are pulled from a queue, and SSH arrives over Tailscale. Security updates install automatically, with a reboot at 04:00 UTC when one is needed.

**The AWS side.** CloudWatch alarms publish to an SNS topic. An SQS queue with a dead-letter queue subscribes to it, and the relay long-polls the queue. The topic can email you directly if you set `alarm_email` and confirm the subscription. Two alarms watch the relay itself: the oldest message in the queue, and any dead letter. A Terraform module creates all this and the read-only IAM user. It is tested on a mocked provider and has not been applied to an account: the instance this was measured on uses an alarm path created outside this repo.

**Rebuildable.** Terraform describes the server, its firewall and its SSH key. Idempotent scripts ([`bootstrap-all.sh`](../generic/bootstrap/bootstrap-all.sh)) install everything inside, and a second run reporting no changes is a check. Claude Code and Hermes install at the versions in the instance file; empty means the latest. A rebuild drill builds a throwaway server from the repo, installs it twice, checks it and deletes it. Hetzner keeps daily backup images, and a restore drill inspected an unbooted copy ([17](setup/17-backups.md)).

## The approval gate: from request to pull request

```mermaid
sequenceDiagram
    autonumber
    actor O as You
    participant G as Coder gate and its approver bot<br/>no model
    participant J as Coding job<br/>claude-runner
    participant GH as GitHub

    O->>G: repo and task, in the app bot's chat
    G->>O: card with the exact task
    alt Reject, or no tap within 24 hours
        G->>O: nothing runs
    else Approve, from your Telegram ID only
        G->>J: start one job
        J->>J: clone from a local mirror, plan, change, run the pinned tests
        J->>G: git bundle and result, treated as untrusted
        alt a check fails
            G->>O: refused, nothing pushed
        else checks pass
            G->>GH: push hermes/ID with the App token, open the pull request
            Note over GH: the repo's CI starts here, before you have read the change
            GH-->>G: CI result
            G->>O: CI failed? a fix card (at most 2 follow-ups)
            O->>GH: review, then merge or close
        end
    end
```

**What the gate checks** before it pushes: one `hermes/<id>` branch on the expected base, a size limit and a strict object check, no change under `.github/` or to the paths you protect for that repo, and no plain-text string shaped like a Claude login token or API key. That last check is a backstop for the one secret the job holds, not a general secret scan.

**Tests** run only when you pin a command for the repo (`CODER_TEST_<NAME>`). The `Tests:` line in the pull request comes from the job's own last run in the sandbox, not from Claude's words. A repo with no command gets `Tests: none run.`

**The model** the job uses is set per instance (`CODER_MODEL`, empty means Claude Code's default).

**Deploys.** If your CI deploys to AWS through GitHub OIDC, make each role trust `main` only and refuse the App's identity ([15, before step 1](setup/15-coder.md#before-step-1-the-github-app-and-the-aws-trust)). Those roles belong to your application's infrastructure, not to this repo, so this is a step you take.

## The notes gate: how a note enters the vault

```mermaid
flowchart LR
    bot["Bot writes a note<br/>to its own inbox"] --> scan{"Notes gate<br/>scans it"}
    scan -- "clean" --> auto["vault/auto/<br/>labelled unreviewed"]
    scan -- "flagged, or an incident record" --> card["Approve card<br/>to you"]
    scan -- "secret-like" --> held["Withheld:<br/>can only be rejected"]
    card -- "Approve" --> rev["vault/reviewed/"]
    card -- "Reject" --> gone["Dropped"]
    auto --> backup[("Daily backup to a private repo,<br/>after a full-history secret scan")]
    rev --> backup

    classDef gate fill:#f3e8ff,stroke:#9333ea,color:#581c87
    classDef ok fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef bad fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    class scan,card gate
    class auto,rev,backup ok
    class held,gone bad
```

Bots mount the vault read-only, so a confused or injected bot can propose a note and cannot rewrite history. At most 5 notes per bot a day enter `auto/` without a tap. The full table of what is held and why is in [setup 05](setup/05-vault.md#how-the-gate-decides).

## The security bot: from scan to message

Optional, and off by default. No part that scans or ranks has a model.

| Part | Runs as | Reaches | Holds back |
|---|---|---|---|
| Refresh | `scanner` | The vulnerability database host, plus the CISA and EPSS feed hosts, only while it runs | A feed that is stale or shrinks is a reported problem |
| Repo scan (OSV-Scanner, Trivy, gitleaks, Semgrep) | `scanner` | No network. Reads the coder gate's repo copies | Secret text is not kept. A repo's own scanner config is ignored, except Trivy's inline comment in Terraform |
| Posture scan (Prowler), optional | `posture` | HTTPS only, during its run | ARNs and account numbers are removed. A result from another account is thrown away |
| Ranking and daily facts | the `security` bot's scripts | Result files | Announce once; at most two urgent messages a day |
| `security` bot | `bots` | Three read-only tools and `vault_search` | No terminal, file or web tools; policy file fails closed; daily caps; append-only audit log |
| Fix | coder gate | Only after your `/scan <repo>` and Approve | Dependency upgrades only, up to three cards |

The coder gate fetches the repo copies every hour, and a scan reports a problem for a copy that is stale or failed to fetch. Each result records the commit it read. Details: [setup 23](setup/23-scanner.md), [setup 25](setup/25-security-bot.md).

## Scheduled jobs

Times are in the instance's time zone unless they say UTC. "Model: none" means a script posts or records on its own.

| Job | Runs as | When | Model | What it does |
|---|---|---|---|---|
| Alarm relay | `aws-collector` | always, 20 s long poll | none | Posts each alarm to `chief`'s chat |
| `alarm-watch` | `chief` | every 5 min | none | Records ALARM and OK changes |
| `alarm-link` | `chief` | every 5 min | none | Links an alarm to pull requests merged in the 90 minutes before |
| `incident-record` | `chief` | every 5 min | none | Opens, acknowledges and resolves incident records |
| `alarm-explain` | `chief` | every 5 min | Haiku, only for a new alarm | The plain-words message |
| `alarm-investigate-ask` | `chief`, optional | every 5 min | none | Asks for an investigation of a new alarm, at most 6 a day |
| `alarm-investigate` | `chief`, optional | every 5 min | Haiku, only after your tap | One read-only investigation |
| `deploy-watch` | `chief` | every 15 min | none | Says whether each ECS deploy is healthy or regressed |
| `infra-state` | `chief` | 08:50 daily | none | Daily snapshot of the service |
| `infra-digest` | `chief` | every 2 days, 09:00 | Haiku | Summary of the period |
| `chief-morning` | `chief` | 09:00 daily | Haiku | Open pull requests, service state, deploys |
| `chief-weekly` | `chief` | Mondays, 09:00 | Haiku | Weekly report |
| Repo scan | `scanner`, optional | Mondays 05:00 UTC; daily with the security bot | none | Dependencies, secrets, config and code findings |
| `scan-report` | `chief`, optional | Mondays 09:30 | none | Posts the scan summary |
| AWS posture scan | `posture`, optional | 04:30 UTC nightly | none | Open doors daily, the wider set on Sundays |
| `security-daily` | `security`, optional | 09:15 | Haiku, only when there is news | The urgent message or Monday digest |
| Notes digest and backup | `notes-gate` | daily, from 07:00 UTC | none | Lists new notes, pushes the backup |
| CI watch | `coder-gate` | every 5 min | none | Turns a CI failure into a fix card |

Chats use Sonnet and scheduled jobs use Haiku. The model source is `HERMES_PROVIDER` in the instance file: a Claude subscription through a plugin, or the Anthropic API (`anthropic`), which is billed per token ([setup 02](setup/02-hermes-install.md)).

A scheduled model turn has no shell or file tools, but the read-only MCP tools stay reachable in it. Its prompt asks it to word the facts only.

## What enforces each control

How much a control is worth depends on what has to fail for it to stop holding.

| Kind | Holds unless | Controls | Evidence and its limit |
|---|---|---|---|
| **Operating system, network or cloud** | root, the kernel or the cloud account is lost | Separate users own the AWS key, GitHub token, App key and vault write access. The bot shell sandbox has no network and mounts the vault read-only. The per-user firewall rule. The coding job's IP allow-list and hidden folders. The test sandbox (bubblewrap). The read-only AWS policy and its address condition, and the read-only GitHub token, both as you set them | Unit tests check files and flags; several were tried on a live server ([setup 04](setup/04-separate-users.md), [14](setup/14-chief.md), [15](setup/15-coder.md)). The AWS policy this repo ships was never applied; the vault being hidden from a job was not tried on a server. The fix for the root path in [known gaps](#known-gaps) was not tried on a server |
| **This repo's code, or a setting of a tool it uses** | the code has a bug, or the process running it is taken over | The coder gate's checks: `hermes/` branches only, no merge step, protected paths, no submodules or outside links, size and object checks, a Claude-token backstop. The notes gate's rules. The approver bots' single Telegram ID. Tool policies, call caps, audit log and code pins. Masking. Claude Code's deny rules on the login. Link previews off. Turn limits. Memory approval. The cap of two urgent security messages a day | Unit and property tests. Masking is best effort. Several gate rules, among them protected paths and the token scan, were seen only in unit tests ([setup 15](setup/15-coder.md#known-limits)) |
| **A prompt** | the model does not follow it | Name a tool and a time behind each claim. Treat tool output as data. Do not repeat a fix a note marks as failed. A coding job treats CI and pull-request text as data | No code enforces these |
| **Accepted risk** | already open | CI runs with its secrets before you review. The App's permissions are wider than the gate. The coding job process holds the Claude login. The posture scan opens HTTPS to any address and can read configuration that holds values | Listed in [known gaps](#known-gaps) |
| **Not tested** | unknown | The shipped AWS module on a real account. The API model path with a real key. The `security` bot's turn limit on a live server. Whether your deploy roles refuse an App-started run. `hermes update` on the live server | Listed in [known gaps](#known-gaps) |

## Guardrails

The stance: the chat bot is assumed fooled, because it reads alarm names, logs, pull-request titles and advisories that others write.

| Rule | Enforced by |
|---|---|
| No bot can change AWS resources | IAM: an identity that reads, plus its own queue; explicit denies on secrets, SSM parameters, KMS decrypt, IAM and billed calls; a deny for any address but the server's. S3 is not allowed at all. The key belongs to `aws-collector` |
| No bot can write GitHub | The bot's token is read-only. Only the coder gate pushes, and its code allows `hermes/*` branches only and never merges |
| No bot can command the coder | The coder gate has no profile in the gateway, the bot has no message-another-agent tool, and the gate accepts one Telegram ID |
| No bot can write the vault | Read-only mount. Notes enter through the notes gate |
| No bot can approve itself | Approve buttons belong to separate bots with no model, which check your ID |
| A command from the bot cannot reach the internet | The sandbox has `--network=none`, the bots have no web, browser, code-execution or cron tools, and each bot's setup switches Telegram link previews off |
| Bot processes cannot reach the server's services or private networks | The per-user firewall rule, with the two openings named [above](#sandbox-and-credential-boundaries) |
| Untrusted text is marked | Tool output is masked, length-capped and tagged as data before a model sees it. The coder gate and the AWS, GitHub and vault tools share one mask with property tests; the notes gate has its own rules |
| Tools fail closed | Each tool server checks a policy file (missing or unreadable means no), a daily call cap counted from an append-only audit log (2,000 AWS, 1,000 GitHub, 500 vault) and its own code against pinned hashes at start-up. The AWS and GitHub servers also cap calls per hour. The vault search runs as `bots`, so for it these catch mistakes, not a hostile process of that user |
| A conversation ends | 25 model turns for `chief`, 8 for `security` (not checked on the pinned Hermes version for `security`) |
| A repo's test code cannot steal the coder's login | The test sandbox, proven live with a canary token |
| Paging does not depend on a model | The relay has no model, but it posts through the bots' gateway. With `alarm_email` set, SNS emails each alarm and the queue alarms email you when the relay stalls. Without it, notices wait in the queue until the gateway is back |
| Security alerts stay quiet | Code ranks findings and caps urgent messages at two a day |
| Memory does not change silently | Bot memory writes wait for `/memory approve` |

## Known gaps

Accepted or open.

**Root**

- The setup, upgrade and restore scripts are written to run no program a bot user owns as root, and to write into a bot user's folders as that user. The gateway unit comes from a template in [`gateway-refresh.sh`](../generic/bootstrap/gateway-refresh.sh). [Tests](../generic/bootstrap/test_bot_owned_paths.py) check this for the full build, the upgrade, the coder setup and the restore on a pretend server; the same tests fail on the code from before the fix. They see commands, not a shell redirect that root makes itself. On the author's server (2026-11-29) the gateway started from the template as `bots`, and `bots` could not write the unit. A fresh install on a new server (2026-11-30) started it too. The upgrade and restore scripts have not run on a real server since the fix. A server set up with a release from before 2026-11-29 ran the bots' own Hermes under `sudo`. If its `bots` user could have run hostile code, rebuild it: a rerun cannot undo what root already ran.

**Data and trust**

- The bot's replies reach Telegram and its notes reach the inbox, so data the tools return can leave through those two paths. Masking is best effort: for example, a random lowercase token can read as a name and pass.
- A coding job's output leaves through its pushed branch and the pull request's text. Claude's summary and the task are checked for a Claude token and not otherwise masked; the test output under them is masked.
- The `bots` firewall rule does not stop other local users from reaching loopback high ports, where the subscription plugin's relay listens. On a live server (2026-11-30) the relay refused a request without its per-call secret path. The scanner and posture users' firewall rules block these ports, and the coder job unit's address list leaves out `127.0.0.1`.
- The notes gate cannot catch a believable false fact. The note passes, stays labelled unreviewed, and the daily digest offers to remove it.
- Link previews are switched off by a setting. The Hermes docs say edits that resolve a button prompt, such as an approval card, do not carry it yet. On the live server one test showed no preview.
- The `security` bot's link-preview setting was checked on a live server with one reply that held a link: no preview appeared (2026-11-30). No control showed that the same phone would have drawn one. A server installed before 2026-11-27 needs the setup rerun and a gateway restart to get it.
- Citing a tool and a time, and never repeating a fix a note marks as failed, are prompt instructions.

**The coder**

- The push starts the repo's CI with its secrets before you review. Only `.github/` and your listed paths are protected, so a secret reachable from pull-request CI is reachable from a job's change.
- The App has permission to write contents and pull requests. The `hermes/` limit and the absence of a merge step are the gate's code.
- The job process runs as the user that holds the coder's Claude login. Claude's tools and the test sandbox are denied it; the process itself and plugin hooks are not. This is accepted.
- Code running in the job process could leak data in DNS names. Claude has no shell command for that, and tests have no network.
- The job's allow-list admits Anthropic's API. If that API can be asked to fetch an address (a server-side tool), the allow-list is no barrier to sending data out. Not tested.
- A server installed before 2026-11-29 lets a job read the notes vault. Rerun the coder setup to hide it.
- Refusal of an App-started deploy run is not reproduced. It depends on your deploy roles' trust policies.
- Tests that need the network, registry packages, a database or secrets cannot run in the job. The test sandbox has no seccomp filter and shares the job's 2 GB of memory.

**Operations**

- Nothing outside the server notices a dead server or gateway. With `alarm_email` set, the queue alarms email you when the relay stalls or dead-letters an alarm. Without it, nothing does.
- The audit log and the code-hash check catch drift, not an attacker with root.
- The model runs through a subscription plugin whose name marks it experimental, or through the API provider, which was never run with a real key.
- The sandbox disk cap is not enforced on ext4.
- `hermes update` was tested on restored copies, not on the live server.
- A message from a second Telegram account was not tested live, and neither was a revised incident record.

**Optional parts**

- The posture scan opens HTTPS to any address during its run, and its read-only role can read configuration that holds values, such as a function's environment variables, user data and task definitions.
- The turn limit of a tap-started investigation is untested, so the feature is off by default ([28](setup/28-investigate-on-tap.md)).
