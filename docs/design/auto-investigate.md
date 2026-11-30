# Investigate on a tap: chief's read-only look at a new alarm, started by your Approve

Status: built and off by default. It has run once end to end on a real alarm: card, tap, one turn, evidence in the chat. One run is no accuracy claim, and the turn limit is untested ([setup 28](../setup/28-investigate-on-tap.md)). The text below is the design as reviewed before the build.

The owner asked for evidence in Telegram about a new alarm "only after I press Approve, not automatically". An alarm is in `chief`'s chat within a second (the relay, no model). Today a deeper look starts only when the owner types "investigate" and waits. This design adds a card with an **Approve** button. A tap starts one read-only investigation turn that posts evidence in the chief's chat.

## Decisions

1. **A tap starts it, never an alarm.** The notice and the SNS email stay first and untouched. A script drafts one request card per alarm (no model). Nothing reads a log, calls a tool or calls a model until the owner taps Approve.
2. **The tap goes through the note gate that already exists.** The gate already holds notes for a tap. No Hermes feature turns a button tap into a model turn (see Hermes facts), and a second poller on the same bot token would conflict. The request is a held note. Approving it makes the gate write one small file into `requests/`, a folder only the gate can write and the bots user can read. It is outside the vault, so `vault_search` never sees it and it is not committed. The bots user cannot forge an approval.
3. **One agent cron job runs the approved request.** `alarm-investigate` (every 5 minutes, pre-run script, `{"wakeAgent": false}` on a quiet tick) wakes the model only for an approved request. A quiet day costs nothing, as `alarm-explain` does today.
4. **Off by default.** `INVESTIGATE_ON_TAP=no` in the instance file. The setup script then creates neither job. The rollout is the owner's later decision.

```mermaid
flowchart LR
  AL["alarm-watch<br/>reports/alarms.json"] --> ASK["alarm-investigate-ask.py<br/>no model, every 5 min"]
  ASK -->|"request note, one per alarm"| GATE["notes gate<br/>holds it for a tap"]
  GATE -->|"card with Approve / Reject"| OWNER["owner's approver bot"]
  OWNER -->|"Approve"| REV["gate's requests/<br/>KEY.json<br/>gate-written"]
  REV --> RUN["alarm-investigate.py pre-run<br/>reads approvals, caps"]
  RUN -->|"wakeAgent false, or one request"| M["Haiku turn<br/>todo + read-only MCP"]
  M --> T["chief's Telegram chat"]
```

## Hermes facts this rests on

Checked on 2026-11-24 against the live docs and `NousResearch/hermes-agent` `main`. The docs show no version, so everything marked "pinned" is unproven on `HERMES_COMMIT`.

| Question | Live docs and source | On the pinned version |
|---|---|---|
| Does a tap on a bot-sent button start an agent turn? | Not found. Buttons exist for clarify choices, exec approvals and slash confirms, each resolving a pending item. No `reply_markup` on `send_message`, the webhook adapter or `hermes send`. | The card therefore comes from the note gate (own token, own poller), and the run is a cron job that reads what the gate wrote. |
| Cron tools: doc 26 says "no tools", doc 14 says `todo` only with MCP servers on | Docs: "a list that names no MCP server gets every enabled server"; `no_mcp` drops them all. Cron always drops `messaging` and `clarify`, and `cronjob` unless `cron.allow_agent_scheduling`. Doc 14 is right, doc 26 is wrong, and this change corrects 26. So today `alarm-explain`'s turn can call the MCP tools too; only its prompt says not to. | Doc 14 recorded `hermes tools list --platform cron` as `todo` plus MCP `github` on 2026-11-11. That lists tools; it does not prove a real cron turn called one. The bench proves the chat path only (`hermes chat -t todo` still reaches the MCP tools). |
| Per-job toolsets | Set through the agent's `cronjob` tool or `jobs.json`; not found as a `hermes cron create` flag. | The job inherits `platform_toolsets.cron: [todo]` plus the three read-only MCP servers. We cannot narrow it per job, and the design does not need to. |
| Turn limit for a cron turn | Not found. Idle timeout `HERMES_CRON_TIMEOUT` defaults to 600 s of idle time; a turn that keeps calling tools is not cut by it. | `agent.max_turns 25` is set globally by `chief-config.sh`; whether cron honours it is **not proven**. The tool servers' own caps are the limit that does not depend on it. |
| Pre-run gate | `{"wakeAgent": false}` as the last stdout line skips the model and any delivery. Stdout otherwise becomes a "Script Output" block in the prompt. | Doc 26 already lists the live gateway honouring it as unproven. Same here. |
| Memory, skills, SOUL | Persistent memory loads in a cron turn; context files do not without `--workdir`; SOUL.md in cron: not found. | The turn may read memory that chat turns wrote (an injection path, below). It has no memory tool, so it cannot write it. Whether chief's SOUL loads is unproven, so the job prompt carries the evidence, `asg_activity` and runbook rules itself. |

