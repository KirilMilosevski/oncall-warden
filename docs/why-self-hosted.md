# Why self-hosted

Warden runs on [Hermes Agent](https://hermes-agent.nousresearch.com/docs) from Nous Research, on a server its owner controls. A managed AI on-call service or a hosted bot was the other way to go. This page says why self-hosting fit this setup. It is not a ranking: hosted products do things Warden does not.

## What this setup needed

| Need | How Warden meets it | Where it comes from |
|---|---|---|
| The model holds no AWS key and no GitHub write credential | Tool servers and gates hold the credentials, each under its own Linux user. The tool servers only read | [Sandbox and credential boundaries](architecture.md#sandbox-and-credential-boundaries), [decisions](case-study.md#decisions-and-the-alternatives-rejected) |
| A person decides what changes | A coding job starts only after you approve the exact task, and you merge the pull request. Flagged notes and incident records wait for your tap; other clean notes are filed as unreviewed | [The approval gate](architecture.md#the-approval-gate-from-request-to-pull-request), [the notes gate](architecture.md#the-notes-gate-how-a-note-enters-the-vault) |
| Boundaries you can read and test | Linux users, mounts, network rules and programs with no model, in an MIT-licensed repository | [What enforces each control](architecture.md#what-enforces-each-control), [license](../LICENSE) |
| Keys, notes and logs on your own server | The credentials, the notes vault, the bots' memory and the audit logs live on the server | [Who runs what](architecture.md#who-runs-what) |
| A known server bill | One small server at a fixed monthly price. AWS charges and model use come on top | [What it costs to run](../README.md#what-it-costs-to-run) |
| Learning the whole stack | Building it meant working through Linux, Terraform, AWS, GitHub and the agent itself | The author's own reason |

Self-hosting does not keep all data on the server. The text a model reads goes to the model provider, chat messages go through Telegram, approved changes go to GitHub, the notes vault is backed up to a private repository, and server images go to the hosting provider's backups.

## Why Hermes Agent

Hermes Agent is an open source agent from Nous Research ([source](https://github.com/NousResearch/hermes-agent)). Its [documentation](https://hermes-agent.nousresearch.com/docs) describes the parts this project builds on: it runs on your own machine or server, has a messaging gateway that includes Telegram, runs scheduled jobs, and connects to tool servers over MCP. Warden adds the separation around it: the Linux users, the tool servers and the gates.

## Hosted products

These descriptions come from each vendor's own pages, read on 2026-11-30. Products change, so check the pages.

| Product | What its maker says | How that compared with this setup's needs |
|---|---|---|
| Grok Bot (xAI) | An agent with access to a [computer in the cloud](https://docs.x.ai/grok-bot/overview) that works across connected apps. It runs only on [Cursor-hosted computers in the United States, with no on-premises option](https://docs.x.ai/grok-bot/security-faq). A review step described as model-based [decides which actions need your approval](https://docs.x.ai/grok-bot/approvals-security-and-privacy), and you can add rules that always ask | A broad assistant for many kinds of work. This setup wanted one narrow operations job, on its own server, with the approval for code enforced by a program that has no model |
| [dots](https://openai.com/index/introducing-dots/) (OpenAI) | Always-on agents in ChatGPT that run on [their own cloud computer](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot), connect to thousands of apps, and learn from feedback. Each kind of action can be set to run without asking, run if pre-approved, ask first, or hand off to you, and an auto-review step checks actions | A personal assistant across many apps, hosted by OpenAI. This setup wanted no AWS or GitHub key inside the agent at all, and an approval that a program enforces, not a setting the model works within |
| [AWS DevOps Agent](https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent.html) | An AWS service that investigates when an alert or ticket arrives, connects telemetry, code and deployment data, proposes mitigation plans, and integrates with tools such as CloudWatch, GitHub and Slack | A managed investigator with far wider reach. This setup wanted to build and inspect the boundaries itself |


## Side by side

| | Warden on Hermes Agent | Grok Bot | dots | AWS DevOps Agent |
|---|---|---|---|---|
| Where it runs | Your own server | Hosted computers in the US | OpenAI's cloud computer | AWS |
| Who holds the cloud and code credentials | Tool servers and gates, never the model | The hosted agent, through connected apps | The hosted agent, through connected apps | The AWS service |
| What decides an approval | A program with no model | A model-based review plus your rules | Per-action settings plus an auto-review | The service's own controls |
| Can you read the code that enforces it | Yes, MIT-licensed | No | No | No |
| What it is built for | One operations job: on-call, security, approved fixes | Broad work across apps | Broad personal and work tasks | Incident investigation on AWS |

The reason for Hermes Agent comes down to the second and third rows. A hosted agent is trusted with your accounts and asked to behave. Warden starts the model with no keys and puts every write behind a program the owner can read, test and change. Hermes Agent made that practical: it is open source, runs on your own server, and already has the chat gateway, scheduled jobs and MCP tool servers, so the work went into the boundaries instead of the agent.

## When a hosted service fits better

- You do not want to run, patch and back up a server.
- Your teams need accounts, roles and admin controls that exist today.
- You want a vendor to support it.
