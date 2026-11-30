# 26. Alarm explanation (stage 4c.2)

Usually within ten minutes of an alarm, `chief` sends a second message in plain words: what the alarm means, the likely cause, whether this was seen before (with links to the vault notes), and the next step with the runbook link. The first message, from the alarm relay, is unchanged and still has no model.

## Why two messages

The relay posts the notice the second the alarm fires and works with every bot down ([08](08-alarm-relay.md)). That is the page. The explanation is a reading aid, so it may be late or missing without anything being lost. Putting a model into the relay would make the page depend on one.

## How it works

```mermaid
flowchart LR
  AW["alarm-watch<br/>reports/alarms.json"] --> E
  AL["alarm-link<br/>reports/alarm-links.json<br/>PR leads, no titles"] --> E
  RB["vault reviewed/<br/>runbook-&lt;alarm&gt;.md"] --> E
  PM["vault reviewed/<br/>earlier incidents and postmortems"] --> E
  E["alarm-explain.py<br/>pre-run script, files only"] -->|"facts, or wakeAgent false"| M["Haiku words the facts<br/>told to call no tools"]
  M --> T["Telegram: chief's chat"]
```

- **The script decides, the model words.** `generic/scripts/alarm-explain.py` runs every 5 minutes as the pre-run script of the cron job `alarm-explain`. It reads files only (no network, no token) and prints a facts block for each alarm that went to ALARM since the last run. On a tick with nothing new it prints `{"wakeAgent": false}` as its only line, which skips the model run ([Hermes cron docs](https://hermes-agent.nousresearch.com/marketplace/hermes-cron)), so a quiet day costs nothing.
- **The prompt tells the model to call no tools.** The job's cron toolset is `[todo]`, which leaves out the shell, file and memory tools, but Hermes keeps the MCP servers on in a cron turn ([14](14-chief.md): "MCP servers stay on"; Hermes docs: a toolset list that names no MCP server gets every enabled server). So the read-only AWS, GitHub and vault tools are reachable and only the prompt says not to use them. It words the facts, and says "unknown" where they give no cause. A deeper look stays the owner's ask: reply "investigate" to the relay's notice, or, once switched on, tap Approve on the request card ([design](../design/auto-investigate.md)).
- **What the facts hold.** The alarm and its time; whether it is back to OK; the owner's runbook (meaning, checks, fix options, escalation) from `reviewed/runbook-<alarm>.md`; the PR leads of [alarm-link](14-chief.md) ("a lead, not a cause"); and earlier incidents of the same alarm from the vault, as note paths with their summary and root cause. A postmortem replaces its incident's opening note.
- **Waits for the PR leads.** `alarm-link` runs on the same 5-minute tick, so the script holds an alarm up to 10 minutes for its leads, then says "not known". Where the GitHub tools are off (`alarm-link` never ran), it does not wait and says the leads are not available. An alarm older than 3 hours is not explained.
- **One explanation per alarm in 90 minutes**, as `alarm-link` sends one message. A flap inside that time is counted and named in the alarm's next explanation.
- **The first run only marks** the alarms it finds as seen, as the other alarm jobs do. More than 3 new alarms in one tick: three are explained and the rest are named. Two changes in the same minute keep their order, so an OK in the minute of the ALARM is seen.

## Install

Run `chief-setup.sh` as in [14](14-chief.md#steps). It installs `alarm-explain.py` and creates the job `alarm-explain` if it does not exist, and leaves the other jobs as they are. The job exists once the setup has run; the first message comes with the first alarm after that.

## Verify

1. `hermes cron list` shows `alarm-explain`, every 5 minutes.
2. On the server, as the bot user, a dry look at what the next run would send: `python3 ~/.hermes/scripts/alarm-explain.py --dry-run` (without `--dry-run` it marks the alarm as explained). It prints `{"wakeAgent": false}` when nothing is new, and a facts block when an alarm is.
3. A real run: put a low-risk alarm that has a runbook into ALARM yourself (`aws cloudwatch set-alarm-state` is a write, so no bot does it), and expect the relay's notice at once and the explanation within about 10 minutes.

## Not proven yet

- The live gateway skipped the model for `{"wakeAgent": false}` when it was checked on this job ([28](28-investigate-on-tap.md#rolled-out)). Not proven: the wording Haiku gives the shared layout (status line, action line, Why, Seen before). The unit tests cover the script (14 cases), not the model. Check the first real explanation against its runbook, and tighten the prompt in `chief-setup.sh` if it drifts.

## Roll back

`hermes cron remove alarm-explain` as the bot user, then delete `~/.hermes/scripts/alarm-explain.py` and `~/.hermes/reports/alarm-explain.json`. The relay's notice and every other job are unaffected.
