# Terraform for the AWS side

## Goal

A new AWS account gets the alarm path and the bot's read-only identity from one module, [`generic/terraform/aws/`](../../generic/terraform/aws/): the alarm topic, its queue and dead-letter queue, the two alarms that watch the relay, and the tool server IAM user. Then the server's scripts ([06](06-aws-tools.md), [08](08-alarm-relay.md)) take over.

| Resource | What it is for |
|---|---|
| `<prefix>-alarms` (SNS) | CloudWatch alarms and ECS events publish here, from this account only |
| `<prefix>-hermes-alarms` (SQS) | the topic's copy for the server's relay; 180 s visibility, encrypted, 20 receives then the DLQ |
| `<prefix>-hermes-alarms-dlq` (SQS) | messages the relay failed on 20 times |
| `<prefix>-hermes-queue-age`, `<prefix>-hermes-dlq` | the relay stopped reading (oldest message over 15 minutes), or a message reached the DLQ |
| `<prefix>-hermes-collector` (IAM user) | the calls `generic/aws-tools` makes and nothing else; metric data, costs, secrets and IAM denied; every call denied from outside the server's address |

Not in the module, on purpose:

- **The tool server's access key.** A key made by Terraform sits in its state in plain text. [`aws-tools-key.sh`](../../generic/bootstrap/aws-tools-key.sh) makes it and pipes it to the server.
- **The deploy roles' OIDC refusal** ([15, before step 1](15-coder.md#before-step-1-the-github-app-and-the-aws-trust)). Those roles belong to the application's own infrastructure; add the two condition blocks there.
- **An account that already has these resources.** One resource, one owner: if another Terraform project already manages them, do not import them here, or each apply undoes the other's changes.

## Steps

`budget_names` lists budgets that already exist in your account; the module only lets the tool server read them. Leave it `[]` if you have none.

The owner runs these with an admin profile of the new account, reads the plan and says "ok to apply".

```bash
export AWS_PROFILE=<admin-profile>
aws sts get-caller-identity && aws iam list-account-aliases   # the right account, by its ID and alias
mkdir -p ~/.local/state/hermes-ops && chmod 700 ~/.local/state/hermes-ops
terraform -chdir=generic/terraform/aws init -reconfigure -backend-config=path=$HOME/.local/state/hermes-ops/<name>-aws.tfstate
terraform -chdir=generic/terraform/aws plan -var prefix=<prefix> -var 'collector_source_cidrs=["<server-ip>/32"]' \
  -var 'budget_names=[]' -var alarm_email=<owner-address> -out=$HOME/.local/state/hermes-ops/<name>-aws.tfplan
terraform -chdir=generic/terraform/aws apply $HOME/.local/state/hermes-ops/<name>-aws.tfplan
```

**Expect:** 10 to add, 11 with the email. Click the confirmation mail AWS sends. Put the `queue_url` output in the instance file as `AWS_TOOLS_QUEUE_URL`, then make the key with `aws-tools-key.sh` (06, step 3).

**The posture identity (optional).** `-var enable_security_posture=true` adds a read-only role (`SecurityAudit` plus `ViewOnlyAccess`) and one IAM user that may assume it, for the security bot's AWS scan ([25](25-security-bot.md#the-aws-posture-scan)): 6 more resources (the user, the role, the user's policy, the two managed-policy attachments and the role's deny policy), nothing else changes. They live in [`modules/posture`](../../generic/terraform/aws/modules/posture), which this module calls. Its key is made by `posture-key.sh`, not by Terraform.

**An account whose alarm path another project owns.** Applying this module there would duplicate the topic, queues and collector. Use the standalone root [`generic/terraform/aws-posture`](../../generic/terraform/aws-posture) instead: the same 6 resources from the same module, nothing else. Its steps are in [25](25-security-bot.md#standalone-install-for-an-account-that-already-has-an-alarm-path).

## Verify

```bash
terraform -chdir=generic/terraform/aws test
```

Seven test runs on a mocked provider (the identity's own assertions run in `generic/terraform/aws-posture` and `generic/terraform/aws/modules/posture`), in CI on every pull request, plus `generic/aws-tools/test_iam_policy.py`, which fails when the allow list and the calls in `aws_tools.py` differ. They check that the tool server's key works from the pinned address only, that no Allow statement grants a wildcard action, that `GetMetricData` stays denied, that budgets are readable by name only, that the queue sends to the DLQ after 20 receives with both queues encrypted, and that an empty list, or anything but IPv4 /32 addresses, is refused. Changing the expected address made the first run fail, so the tests catch what they claim to.

Not yet applied to any account: the existing instance's resources are managed by its own infrastructure project.

## Undo

`terraform destroy` with the same variables, after deleting the tool server's access key: IAM refuses to delete a user that still has one.

## Lessons

- **The code is the source of truth for a policy, and a test keeps them equal.** The first draft missed `GetMetricStatistics`, a call split over two lines that a grep did not find; `test_iam_policy.py` now reads the calls from the source and fails on any difference.
- **Secrets stay out of state.** Anything Terraform creates, it stores; a key is made by a script that hands it straight to the server.
- **Test policies without an account.** Written as plain values, a policy is checked by `terraform test` on a mocked provider in seconds, in CI, with no credentials.