**What the turn can use, resolved:** `todo` plus the `aws`, `github` and `vault` MCP servers. Every tool on them only reads (`vault_search` is the only vault tool, by its `include` list). No shell, file, memory, web, browser, delegation, coder or `message_agent`: the cron row `[todo]` leaves out terminal, file and memory, `agent.disabled_toolsets` names the rest, and `bot_mode_protocol false` stops `message_agent`. A test pins this list and the install check prints `hermes tools list --platform cron` (see Verify).

## What each piece does

**`alarm-investigate-ask.py`** (cron, `--no-agent`, files only). It reads the changes to ALARM in `reports/alarms.json`, oldest first (two changes in one minute keep their order), and for each that is new, fresh and not a flap drafts a request note into chief's notes inbox. The note is a fixed template and nothing else:

```
Source: chief's investigate script, from the alarm watch
Type: Investigation request
Request: <alarm> <YYYY-MM-DD HH:MM>Z
Alarm: <alarm>
```

The alarm name must match `[A-Za-z0-9_-]{1,39}` and must not hold a credential word (token, secret, password and the gate's other words), which the gate would hold with only a Reject button. A longer or odder name is skipped and counted, never copied: the gate withholds any run of 40 name characters as an encoded blob and then offers only Reject, and every fixed line carries a label so the gate's line-joining cannot extend a run. No log, PR title or alarm reason enters the note.

**The note gate** gets one rule, `request_of(text)`. A note is a request only if its **whole text** equals the template above for a name and time that parse, and only in `inbox/chief`. A note that merely contains a `Request:` line is an ordinary note with its ordinary rules, and a note can never be a request and a runbook or incident at once, because the request check runs first and needs the whole template. A request is always held (reason "investigation request"), and its card head says what Approve starts. Approving one writes `requests/<sha256 of bot, alarm and time>.json` through `write_atomic`, holding the bot, alarm, time and the gate's own approval time. If that file already exists the gate leaves it and replies "Already approved." The gate keeps at most 6 held requests, drops a held request whose **alarm** is older than 6 hours, refuses a tap on one that is within 10 minutes of the 6-hour limit (it could miss the run script's next tick) or in the future ("Too old to investigate. Reply investigate.", no record written), and does not count requests toward the 20 held notes, so untapped cards cannot block incident records. The block runs the other way too: a full queue of 20 held notes does not stop a request. Before the cap check the gate runs a request lane over chief's inbox. It lists up to 1,000 names, opens at most 50 small regular files per scan (newest first, a file it read and refused is skipped until it changes), and on the same open handle that removes a file checks that its text is the exact template and that a tap could still start it. Only such a file is taken, and only while fewer than 6 requests are held, so a bot cannot use the lane to skip the 20-note cap, flood the owner or make a scan unbounded. Every other file stays where it is for the normal pass. A file name never decides anything. The gate never promises more than it decides: its reply to a valid tap says the run happens within 10 minutes unless today's 6 runs are used.

**`alarm-investigate.py`** (pre-run script of the agent job, files only). It reads `requests/*.json` (a partial or unreadable file is skipped and not recorded). For the oldest request not yet run, whose alarm time is under 6 hours old (measured from the alarm, not the approval) and inside the cap, it prints a facts block: the alarm and time re-validated with the same pattern, how long ago it was approved, the runbook path if one exists, and the instructions. Nothing else from the file is printed. It records `alarm time` as run before the model starts, so a crash gives silence, never a second run; the card's answer to Approve says it runs within 10 minutes unless today's 6 runs are used. A tick with nothing to run prints `{"wakeAgent": false}`, and so does a tick where the script itself fails (the error type goes to stderr), so a crash never leaves a tool-holding turn to wake. The ask and run scripts keep separate state files (`investigate-ask.json`, `investigate-run.json`), so two jobs never write one file.

