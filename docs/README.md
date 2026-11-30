# Warden: setup docs

Warden is a self-hosted AI on-call workflow for AWS in which the model holds no AWS key and no GitHub write credential: Hermes Agent on one private server, alarms and digests to Telegram, read-only investigation, and code changes you approve. Start with the [README](../README.md) for what it is, the [case study](case-study.md) for how it was built and where it falls short, or the [architecture](architecture.md) for the reference. These docs are also the rebuild guide. They are numbered in build order; to rebuild, follow [setup/ORDER.md](setup/ORDER.md), which runs the scriptable steps with `generic/bootstrap/bootstrap-all.sh`.

## Connect

```bash
ssh <host>
```

The alias lives in `~/.ssh/config` on the Mac, uses the dedicated key `~/.ssh/id_ed25519_<host>`, and reaches the server over Tailscale, so **Tailscale must be running on the Mac**. The server has no public inbound ports. Everyday commands are in [cheatsheet.md](cheatsheet.md). If the connection times out, see [troubleshooting.md](troubleshooting.md).

## Index

| Doc | What it covers |
|---|---|
| [setup/ORDER.md](setup/ORDER.md) | **Start here to rebuild.** The order of the steps as a graph, which are scripted by `bootstrap-all.sh`, and the owner's manual steps as a checklist |
| [architecture.md](architecture.md) | The reference: Linux users, boundaries, the approval and notes gates, scheduled jobs, guardrails and known gaps |
| [how-it-works.md](how-it-works.md) | The agents: what each part may do, memory, and how answers improve |
| [case-study.md](case-study.md) | The problem, the choices and the alternatives rejected, the evaluation, what went wrong, the limits, the lessons |
| [demo.md](demo.md) | Three short animations with invented data |
| [why-self-hosted.md](why-self-hosted.md) | Why Hermes Agent on your own server, and when a hosted service fits better |
| [setup/00-prerequisites.md](setup/00-prerequisites.md) | SSH key, `~/.ssh/config` alias, Hetzner project, server, cloud firewall |
| [setup/01-hardening.md](setup/01-hardening.md) | `opsadmin` user, SSH lockdown, updates and nightly reboot, Docker, Tailscale |
| [setup/02-hermes-install.md](setup/02-hermes-install.md) | The first install: Claude Code CLI, Hermes, the sandbox, the Claude plugin and login, the isolation test (run as a `hermes` user; a rebuild installs the `bots` user of phase 4) |
| [setup/03-telegram-gateway.md](setup/03-telegram-gateway.md) | Telegram bot, allow-list, gateway service, sandbox network limits, isolation tests |
| [setup/04-separate-users.md](setup/04-separate-users.md) | The `bots` user: rootless Podman sandbox, per-user network limits, services, moving a bot, capacity |
| [setup/05-vault.md](setup/05-vault.md) | Notes vault, per-bot inbox, note gate, approver bot, the "seen before?" vault search, daily digest, backup, memory approval |
| [setup/06-aws-tools.md](setup/06-aws-tools.md) | Read-only AWS tools as `aws-collector`, the tool server key, live IAM policy checks, a cited source for every claim |
| [setup/08-alarm-relay.md](setup/08-alarm-relay.md) | Alarm queue, relay and webhook: alarms reach the bot's chat with no model call |
| [setup/10-github-tools.md](setup/10-github-tools.md) | Read-only GitHub tools for `chief` as `github-collector`: the fine-grained token, open PRs with CI and reviews, the live permission checks |
| [setup/11-paging.md](setup/11-paging.md) | Phase 6: the alarm email with Hermes stopped, and the queued alarm reaching the bot after the restart |
| [setup/14-chief.md](setup/14-chief.md) | Phase 12 and stage 3.1: one bot (`chief`, which absorbed `infra`), the morning summary and weekly report, `infra`'s daily snapshot and the deploy watcher with no model, the alarm link to recent PRs and their files, the incident record (open, ack, resolved, postmortem draft) |
| [setup/15-coder.md](setup/15-coder.md) | Phase 11, second part, frozen since stage 3.3: how the coder works. Its trust boundaries, the gate and its `app` bot with no model, `claude-runner`'s login, the job unit and polkit rule, the App key, CI feedback on PRs, code reviews on request, tests in a sandbox, protected paths, the checks, the undo and the known limits |
| [setup/18-terraform.md](setup/18-terraform.md) | The Hetzner layer in Terraform: the server, its firewall and the SSH key, imported from the live project, with protection on and a drift test |
| [setup/19-rebuild-drill.md](setup/19-rebuild-drill.md) | The rebuild drill: a throwaway server from the repo, bootstrapped to the Claude-login gate twice, checked and deleted, from the Mac or a manual GitHub Actions run |
| [setup/22-life-cycle.md](setup/22-life-cycle.md) | After the install: `upgrade.sh` to the pinned versions, the data-only backup and its restore, and `uninstall.sh` |
| [setup/21-any-vps.md](setup/21-any-vps.md) | What any Ubuntu 24.04 VPS must give, x86 or ARM, and how the drill proves it |
| [setup/20-aws-terraform.md](setup/20-aws-terraform.md) | The AWS side for a new account in Terraform: the alarm topic, queue and DLQ, the relay's two alarms and the read-only tool server user, tested on a mocked provider |
| [setup/17-backups.md](setup/17-backups.md) | Stage 2.3: Hetzner backups, the isolation rule for a restored copy (rescue mode, drop-all firewall), the timed restore drill and a real restore |
| [setup/23-scanner.md](setup/23-scanner.md) | The weekly security scan of the coder's repos (dependencies, secrets, Dockerfile and Terraform settings, unsafe code): a no-network scanner user, a ranked summary in the chief's chat, upgrade cards through the coder gate, vault notes, an ignore list |
| [setup/25-security-bot.md](setup/25-security-bot.md) | The `security` bot, first part: a daily scan with CISA known-exploited and EPSS data, rules that decide what is loud, a read-only tool server behind a fail-closed policy, a per-day cap, an append-only audit log and a pinned-code check, a second Telegram bot that is silent on a quiet day, and (part two) the nightly AWS posture scan with Prowler and the same guardrails on `chief` |
| [setup/26-alarm-explain.md](setup/26-alarm-explain.md) | The second alarm message in plain words: what it means, likely cause, seen before with vault links, next step; a script reads the facts, Haiku words them |
| [setup/28-investigate-on-tap.md](setup/28-investigate-on-tap.md) | An investigation of a new alarm that starts only when you tap Approve: a request card from the notes gate, one read-only turn, evidence in `chief`'s chat, the caps, and the checks to pass before turning it on (off by default) |
| [design/auto-investigate.md](design/auto-investigate.md) | The design of the tap-started investigation: why the tap goes through the note gate, what the turn can use, the volume limits, the prompt-injection table and what is unproven |
| [design/security-bot.md](design/security-bot.md) | The design of the `security` bot, with its threat model, alert rules and tests. The CVE part and the AWS posture scan are built; the code scan reuses the scanner's items |
| [design/message-format.md](design/message-format.md) | The one shape every Telegram message follows (status line, action line, at most three labelled lines, evidence last), how each kind of message is held to it, and a before and after sample of each |
| [cheatsheet.md](cheatsheet.md) | Everyday commands: log in, copy files, health, logs, updates, Docker, break-glass |
| [decisions.md](decisions.md) | The current decisions, one line each |
| [troubleshooting.md](troubleshooting.md) | Symptom, cause, fix |

