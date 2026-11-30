# Phase 6: paging without Hermes

Status: done. Tested 2026-11-10: an alarm email arrived with the gateway stopped, and the same alarm reached `infra` once the gateway was back.

## Goal

An alarm must reach the owner when Hermes is down. The alarm topic `<prefix>-alarms` has two subscriptions: the owner's email, which SNS sends itself, and the SQS queue the relay reads for `infra` ([08-alarm-relay.md](08-alarm-relay.md)). The email path never touches the server.

```mermaid
flowchart LR
  A["CloudWatch alarm"] --> T["SNS alarm topic"]
  T -->|"SNS sends it"| E["Owner's email"]
  T --> Q["SQS queue<br/>(DLQ after 20 receives)"] -->|"relay, when the gateway is up"| I["infra in Telegram"]
```

The free tier allows 10 alarms.

## Steps

### 1. Check the account and the subscriptions (read-only)

```bash
aws sts get-caller-identity --profile <profile>
aws iam list-account-aliases --profile <profile>
aws sns list-subscriptions-by-topic --profile <profile> --region <region> --topic-arn <alarm-topic-arn> \
  --query 'Subscriptions[].[Protocol,SubscriptionArn]' --output text
```

- **Why the query:** it leaves out `Endpoint`, so the owner's email address is not printed.
- **Expect:** an `email` row and an `sqs` row, each with a subscription ID. `PendingConfirmation` in place of the ID means the email was never confirmed and nothing will arrive.

### 2. Stop the gateway and fire a test alarm (the owner's OK first)

```bash
ssh <host> 'sudo systemctl stop hermes-gateway-<hash>'
aws cloudwatch set-alarm-state --profile <profile> --region <region> --alarm-name <alarm> \
  --state-value ALARM --state-reason "phase 6 paging test"
aws cloudwatch describe-alarm-history --profile <profile> --region <region> --alarm-name <alarm> --max-items 2
```

- **Why `set-alarm-state`:** it changes only the alarm's state, and CloudWatch sets it back from the real metric at its next check. It runs every action on the alarm; pick one whose only action is the topic (`describe-alarms` shows `AlarmActions` and `OKActions`).
- **Expect:** the history shows `Successfully executed action` on the topic, and the owner gets the ALARM email.

### 3. Start the gateway

```bash
ssh <host> 'sudo systemctl start hermes-gateway-<hash>'
```

- **Expect:** both bots log `telegram connected` within a minute, and the alarm reaches `infra` within one visibility timeout (180 seconds).

## Verify

Results on 2026-11-10, UTC:

| Time | Event |
|---|---|
| 09:47:57 | Gateway stopped |
| 09:47:58 | `<prefix>-<alarm>` OK to ALARM; action executed on the topic |
| 09:47:59 | Relay: `relay error: URLError` (the gateway was down); the message stayed in the queue, not visible |
| — | The owner received the ALARM email |
| 09:48:54 | Gateway's webhook listening again; both bots reconnected to Telegram by 09:49:15 |
| by 09:49:40 | CloudWatch set the alarm back to OK (no OK action, so no message) |
| 09:50:59 | Relay retried after the 180-second visibility timeout; the webhook answered `200` and `infra` got the alarm |

`infra` got the ALARM at least 80 seconds after the alarm was OK again, so an alarm delivered after an outage may be stale. Check its state before acting.

### What was not tested

- **A gateway outage over an hour.** The relay keeps receiving the message about every 180 seconds, and after 20 receives the queue moves it to `<prefix>-hermes-alarms-dlq`, so `infra` never sees it. The email still arrives, and the `hermes-dlq` alarm emails as well ([08-alarm-relay.md](08-alarm-relay.md#queue-alarms-stage-22)). Read and delete the dead letter after the outage.
- **The whole server or the relay down.** Then nothing receives the message, so it never reaches the dead-letter queue. It waits up to the queue's 4-day retention and arrives stale when the relay returns. The `hermes-queue-age` alarm emails once a notice has waited 15 minutes.
- **The email from a real alarm,** as opposed to a state set by hand. The SNS path is the same.

## Undo

Nothing to undo: the alarm returned to OK by itself, and the gateway runs again.

## Lessons

- **An alarm during a short outage is delayed, not lost.** The relay deletes a message only after the gateway answers 2xx (`post_webhook` in `generic/aws-tools/aws_tools.py`), so a failed post leaves it hidden in the queue until the visibility timeout ends.
- **The dead-letter queue sets the limit.** 20 receives at 180 seconds is about an hour of gateway downtime while the relay runs; after that only email carries the alarm.
- **Email is the path that doesn't depend on the server.** That is the whole point of phase 6: SNS sends it whatever state the VPS is in.
