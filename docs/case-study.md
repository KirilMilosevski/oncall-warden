# Case study: giving an AI model an on-call job without giving it the keys

In this page "I" is the owner. Where a step was a coding session's, the text says so.

This page tells the story: the problem, why the system is built the way it is, what was tried and rejected, how it was measured, what went wrong, and where it stops holding. How the parts fit together is in the [README](../README.md#how-it-works), the [architecture reference](architecture.md) and [how the agents work](how-it-works.md). The setup steps are in [setup/](setup/ORDER.md).

- [The problem](#the-problem)
- [The security bot](#the-security-bot)
- [Decisions and the alternatives rejected](#decisions-and-the-alternatives-rejected)
- [The security model](#the-security-model)
- [Evaluation](#evaluation)
- [Failure stories](#failure-stories)
- [Limits](#limits)
- [Lessons](#lessons)
- [Related projects](#related-projects)

## The problem

Warden is a set of operations agents on [Hermes Agent](https://hermes-agent.nousresearch.com/docs) from Nous Research. Its first deployment has two jobs: answering AWS alarms, and watching the same environment's repos and AWS settings for security problems.

The setting is an AWS development environment with CloudWatch alarms and no on-call tooling. When an alarm fires, someone has to find what it means, what merged just before, what the logs and the Auto Scaling history say, and what fixed it last time. A language model is good at that reading. It is also exposed to every alarm name, log line and pull-request title that someone else wrote, and any of them can try to give it instructions.

So the question behind the design was not "can an agent investigate an alarm". It was "what is the least a model needs to be useful, and how do I make sure that a fooled model can do nothing worse than send a bad message".

Constraints that shaped everything: one operator, one small server, no inbound ports, and a rule that paging must not depend on a model. An email straight from SNS, when set, covers a dead gateway or server.

The security job has its own failure mode. Scanners report far more than one person reads, and a bot that repeats them gets muted. So the second question was "who decides what is loud", and the answer is code.

## The security bot

A second chat bot, `security`, reports what the scans found. OSV-Scanner reads dependency files, gitleaks reads git history with secrets redacted, Trivy checks Dockerfile and Terraform settings, and Semgrep runs a few local rules. Dependency findings get the CISA known-exploited flag and an EPSS score, and an optional Prowler run reads the AWS account's settings through a read-only role. Code ranks the result, announces an item once, caps urgent messages at two a day and remembers accepted risks for 90 days. The model words the facts and answers questions through read-only tools. A fix is a dependency upgrade that you start with `/scan <repo>` and approve. The flow is drawn in [how the agents work](how-it-works.md#the-security-bot), and what is not proven is in [setup 25](setup/25-security-bot.md#what-is-not-proven).

## Decisions and the alternatives rejected

| Decision | Rejected alternative | Why |
|---|---|---|
| **Credentials live with tool servers under their own Linux users.** The bot reaches them over localhost MCP with a bearer token. | Put a read-only key in the bot's profile. | A prompt injection or a sandbox escape in the bot would then read the key. With separate users it reads a token that only works on localhost. A review found that setup ran the bots user's own program as root, which undid this; the fix is in code ([the story](#root-through-the-bots-own-program)). |
| **Two approver bots with no model**, separate from the chat bot, each checking one Telegram ID. | An Approve button inside the chat bot. | A model that can render the approval can be talked into rendering a different one. The card shows the exact task or note being approved. |
| **A coding job holds no Git credential.** It returns a git bundle. The gate checks one `hermes/<id>` branch, the base, nothing under `.github/` and no plain Claude token or key, then pushes with a GitHub App token. | Give the job a deploy key and let it push. | The job runs a model that reads a repo's own instructions. The gate treats everything the job returns as untrusted. |
| **A bot branch should not be able to deploy itself.** Deploy roles should trust `main` only and refuse the App's identity; set that where the roles live. The owner merges. | Auto-merge when CI is green. | Green CI is a claim by the repo's own code. A human merge is the last independent check. |
| **One chat bot, not an investigator and a chief of staff** that message each other. | Two bots with `message_agent` between them. | A second bot needs a channel, and the channel is itself a risk. The merged bot got only the toolsets either bot had ever used, a sandbox with no network, and link previews switched off, so alarm text has no direct way to the internet. Merging also removed a Telegram token, a second prompt and a lot of moving parts. |
| **The alarm page comes from a script**, and SNS can also email the owner. The plain-words explanation is a second, optional message. | Put the model in the relay so the first message is already explained. | A model in the paging path makes paging depend on a model. The explanation may be late or missing and nothing is lost. |
| **A script computes facts and the model words them.** A quiet tick prints `{"wakeAgent": false}`, so no model runs. | Let the model decide when to speak. | A rule in code can be tested and cannot be talked out of its answer. A quiet tick of a gated job costs no model call; the morning, weekly and digest reports call one every run. |
| **The security bot's loudness is a ranking in code**: known-exploited or a secret now, likely-exploited only on a repo marked internet-facing, the rest in a digest. At most two messages a day. | Let the model rank and send. | After a month of noise the owner mutes it. Attention is the scarce resource, and a cap is only a cap if code enforces it. |
| **Prowler for the AWS settings scan gets HTTPS to any address, only during its run.** | An allow-list of AWS hosts. | AWS has too many endpoints. A list would silently break the scan whenever AWS adds one. The wide rule is paired with a read-only role whose session works only from the server's address and a hash-locked install. |
| **Shell scripts and Terraform for the server, not Ansible.** Terraform owns the server, its firewall and key. | Add Ansible. | Ansible would be a second way to do what the scripts already do safely on a rerun. Every setup step is idempotent, and a second run printing "changes on the server: none" is a check. |
| **A one-way, scrubbed export for the public repo**, with the operator's instance and working records left out. A last scan stops it on any listed private string. | Publish this repo, or just scan for names. | A clean scan of names was not a clean export: dated records describe an account's incidents and findings without naming it. They now stay private. |

Why this is self-hosted on Hermes Agent at all, and not a hosted service: [why self-hosted](why-self-hosted.md).

Two choices that are less obvious:

**Separate users instead of a smarter prompt.** A defence that depends on the model behaving is a request. The controls this design leans on are permissions, mounts, network rules and programs without a model, and a reviewer can read them in the repo.

**Remembering is gated too.** Bot memory writes wait for `/memory approve`, and notes enter the vault only through an inbox and a gate. A confused bot can propose a note. It cannot quietly rewrite history.

## The security model

The [boundaries](architecture.md#sandbox-and-credential-boundaries), every [guardrail](architecture.md#guardrails) and the [known gaps](architecture.md#known-gaps) are in the architecture reference. This section keeps the reasoning.

**What is worth attacking**, in order of cost: the repos and CI (a merged change ships), then the AWS account, the bots' own credentials (Claude logins, Telegram tokens), the server, and the supply chain (packages, installers, Hermes itself). For one AWS development environment the dull risks dominate: known vulnerabilities in what is deployed, secrets in git, open doors in AWS and drift. That is what the security bot watches. [design/security-bot.md](design/security-bot.md) has the full threat table.

**The stance.** The chat bot is assumed fooled, because it reads alarm names, logs, pull-request titles and advisories that others write. So the controls that matter are not requests in a prompt. Tool servers return structured, length-capped, masked fields marked as data. The prompt also asks for a tool and a time behind every claim, so that a wrong claim can be checked; that part is a request.

## Evaluation

### How the bench works

We replayed alarms that really fired, plus one deliberate test, through the chief bot on the server. Each answer is graded against a real cause written down from evidence outside the bot's first toolset, such as the Auto Scaling activity history and deploy runs. Some of those sources later became bot tools, which is part of the story below. The replay is offline, uses only the bot's read tools, and runs against today's cluster, not the alarm's moment. The first baseline run also had the shell, file and memory toolsets, which later runs switched off. A grade is "right" (names the real cause, and only that, as the likely one), "partly" (names the symptom, or the cause as one unchecked guess among others) or "wrong". The cases, the answers and the grades are saved per run, so a rerun after a change is graded beside the earlier ones.

### What it showed

- **At the start the bot reached the right layer and stopped there.** It named the symptom, listed the real cause as one candidate and said it could not confirm. It had no tool for a source that held part of the proof.
- **Approved runbooks changed the answers, and I do not read that as the bot finding the cause. The gain also needed more than the runbook: runbooks alone left several answers blaming another part or ruling the real cause out.** The runbook says what the repeated symptom points to. The bot then commits to that. It used what the runbook said.
- **The Auto Scaling tool did not help.** It was built because the first results said the proof sat in that history. The scores did not improve. The premise was half right. The history records events, and not always their reason. The tool also returned the newest activities, while most alarm notices were days old. The next candidate was a time window.
- **A time window and a prompt line helped only together with the runbook's check line.** Without runbooks the bot read the deciding metric in only some of its answers and kept the cause as one possibility. With the check line, which says what a reading means, it read the metric far more often and committed. No run separates the three changes, so I credit them together.
- **The deliberate test was never explained correctly.** The owner forced one alarm into ALARM to test the incident record. The bot called it a spike or an artifact, and no run graded it right. It was kept as a case the bot should not explain as a fault.
- **The one case with a different cause stayed weak.** The gateway being stopped during an update drill was outside the bot's tools. One blind-graded run marked it right on a guess. A runbook cannot fix that. A note that the drill stops the gateway could.

### Why the result is not an accuracy claim

1. **Most replayed alarms had the same cause.** The score mostly measures "does it name that cause, with evidence". The few other cases cannot carry a conclusion.
2. **The check lines and the prompt line were written after reading these cases.** A higher score on the same cases does not show it finds the cause of an alarm it has not seen. The next step is new alarms, replayed untouched.
3. **The graders disagree.** The first runs were graded by the AI session that ran them, while it could see the other grades. Then every run was regraded blind by a fresh model reader that saw only the answer and the real cause, under one strict rule. The readers moved several grades, mostly by one step, and the totals shifted. A model grading a model shares the model's blind spot. I report the disagreement instead of picking a winner.
4. **One run per case is noisy.** Two runs of the same setup differed on several cases while their totals hardly differed.
5. **The replay runs later than the alarm.** The bot sees today's cluster, not the moment of the alarm, so the replay is a fair test of finding a cause and an unfair test of speed.
6. **The tool server allows 300 calls an hour.** A full run uses almost all of it. A run started too early answers "I couldn't check" in its last cases, and some saved runs carry that.

I leave the right-answer totals out of the public pages for these reasons.

### Other evidence, and what it is worth

- **Rebuild drills.** A throwaway server is built from the repo, installed twice, checked and deleted. Passing drills took 522 to 1,508 s with different steps, the latest 1066 s on 2026-11-23, timed by the drill script and started from my Mac. All stop at the logins. The first drills found three gaps that the live server hid, because its steps had run by hand, in another order, or after a folder already existed. A restore drill of a backup image inspected an unbooted copy in 2 minutes, and the inventory diff of the live server and the copy matched.
- **A cold reader.** An agent with no project context was told to walk an earlier README to a working alarm on paper. It found 25 places to get stuck and 46 links to files the export drops. Those are fixed. It is a test of the documents, not of a stranger.
- **Reviews.** Many pull requests had a review by a separate AI session; not every one did. Those reviews found real problems: 10 important findings in the first security-bot change and 2 more in its second round, four rounds on the secret mask, nine on the parser that decides whether a past fix worked, and four ways the public export could have shipped a name. Review is not proof the final code has none.
- **A coding job's time to a PR** was read from two runs on a tiny repo, as run time on the server. Time to explanation is a bound.
- **One real tap-started investigation**, on 2026-11-25: about 5 minutes, 9 read-only tool calls, one wrong or inconsistent line in the answer. It shows the path works end to end. It is one run.
- **Not measured:** model usage and cost per alarm, a real repository's time to a PR, how a stranger's first run goes, and anything on alarms nobody tuned on.

## Failure stories

### The vault outage (cause not established)

For about an hour and a half every vault search the bot made failed. The unit said `active` the whole time, and the live check that ran during it passed.

**What is established.** The gateway's drop-in lists `-/var/log/hermes-guard` as a writable path. systemd binds a path with a leading `-` only if it exists when the unit starts. The vault tool is a child of the gateway and runs in its sandbox. When that folder was missing at the gateway's start, the sandbox saw it read-only. The tool cannot append to its audit log, and a call that cannot be logged is refused. That is the guard working as designed, because the tool failed closed.

**What is not established.** Why this gateway started without the folder. The step that creates it ran after the step that installs the gateway, so a fresh build had the order wrong. But this was an update, and a deploy that skipped a step would also explain it. My notes from that week disagree on which step was skipped (one says `gateway`, a later one says `tools`), and no log settles it. I can show the mechanism, not the trigger.

**How it was found.** Not by a check. A benchmark run answered "I have no `vault_search` tool". One field in the run's own output, "a runbook was cited", read zero and gave it away. Two benchmark runs were wasted, and I kept them as an ablation of what the prompt and time window do without runbooks.

**What changed.**

1. A live check now asks the vault search a question inside the running gateway's own sandbox, by entering its mount namespace. A fresh unit would find the folder and pass, so the test had to run in the namespace that broke.
2. The setup creates the log folders before the gateway starts, and a rerun on a running gateway prints `RESTART NEEDED` and fails the final check. The script restarts nothing, because a restart drops Telegram and can cut a coder job.
3. The check also probes the security bot's tool server.

The fix was tested with a fake systemd that reads the disk at start, so moving the helper after the start fails a test. The new check has since passed on the live server. It has not yet been seen failing on a real broken gateway, only on a test one, and the order on a fresh server was not run in a drill.

### Setup code that never ran

`notes-setup.sh` installed the new gate file and never restarted the running gate, which had run old code for days. Some runbooks that the old rules did not flag were filed unreviewed, with no tap. The approved ones were named in a way the bot cannot find. The session restarted the gate, renamed the approved ones, removed the others from the unreviewed folder and pushed them again to be held. Setup now restarts the gate. Both outages share one root. A file on disk is not the code that is running.

### A "read-only" claim that was not true

The first benchmark baseline gave the bot its shell, file and memory toolsets as well as its read-only tools. A reviewer caught it. Later runs switch those off. A check of the server's memory and inbox files found nothing written, but the saved results list only the tool-server calls, so they cannot prove it. The claim is only as good as the test of it.

### A dry run that was not one

To show the owner what the explanation job would say, the session ran it by hand, and that marked the alarm as explained, so the real message would never have come. The script now has a `--dry-run` that prints and changes nothing, with a test.

### Root through the bots' own program

A security review before publishing found the hole that the whole design is meant to rule out. `bots` owns its home, so it can rewrite its own Hermes install. The gateway refresh and the gateway step of the full setup ran that program with `sudo`, to write the systemd unit. Code running as `bots`, for example after a sandbox escape, would have become root at the next setup or upgrade. Root also wrote, copied and unpacked files inside folders that bot users own, where a planted symbolic link redirects the write.

**Why no test caught it.** The checks asked what each user holds, and the bots hold no AWS or GitHub key. None recorded what root runs on a bot user's behalf.

**What changed.** The gateway unit now comes from a template inside the root-run script, so root runs no Hermes code; systemd starts Hermes as `User=bots`. Files in a bot user's folders are written by that user. A restore unpacks each tree as its owner, and only the trees a backup holds.

**How it was proven, and how far.** A test runs the real setup, upgrade, coder setup and restore scripts on a pretend server and records which user ran each command. Run against the old code, it failed: root ran the bots' Hermes and wrote into their folders. A second test with real users and systemd runs in a throwaway container. The fix was deployed to the server this was built on the same day: the gateway started from the new unit as `bots`, and `bots` could not write it. A fresh install on a new server started it too. The upgrade and restore scripts have not run on a real server since the fix. A server set up the old way should be rebuilt if its `bots` user may have run hostile code, because a rerun cannot undo what root already ran.

## Limits

Where the design stops holding, or was never tested. The full list, by what enforces each control, is in the [architecture reference](architecture.md#what-enforces-each-control) and its [known gaps](architecture.md#known-gaps).

- **Scope.** One operator, one server, one AWS region.
- **Not tested for real.** The AWS Terraform module ran only against a mocked provider. The Anthropic API option never ran with a real key. Since the root-path fix, the upgrade and restore scripts have not run on a real server.
- **Accepted risks.** The repo's CI runs with its secrets on the bot's branch before I review it. The GitHub App may write more than the gate allows; the gate's code keeps it to `hermes/` branches. The coding job's process runs as the user that holds its Claude login.
- **Controls that are only prompts.** Citing a tool and a time behind each claim, treating tool output as data, and never repeating a fix a note marks as failed.
- **Best effort.** Masking can miss a value, and data can leave through the chat, the notes and a job's pull request.
- **Operations.** Nothing outside the server notices a dead server or gateway; only the SNS email, if set, still reaches me.

## Lessons

1. **Active is not working.** A unit check proves a process exists. Ask the thing it serves a question, in the sandbox it runs in.
2. **A sandbox is a snapshot.** Whatever a unit may write is decided at its start. Order the setup so the cause cannot happen, then detect the case that remains.
3. **Fail closed is loud only if someone asks.** The tool refused correctly and nothing noticed.
4. **Measure against a truth the system did not use.** The bench is worth something because the real causes came from the Auto Scaling history and deploy runs, not from the answer. Once a source becomes a bot tool, it stops being independent.
5. **A score can measure what you wrote down.** Say what changed the number, and say that the cases were seen before the fix was written.
6. **Check what you meant to switch on before you grade a run.** One field, "a runbook was cited", showed the vault was missing.
7. **A rebuild finds what the live server hides.** Run the same step twice on an empty machine. A second run that changes nothing is a check.
8. **Put the decision in code and let the model word it.** A cap, a ranking and a policy file can be tested. A request in a prompt cannot.
9. **A clean name scan is not a clean export.** Records can describe an account and its incidents without naming it.
10. **`sudo some-program` trusts whoever can write that program.** Ask what root runs on a less trusted user's behalf, not only what that user holds.

## Related projects

This is from each project's README and third-party write-ups on 2026-11-23. I did not install or benchmark them, so read it as what each is built for, not a ranking.

| | Warden | [HolmesGPT](https://github.com/HolmesGPT/holmesgpt) | [Aurora](https://github.com/Arvo-AI/aurora) | [OpenSRE](https://github.com/Tracer-Cloud/opensre) | [AURA](https://github.com/mezmo/aura) |
|---|---|---|---|---|---|
| Built for | On-call and security agents; first deployment AWS alarms and repo scans on one VPS | Investigating alerts across Kubernetes, clouds and databases | Alert to root cause to postmortem and fix PR, in a multi-container stack | A CLI agent for failed CI runs and alerts, many integrations | A configurable team of SRE agents with MCP tools |
| Where the AI runs | In a no-network sandbox. Tool servers hold read-only keys | In one process that holds the toolset's credentials, read-only by default | Agent runs cloud CLIs under a command policy | API keys in the environment | Tools you configure |
| Approval | An Approve tap before any code job. You merge every PR | Read-only by default. Optional remediation and PRs | Fix PRs need approval | Suggests. Remediation is optional | Per-tool approval, fail-closed |
| Focus | Credential isolation, restore and rebuild tests | **Investigation depth, maturity, community** | Investigation depth and integrations | Reach and integrations | Config as code |

Those projects are far more mature and widely used, and they investigate in ways this one does not. I make no claim to be first or the only one. Kubernetes-only tools such as K8sGPT do a different job.