## Conventions

- One file per phase in `setup/`, each with the sections **Goal**, **Steps**, **Verify**, **Undo** and **Lessons**. Each step shows the command, why it runs, and what to expect.
- Install steps that work for any server live as scripts in [`../generic/bootstrap/`](../generic/bootstrap/) and are run with `ssh <host> 'bash -s' < script`. Host-specific values are passed as environment variables, or sent ahead of the script on stdin from the instance file (`cat instances/<name>/<name>.env script | ssh <host> 'bash -s'`), never written into the script. [`../instances/example.env`](../instances/example.env) lists every value, and the instance file must stay valid shell: quote a value that holds spaces, parentheses or `*`.
- Service templates live in [`../generic/services/`](../generic/services/) with `${VAR}` placeholders, rendered with `envsubst` from the instance file. Secrets are placed with [`../generic/bootstrap/set-secret.sh`](../generic/bootstrap/set-secret.sh).
- No secrets, tokens or IP addresses in these files. Placeholders look like `<SERVER_IP>` and `<HOME_IP>`.
- No private names or IDs in `generic/`, `docs/setup/` or `instances/example.env`: they hold placeholders, and each instance's values live in `instances/<name>/`. `generic/bootstrap/test_no_private_strings.py` fails CI when a string from any `instances/<name>/deny-list.txt` appears in them. The common placeholders, with the instance key that holds the value:

  | Placeholder | Meaning | Instance key |
  |---|---|---|
  | `<host>` | The server's SSH alias and tailnet name | `TS_HOSTNAME` |
  | `<org>`, `<repo>`, `<infra-repo>` | The GitHub organization and its app and infra repos | `GITHUB_TOOLS_REPOS`, `CODER_REPOS` |
  | `<account-id>`, `<prefix>` | The AWS account and the name prefix of its resources | `AWS_ACCOUNT_ID`, `AWS_TOOLS_NAME_PREFIX` |
  | `<app-slug>`, `<app-id>`, `<bot-user-id>` | The coder's GitHub App and its bot user | `CODER_APP_SLUG`, `CODER_APP_ID`, `CODER_BOT_USER_ID` |
  | `<timezone>` | The time zone of the scheduled jobs | `DIGEST_TIMEZONE` |
  | `<notes-repo>` | The vault's backup repo | none: an argument of `notes-setup.sh` |
- A new decision is one line in `decisions.md` under its heading.
