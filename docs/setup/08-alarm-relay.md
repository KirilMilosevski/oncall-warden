# Phase 5, part 2: the alarm relay

> **Since 2026-11-20 (stage 3.1)** alarms go to the one bot, `chief`, on the default-profile route `/webhooks/alarms`. The steps below are the history of how it was built; the current setup is in [14-chief.md](14-chief.md#one-bot-stage-31-2026-11-20).

Status: running since 2026-11-09. A test alarm reached `infra`'s Telegram chat in under a second.

## Goal

Every alarm on the dev alarm topic appears in `infra`'s Telegram chat with no model call. The owner replies "investigate" when they want `infra` to look into it. Email stays as the path that works without Hermes.

```mermaid
flowchart TD
  A["CloudWatch alarm<br/>or ECS EventBridge rule"] --> T["SNS topic<br/>PREFIX-alarms"]
  T --> E["Email to the owner"]
  T --> Q["SQS PREFIX-hermes-alarms<br/>(DLQ after 20 receives)"]
  Q -->|"long poll, 20 s"| R["Relay in hermes-aws-tools<br/>(aws-collector)"]
  R -->|"HMAC-signed POST<br/>127.0.0.1:8644/p/infra/webhooks/alarms"| G["Hermes gateway webhook<br/>(default profile's listener)"]
  G -->|"deliver_only, mirrored"| C["infra's Telegram chat"]
  C -->|"owner: investigate"| I["infra, read-only AWS tools"]
```

| What | Where | Holds |
|---|---|---|
| Queue, dead-letter queue, queue policy, subscription | the AWS module ([20](20-aws-terraform.md)) | Only `sns.amazonaws.com` from the alarm topic may send |
| Relay | `generic/aws-tools/aws_tools.py`, `relay_once` | Posts each message, deletes it only after the chat accepted it |
| `HERMES_WEBHOOK_SECRET`, `AWS_TOOLS_QUEUE_URL`, `HERMES_WEBHOOK_URL` | `/etc/hermes-aws-tools/tools.env`, `root:aws-collector` 640 | The relay's side |
| `WEBHOOK_SECRET` | `/home/bots/.hermes/.env`, `bots` 600 | The gateway's side, same value |
| Route `alarms` | `/home/bots/.hermes/config.yaml`, `platforms.webhook` | `profile: infra`, `deliver: telegram`, `deliver_only: true`, `mirror_to_session: true`, `prompt: '{text}'` |

## Steps

### 1. The queue (the AWS module, [20](20-aws-terraform.md))

The module you applied in [20](20-aws-terraform.md) made the queue, its dead-letter queue and the two alarms, and printed `queue_url`. To read it again:

```bash
aws sqs get-queue-url --profile <profile> --region <region> --queue-name <prefix>-hermes-alarms
```

### 2. Install the relay code

On a rebuild there is nothing to do: `bootstrap-all.sh` already installed it with the AWS tools. On a server whose tools are older than the relay, reinstall them ([06-aws-tools.md](06-aws-tools.md), steps 1 and 2).

### 3. Wire the webhook

```bash
set -a; source instances/<name>/<name>.env; set +a
ssh <host> 'bash -s' < generic/bootstrap/alarm-relay-setup.sh <queue-url> "$TELEGRAM_ALLOWED_USERS"
ssh <host> 'sudo systemctl restart hermes-aws-tools hermes-gateway.service'
```

- **The secret is generated on the server** and written to both ends without being printed, like the tools token.
- **`host: 127.0.0.1` is required.** Hermes' webhook adapter binds every interface when `host` is unset (`DEFAULT_HOST = None` in v0.23.0).
- **The route lives in the default profile.** On a multiplexed gateway only the default profile runs the webhook listener; `profile: infra` binds the route to `/p/infra/webhooks/alarms` and delivers through `infra`'s Telegram bot.
- **`deliver_only: true`:** the rendered prompt is the message, so an alarm costs no model call. `mirror_to_session: true` writes it into the chat's history, so a reply of "investigate" has it as context.
- **The route is set as one JSON value.** `hermes config set` parses values as YAML: per key, a chat id passed as `'123'` kept its quotes and `{text}` became a mapping.

## Verify

Results on 2026-11-09, Hermes v0.23.0:

| Check | Result |
|---|---|
| Terraform apply | `4 added, 1 changed, 0 destroyed`, matching the read-only plan |
| Queue attributes | visibility 180 s, redrive after 20 receives, SSE-SQS on; topic subscriptions: email and the queue |
| Listeners | `127.0.0.1:8644` (webhook) and `127.0.0.1:47321` (tools) only; `/health` answers `ok` |
| POST with no signature, with a wrong signature | `401`, `401` |
| POST to the default profile's path `/webhooks/alarms` | `404`: the route is bound to `infra` |
| `set-alarm-state` on a test alarm to `ALARM` | received, posted, mirrored into `telegram:<owner>` and deleted in the same second; email arrived |
| Owner replied "investigate" | `infra` read the alarm, its history and a metric (3 calls) and answered from them |
| Empty long polls | not in `calls.jsonl`; a receive with messages is logged as `ok: <n>` |

### What was not tested

- **A replay inside the 5-minute window,** and a request with a stale timestamp.
- **What an ECS EventBridge notice carries.** Plain notices are forwarded as raw event JSON, up to 1,500 characters, masked only for secret-shaped strings. Check that the stopped-container and deployment events carry no container environment before relying on them.

## Queue alarms (stage 2.2)

Added 2026-11-20. Two alarms watch the relay's own queues and notify the same alarm topic, so they also email the owner:

| Alarm | Fires when | Catches |
|---|---|---|
| `<prefix>-hermes-queue-age` | `ApproximateAgeOfOldestMessage` on the main queue is over 900 s (Maximum, one 5-minute period) | Nothing is reading the queue: the relay, `hermes-aws-tools` or the VPS is down |
| `<prefix>-hermes-dlq` | `ApproximateNumberOfMessagesVisible` on the dead-letter queue is over 0 | The relay reads, but its posts keep failing (gateway down for about an hour), so a notice moved to the DLQ |

They split the work because of one SQS rule: a message received three or more times without a delete leaves the age metric ([SQS metrics](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-available-cloudwatch-metrics.html)). With the gateway down, the relay keeps receiving the notice every 180 seconds, so the age alarm goes quiet after the third receive, about 6 minutes in, and the DLQ alarm fires after the 20th receive instead.

The AWS module ([20](20-aws-terraform.md)) creates both next to the queues. An alarm beyond the free 10 costs about $0.10 a month.

Each alarm's notice also goes into the same queue. When the age alarm fires because nothing reads the queue, its own Telegram copy waits there too, so the email is the copy that arrives.

### Verify (2026-11-20, UTC)

| Time | Event |
|---|---|
| 11:21:33 | Both alarms created |
| 11:22:09 | `hermes-aws-tools` stopped on the VPS (the relay is a thread inside it) |
| 11:22:19 | One test message sent to the DLQ |
| 11:24:32 | `hermes-dlq` OK to ALARM, action executed on the topic |
| 11:24:32 | Its notice lands in the main queue, where nothing reads it |
| 11:42:40 | `hermes-queue-age` OK to ALARM, action executed on the topic (18 minutes after the notice arrived) |
| 11:44:30 | Test message deleted from the DLQ; relay started at 11:44:33 |
| 11:44:34 | The relay posts both ALARM notices to `infra` and deletes them (`calls.jsonl`: `receive_message ok: 1`, `delete_message ok`, twice) |
| 11:50:32 | `hermes-dlq` ALARM to OK |
| 11:51:40 | `hermes-queue-age` ALARM to OK; both queues empty |

SNS reported 2 deliveries at each ALARM (`NumberOfNotificationsDelivered`): the email and the queue. The owner confirmed that both ALARM emails (about 11:24 and 11:42 UTC) reached the inbox.

## Undo

```bash
asbots 'hermes -p default config set platforms.webhook.enabled false </dev/null'   # asbots: cheatsheet.md
```

Then remove `AWS_TOOLS_QUEUE_URL`, `HERMES_WEBHOOK_URL` and `HERMES_WEBHOOK_SECRET` from `tools.env` (the relay starts only when the queue URL is set) and `WEBHOOK_SECRET` from `/home/bots/.hermes/.env`, restart both services, and remove the queue from the Terraform that created it.

## Lessons

- SNS can only push to email, a public HTTPS URL or a queue. A server with no inbound ports pulls from a queue instead, and messages wait there while it is down.
- A webhook is a door into a chat. Bind it to loopback and sign every request with a timestamp; Hermes refuses a timestamp more than 5 minutes off, so a captured request can be replayed only inside that window (not tested here).
- `hermes config set` turns values into YAML types. Check the file after setting anything that looks like a number or contains braces.