## 2. Volume

| Control | Where | Value |
|---|---|---|
| One card per alarm per time | `ask` state keyed by `alarm time` | a change to ALARM is asked once; the gate refuses a second approval of the same key, and `run` keys "already run" by the same key |
| Flap rule | `ask` | one card per alarm in 90 minutes (the same window `alarm-explain` uses); later changes are not offered again |
| Cards per tick | `ask` | at most 3, the rest wait for the next run while they are fresh |
| **Daily cap, in code** | `ask` and `run`, UTC day | 6 cards offered and 6 runs. Over the cap, `ask` stops drafting and prints one plain notice that day: "Daily investigation limit (6) reached. Reply 'investigate' to ask chief by hand." `run` refuses a seventh run even if a record exists, and stays silent (the card's reply says today's runs may be used up) |
| Held requests | the gate | at most 6 held, none older than 6 hours, and not counted in the 20-note limit |
| Stale | `run` | an alarm older than 6 hours is not run; one tap runs one request |
| Tool calls | the tool servers | AWS and GitHub: 300 calls an hour each (`CallCap`) and a daily policy cap through `hermes_guard`; the vault tool: its daily policy cap only. **These caps are shared** with `alarm-watch`, `deploy-watch` and `alarm-link`. A looping turn that uses them up blinds those jobs, and with them `alarm-explain`, `incident-record` and the ask job, until the window or the day resets. This is the worst case, and it is why the preconditions below are a rule, not advice |
| Model calls | `cron.model` (Haiku) | one turn per approved request, 6 a day at most. The bench's median answer took about 40 s on chief's chat model; Haiku on cron was not benchmarked. |

The daily cap lives in a bots-owned state file, so a fooled turn would need a file tool to reset it, and it has none. The tool servers' policy caps are the limit that does not depend on that file.

**Preconditions for turning it on** (the setup doc lists them as a checklist, and `INVESTIGATE_ON_TAP=yes` is the owner's call after them):

1. Untested: a real cron turn on the pinned version stops at `agent.max_turns` (or another turn limit the owner sets). Without it a looping turn is bounded only by the tool caps above.
2. `{"wakeAgent": false}` skips the model on the live gateway. Checked live once on `alarm-explain` before the switch ([28](../setup/28-investigate-on-tap.md#rolled-out)). If the gateway ignores it, a tick would wake a tool-holding turn 288 times a day. The prompt also says: with no FACTS block, call no tool and send nothing.
3. A cron reply sends no link preview. The setting is off. One scheduled message was checked and showed no preview, which is one message, not a proof for every reply. The connector's own messages were checked in [14](../setup/14-chief.md).

## 3. Prompt injection

The turn reads alarm reasons, log lines, PR titles and vault notes, and nobody reads it before it acts. The tap makes the owner approve the *start*, not what the turn reads.

What a fooled turn can do, and what limits each:

| A fooled turn can | Limit |
|---|---|
| Call more read tools than it needs | Only the read-only tools exist; per-call size caps and masking (`hermes_mask`); 300 calls an hour per server; daily policy cap; the one-approval-one-run rule |
| Put data it read in its Telegram reply | The reply goes only to the owner's chat (`deliver telegram:<owner chat>`; `messaging` is dropped from cron). Previews: precondition 3. Output is masked at the tools. The 1,500-character cap is in the prompt only; Telegram's 4,096-unit limit is Hermes' delivery to handle, not proven for a long cron reply |
| State a wrong cause with confidence | The prompt allows only claims with `[tool time]` evidence and "unknown"; the owner reads it, and the fix is a draft, never an action |
| Ask for a write | It has none: no shell, no file, no memory, no web, no coder, no cronjob. A "fix" is text in the same message |
| Make another run start | A run needs a gate-written approval. The turn has no way to write the vault, and the bots user cannot write `reviewed/` |
| Start a loop | Precondition 1, the idle timeout (600 s) and the shared tool caps, with the worst case named in Volume |
| Plant text in memory for the next turn | Chat turns can write chief's memory after reading alarm and PR text, and the cron turn loads it. This turn cannot write memory. It is the same data-not-instructions boundary as every chief turn, and the controls above apply to whatever it reads |
| Forge or replay a request | Chief's chat sandbox can write chief's inbox, so a fooled chat turn can draft a request. It can only draft the fixed template, which still waits for the owner's tap, and it cannot write `requests/`. A draft that mixes in a runbook or incident line is not a request |

The request note carries no injected text: the ask script copies only a validated alarm name and fixed words, the gate accepts only the exact template, and the run script validates the name and time again before printing them.

The prompt names every untrusted source as data and forbids instructions found in them. This is the same instruction every other prompt carries; it is a mitigation, not the control. The controls are the missing tools and the caps.

**Out of scope:** if a future change gave this job any write tool, a shell or a vault write, the reasons above for running it unattended would no longer hold. Test `test_toolsets_are_read_only` fails on any such row.

## 4. The relay notice stays first

No file of the relay or the email path changes (`aws_tools.alarm_text`, the SNS topic). The card is drafted at the earliest 5 minutes after the alarm, after the relay's notice. If the notes gate, the ask job or the agent job is down, the notice and the email still arrive, and "investigate" typed by hand works as today.

## 5. Output

The investigation reply uses the shared layout ([message-format.md](message-format.md)): line 1 icon, what happened and where; line 2 `→` what to do; then `Why:`, `Impact:`, `Seen before:` only where they apply; links last; at most 8 lines per alarm and 1,500 characters.

- Each statement of fact ends with `[tool time]` (`[recent_logs api 11-24 13:02:11Z]`). A claim with no tool line says `[no evidence]` or "unknown". "Unknown" is a complete answer.
- It runs the runbook's read-only checks, follows the prompt's `asg_activity` rule, and searches the vault. Whether the SOUL loads in a cron turn is unproven, so the job prompt repeats the evidence, runbook and `asg_activity` rules from `SOUL.md` itself, and a test pins that it carries them.
- A suggested fix is a block starting `TASK DRAFT` that the owner may forward to the coder bot by hand. The turn cannot send it anywhere, and no bot commands the coder. Approve and merge stay the owner's.
- Prompt text is added to `chief-setup.sh` next to the explain prompt, and a test pins that it carries `hermes_msg.PROMPT_LAYOUT` word for word.

## 6. Measurement

The bench replays recorded alarms through the same prompt and tools, offline, with no fault injected. The new run mode sends the investigation prompt instead of the word "investigate" and saves the answer, seconds and tools called as before.

What it can say: the time from the tap to the evidence in the chat, tool calls per answer, how often the reply cites a tool line, and whether the answers stay inside the layout.

What it cannot say: **accuracy**. Most replayed alarms had the same cause, and the checks and runbooks were written after reading them. A good score would be the bench's upper bound, not evidence of finding an unseen cause. The feature saves the owner the typing and the wait; it does not by itself find causes the tools cannot show. The live replay needs the server and a model login, so it is a described step in the setup doc, not run here.

## Verify

Offline here: unit tests for both scripts and the gate rule, the toolset pin, and the prompt layout pin. Deliberate failures: the daily cap reached (the sixth card is replaced by the notice and a forged seventh approval is refused) and an alarm name and log line that carry instructions (the request note holds neither, and the facts block holds neither).

On the server, after the owner decides to roll out: `hermes cron list`, `hermes tools list --platform cron` (expect `todo` and the three MCP servers, no others), a dry run of each script, then one real tap on a low-risk alarm. The first real turn can show what this doc marks unproven, except the turn limit, which needs its own test.

## Off by default, and what ships when it is off

`INVESTIGATE_ON_TAP=no` is the default. The setup script then creates neither cron job. The gate rule ships with the gate (`notes-setup.sh` installs the gate on every run), but it matters only when a note matching the template arrives, and with the feature off no script drafts one. A fooled chat turn that drafts one gets a card whose Approve writes a file nothing reads.

## Not done here

The design change made no server access, deploy, AWS call, Terraform, secret or spend. The rollout came later ([28](../setup/28-investigate-on-tap.md#rolled-out)). The live bench run stays the owner's decision.
