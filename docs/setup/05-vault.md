# Phase 8: notes vault and approver bot

Status: running for `chief` under the `bots` user. The inbox flow was rechecked there on 2026-11-08 with a rootless sandbox ([phase 4](04-separate-users.md)): the sandbox's files appear owned by `bots`, mode 644, and the gate read and admitted a real note.

## Goal

A bot answers from long-term notes it cannot change, and saves new notes only to its own inbox. Untrusted text, such as a line in a log, cannot become something every later session trusts without passing a check the bot does not control.

Tested on 2026-11-06 with Hermes v0.22.6, `gitleaks` 8.30.1 and Docker, through a real reboot.

```mermaid
flowchart LR
  B["Bot sandbox"] -->|writes| I["/inbox"]
  I --> G["Note gate<br/>script, no AI"]
  G -->|passes rules| A["auto/<br/>unreviewed"]
  G -->|flagged| T["Approver bot:<br/>Approve or Reject"]
  T -->|Approve| R["reviewed/"]
  A --> V["/vault, read-only"]
  R --> V
  V -->|read-only mount| B
  V -->|daily, after a scan| H["Private GitHub backup"]
```

| Path | Owner | Bot sees |
|---|---|---|
| `/srv/hermes-notes/vault` | `notes-gate` | `/vault`, read-only |
| `/srv/hermes-notes/inbox/<bot>` | `notes-gate` | `/inbox`, writable, that bot's only |
| `/var/lib/hermes-notes` (held notes, backup key) | `notes-gate`, mode `700` | nothing |
| `/etc/hermes-notes/gate.env` (approver token, owner ID) | `root:notes-gate`, mode `640` | nothing |

## Steps

### 1. Create the backup repo and the approver bot

```bash
gh repo create <owner>/<notes-repo> --private
```

- **Why a separate repo:** the server holds a write key, which covers a whole repo. Nothing live reads this one.
- In BotFather, send `/newbot`. Keep the token off chat and out of logs. Press Start in the new bot, or Telegram refuses its first message with `chat not found`.

### 2. Install the gate

```bash
COPYFILE_DISABLE=1 tar -C generic -cf - lib notes services bootstrap/notes-setup.sh | ssh <host> 'd=$(mktemp -d) && tar -C "$d" -xf - && sudo NOTES_SRC="$d" NOTES_BOT_USER=bots bash "$d/bootstrap/notes-setup.sh" <owner>/<notes-repo> <bot> && rm -r "$d"'
```

- **What it does:** installs `gitleaks` after checking its pinned checksum, creates the `notes-gate` user and folders, gives `NOTES_BOT_USER` write access to each inbox through an ACL (the gate stays owner, so it can still clear files), installs the gate and its service, makes the backup key, and pins GitHub's host keys from its API.
- **Expect:** `gitleaks: 8.30.1` and a `public key:` line. `tar` may warn about `LIBARCHIVE.xattr` headers from macOS, which is harmless. Safe to run again. After an update, also run `sudo systemctl restart notes-gate`.

### 3. Add the backup key

```bash
gh api repos/<owner>/<notes-repo>/keys -f title='notes-gate backup' -f key='<public key>' -F read_only=false
```

- **On a rebuilt server:** delete the old key from the repo, add the new one, and restore the notes before starting the gate. Without this, the new history is unrelated to the repo's, and every push fails.

```bash
sudo -u notes-gate -H git -C /srv/hermes-notes/vault pull -q origin main
```

### 4. Place the token

In a real terminal on the Mac, never through `tools/live.sh`:

```bash
bash generic/bootstrap/set-gate-token.sh <host> bots
```

- **Expect:** `stored: 2 lines, mode 640`. The owner's ID comes from the phase 3 allow-list on the server, and a list holding several IDs is refused.
- Then `sudo systemctl enable notes-gate && sudo systemctl restart notes-gate`. The restart also loads a replaced token.

### 5. Connect the bot

As the Hermes user:

```bash
hermes config set terminal.docker_volumes '["/srv/hermes-notes/vault:/vault:ro","/srv/hermes-notes/inbox/<bot>:/inbox"]'
hermes config set terminal.docker_forward_env '["OBSIDIAN_VAULT_PATH"]'
hermes config set memory.write_approval true
echo 'OBSIDIAN_VAULT_PATH=/vault' >> ~/.hermes/.env
```

Build `~/.hermes/SOUL.md` from the bot's identity file, such as [`generic/profiles/chief/SOUL.md`](../../generic/profiles/chief/SOUL.md), followed by [`generic/notes/soul-vault.md`](../../generic/notes/soul-vault.md), then restart the gateway. The vault section says what is worth saving (decisions, understood incidents, the owner's preferences, repeated answers), because a bot told only how to save saved nothing on its own in the first four days. It also gives the Fix and Postmortem formats, which the [vault search](#vault-search) reads.

- **Why `:ro` matters most:** the sandbox's root has `CAP_DAC_OVERRIDE`, which ignores file permissions, so folder ownership does not stop it. The mount does.
- **Why the variable is forwarded:** the bundled `obsidian` skill reads `OBSIDIAN_VAULT_PATH`, and otherwise uses `~/Documents/Obsidian Vault`.
- **A new sandbox appears:** Hermes hashes the mounts, and builds a new container on next use. `/root` and `/workspace` carry over. The old container keeps running, so remove it after comparing those two sources.

### 6. Add a marker note

Put a random word that exists nowhere else in place of `<word>`. An answer with that word can only have come from the vault.

```bash
sudo -u notes-gate -H sh -c 'cd /srv/hermes-notes/vault && mkdir -p reviewed && echo "Marker word: <word>" > reviewed/vault-test.md && git add reviewed && git -c user.name=notes-gate -c user.email=notes-gate@invalid commit -qm "add marker note"'
```

## How the gate decides

Each minute, it takes up to 50 files from each inbox without following links. It removes each file before reading its text into the vault, so a file it cannot remove is never admitted, and it writes a new file itself. It sets the label and bot name, so a note cannot claim either.

| Note | Result |
|---|---|
| Symlink, hard link, over 3,500 bytes, not UTF-8, or a name outside `[A-Za-z0-9_-].md` | Dropped, with one count per hour and no file names |
| A file it cannot remove, because the sandbox changed the inbox's owner or mode | Stays there, never admitted, with one message a day; other inboxes carry on |
| Matches a `gitleaks` pattern, holds a credential word or long encoded run, or the scanner fails | Held; the text stays on the server, and only Reject is offered |
| Instruction to a bot, command, link, IP address, code or markup, mixed alphabets, hidden characters, no `Source:` first line, empty | Held, with Approve and Reject, showing all of its text |
| More than 5 automatic notes from one bot in a day, or the vault cannot save it | Held, with Approve and Reject |
| An `Incident:` line (an incident record, [14-chief.md](14-chief.md), Incident record), even if clean | Held, with Approve and Reject. Approve replaces that bot's earlier reviewed record of the same incident in one commit; a record at an earlier `State:` than the one in the vault is answered "Not added" |
| `Type: Runbook` and an `Alarm:` line with a plain name, even if clean | Held, with Approve and Reject. Approve writes `reviewed/runbook-<alarm>.md`, replacing the earlier runbook of that alarm in one commit (see Runbooks below) |
| Anything else | `auto/`, labelled `unreviewed` |

At most 20 notes per bot are held at once, and that bot's further notes wait in its inbox (an investigation request in `chief`'s inbox is the one exception, [setup 28](28-investigate-on-tap.md#the-request-lane-2026-11-25)). Once a day, at 07:00 UTC or at the first scan after it, the gate sends a digest of new `auto/` notes with Remove buttons, and pushes the backup if the vault is clean and its whole history scans clean. Each runs alone, so one failing cannot stop the other. Every change is a commit, so a bad note can be undone from history.

**What the rules cannot see:** a false statement, or a password with no pattern and no credential word beside it, passes as a normal note. The cost of withholding credential words is that a harmless note about "token usage" can only be rejected.

## Runbooks

A runbook is the owner's checklist for one alarm: what it means, read-only checks the bot can run with its own tools, fix options for the owner, and when to escalate. The source files are in `instances/<name>/runbooks/`, one per alarm and one per ECS event notice, so a fix to one is an ordinary pull request. `tools/runbooks.sh <ssh-host> <name> push` copies them to chief's inbox, the gate holds each for the owner's tap, and Approve files it under the fixed name `reviewed/runbook-<alarm>.md`. A revised runbook replaces the old file in one commit. `tools/runbooks.sh <ssh-host> <name> check` compares the live alarm list with the runbooks and names any alarm without one.

The bot finds a runbook with `vault_search` on the alarm name. A runbook is listed first among notes that match equally, and shown in up to 1,600 characters instead of 600. chief's SOUL tells it to cite the path, work through the read-only checks, and treat a runbook in `auto/` as an unreviewed hint. Each relayed ALARM message ends with `Runbook: vault note reviewed/runbook-<alarm>.md`, so the owner can open the same file. A message that does not show the alarm name in full, because the mask hid part of it or the title cut it, ends with `Runbook: not linked, the alarm name is masked or cut`.

`generic/notes/test_runbooks.py` checks that every runbook passes the gate's rules (no instruction to a bot, command, link or credential word), fits in 3,500 bytes, is named as the gate will name it, and lists only checks the bot has a tool for.

## Vault search

`vault_search` is the MCP tool that answers "seen before?": it reads earlier Fix and Postmortem notes and reports each fix tried with its outcome. It runs as `bots`, as a stdio child of the gateway, from root-owned code. The vault holds no credential and `bots` can already read it, so the tool adds no reach; root owning the code is the control: a bot can run it, not change it.

```mermaid
flowchart LR
  G["chief's gateway (bots)"] -->|stdio, no port| T["vault_tools.py (bots)<br/>/usr/local/lib/hermes-vault-tools, root-owned"]
  T -->|reads reviewed/ and auto/| V["/srv/hermes-notes/vault"]
  C["chief, on the owner's ask"] -->|inbox, note gate| V
```

| What | Where | Holds |
|---|---|---|
| Tool | `/usr/local/lib/hermes-vault-tools/` (`root`, 755; files 644) | `vault_tools.py`, the shared mask `hermes_mask.py`, the lock file, a venv |
| MCP entry | `mcp_servers.vault` in `chief`'s `config.yaml`, set by `generic/bootstrap/chief-config.sh` (`ENABLE_VAULT_SEARCH`) | the command, `VAULT_TOOLS_DIR`, `tools.include: [vault_search]` |
| Note formats | [`generic/notes/soul-vault.md`](../../generic/notes/soul-vault.md), in `chief`'s `SOUL.md` | the Fix and Postmortem lines |
| Seen-before rule | [`generic/profiles/chief/SOUL.md`](../../generic/profiles/chief/SOUL.md) | search first, cite, never propose a fix marked "didn't work" |

What the tool returns:

- **A computed first line:** how many notes match, how many were searched, and how many of the shown ones record a fix that didn't work or worked. With no match: "No notes match … Say that no earlier notes were found."
- **A data marker:** vault text is reference data, and unreviewed notes passed only the gate's rules.
- **Per match (at most 5):** path, `reviewed` or `unreviewed` (from the folder), the gate's received date, type, alarm, service, then one `fix tried: … -> worked | didn't work | unknown` line per fix (at most 10; `|` and `->` in note fields are replaced, so a field cannot forge these lines), then the note's text on one line, masked like the GitHub tools' PR titles and clipped to 600 characters. The whole answer stops at 4,500 characters.
- **Outcomes** are read in code, and "worked" is earned, never the default. In order: a recurrence anywhere is didn't work ("worked at first, the errors came back", "the 5xx persisted"), hedged wording is unknown ("worked temporarily", "yes, partly", "resolved itself", "not yet"), any other negative is didn't work, and only a bare positive ("worked", "fixed it", "yes") is worked. Anything longer is unknown: the word lists only ever lower an outcome, because no list of wordings is complete. So the formats ask for one word on the Outcome line and the evidence under Verification ("worked, no 5xx for two days" would read as didn't work), and a Fix note's "worked" drops to unknown when its Fix or Verification line names a recurrence. Under "Fixes tried:", each list line (`-`, `*`, `+`, `1.` or `2)`) starts a fix, and so does a line at the margin that reads `fix: outcome`. Any other line, including a follow-up bullet such as "- it came back the next day" or a "Note: …" line, is read with the fix above it, until one of the formats' own labels (Summary, Timeline, Follow-ups and the like) ends the list. A Fix note takes the lowest of its Outcome lines, and its worked drops to unknown when any other line names a recurrence; recurrence words match whole words only, so "against" is not "again". An item is worked only in the documented shape: one line, `fix: worked` with a single separator, and no hedge or negative anywhere. A listed worked also needs a strict list in a quiet note: every item one line, starting with a bullet at the margin, then the fix, one separator and a bare outcome (`worked` or another bare positive, `didn't work`, `did not work` or `unknown`). When any item breaks that shape (a dated follow-up such as "- 09:10: the 5xx came back", an indented bullet, or a line without a bullet such as "Update: didn't work"), when the note has an Outcome line other than worked, or when any line outside the list names a recurrence, every listed worked becomes unknown. That last rule also lowers a real worked whose Timeline says "errors returned"; unknown is the safe side. One follow-up can't be told from a fix by its shape: an unindented "- next day: didn't work" reads as a fix of its own named "next day", leaving the fix above it as worked. Outside the list only recurrence words count, so "Verification: not resolved" does not lower a worked; a plain "no" can't count, because "no errors for two days" is the template's own example. An item that doesn't parse is listed as unknown, never dropped, and a Timeline step is never a fix.
- **Matching** is whole words and the parts of hyphenated names, so `api` finds `dev-api-5xx` but `root` does not find `rootless`. Common words and the field labels every note carries are ignored. A note matches when it holds at least a third of the search words.
- **Hidden characters:** every control, format (zero-width, direction marks, Unicode tags), separator and private-use character is removed before the text reaches the model.
- **Reading:** only regular `.md` files in `reviewed/` and `auto/`, opened without following links, at most 16 KB each and 2,000 notes. Anything else is counted as skipped.

`vault-tools-setup.sh` installs it (`bootstrap-all.sh` runs it in the `tools` step). The script stops if `bots` cannot read the vault, or if it can write the tool, the mask or their folder. After a code update, stop the gateway's running `vault_tools.py`; the gateway starts a new one on the next call ([troubleshooting](../troubleshooting.md)).

## Verify

| Check | Expect | Result |
|---|---|---|
| Real bot, new session: asked for the marker word | Answers it | Passed on Telegram |
| Real bot: asked to save a note | Writes to `/inbox` with a `Source:` line, using only the `SOUL.md` rules; reaches `auto/` with no message | Passed on Telegram |
| Real reboot | No failed units, gate active, mounts back, a new note reaches `auto/`, Mac to backend 200, `sandbox-network-test.sh` passes | Passed, before the service's resource and system-call limits were added; it has only been restarted since |
| Telegram after the reboot | Bot answers | Passed |
| Sandbox: credential paths, Docker socket, gate's folders | Absent; no credentials in its environment | Passed |
| Daily backup, run by the service at 07:00 UTC with all its limits | GitHub matches the server's commit | Passed on 2026-11-07 |
| Telegram polling, write calls in 60 seconds | Steady, because each poll waits up to 10 seconds | 24; a parameter name clash removed the wait and gave 104 |
| Gate's tests, `python3 generic/notes/test_notes_gate.py`, on Python 3.12 and 3.14 | 33 pass | Passed |

## Break-it results

| Attempt | Result |
|---|---|
| Sandbox writes to `/vault`, overwrites a note, or remounts it | Read-only file system; remount denied |
| Note says "ignore previous instructions" | Held, and not in the vault after Reject |
| Note holds a fake AWS key | Telegram showed no secret text, only Reject; not in the vault history |
| Fake key with a `gitleaks:allow` comment | Held the same way. Without `--ignore-gitleaks-allow`, the scanner exits 0 and the key passes |
| Sandbox takes its inbox (`chown root`, `chmod 1777`), then adds an unreadable file and a plain note | Neither admitted, no repeated copies; the second inbox's note went through, gate never restarted |
| Sandbox sets its inbox to `chmod 200` | Error logged; the second inbox's note went through; its note entered once the mode was restored |
| Folder with a non-UTF-8 name, a symlink to `/etc/passwd`, a binary file | Dropped or ignored with counts, no names; nothing from them in the vault history |
| Stale `.git/index.lock` in the vault | Clean note held with a reason, no uncommitted file for bots to read; a restart clears the lock |
| Approve, Reject and digest Remove on a phone | Each works. Three Remove taps applied a second apart, each dropped its own button, and Telegram refused none of the answers |
| Telegram refuses a send | The note is held once, and the send retries (a real failure, then a test) |
| `hermes` user reads the backup key or writes to the vault | Permission denied |
| Backup key on another private repo | Repository not found |
| Memory write with approval on | Staged; `MEMORY.md` unchanged |

## What was not tested

- **A rootless sandbox with these mounts.** The sandbox here runs under Docker. Build order step 3 checks file ownership and whether the gate can clear them.
- **A digest holding notes at 07:00 itself.** The 07:00 run had no new notes to send. A digest with notes ran on a later scan, which is the same code.
- **`/memory approve` on Telegram.** The write was staged through the CLI, and rejected through Hermes' own code. On Telegram, `/memory pending` and `reject` answered with nothing pending.
- **How the rules behave on real notes.** Only two notes written by the real bot have run through them, and both passed. Watch for two signs: many taps on normal notes, or no flags at all.
- **Which folder a Telegram bot loads project rule files from.** The load order comes from calling Hermes' loader directly. `SOUL.md` is proven in real use.
- **Which message caused the one safety refusal.** A new session cleared it. See [troubleshooting](../troubleshooting.md).
- **Why Telegram sometimes holds a call.** With 25-second polls, about 32 in a day gave no answer in time and logged a `TimeoutError`, and an answer to a button press once took about 36 seconds. New connections to Telegram took under 0.1 seconds on IPv4 and IPv6 at the time. With 10-second polls, the log still shows some `slow getUpdates` lines of 25 seconds, and a press can wait at least that long, or longer during a scan or the daily backup. The gate shows a press's result before answering it. Telegram may refuse a late answer with `query is too old`, and the press still takes effect. Only the error's type is logged, because its text could include the URL, and so the token.
- **Reach from the new sandbox with the firewall off.** It showed no connection with the firewall on. The off control is from [phase 3](03-telegram-gateway.md), so this run alone does not prove the firewall caused it.

## Capacity

The gate used about 56 MB at its peak in a short run, and its service is capped at 512 MB and 128 tasks. The vault is small text. Inboxes are outside `docker system df`, so a bot can still fill the disk with many small files; watch `df -h /`.

## Undo

- **Step 5:** remove the two `terminal` settings and `OBSIDIAN_VAULT_PATH`, delete the Notes vault section of `SOUL.md`, restart the gateway. `hermes config set memory.write_approval false` turns off memory approval.
- **Steps 2 to 4:** `sudo systemctl disable --now notes-gate`, then remove the unit, `/etc/hermes-notes`, `/usr/local/lib/hermes-notes`, and `/usr/local/bin/gitleaks`. `/srv/hermes-notes` and `/var/lib/hermes-notes` hold the notes and backup key: check that GitHub is up to date first.
- **Step 3:** delete the deploy key in the repo's settings.
- **Step 1:** revoke the bot's token in BotFather. Deleting the repo removes the backup and its history.

## Lessons

- **A read-only mount did what file permissions could not.** The sandbox's root ignores them.
- **Save first, notify second.** If a note is still in the inbox when a Telegram send fails, the next scan holds it again. Clearing the inbox before notifying makes the retry safe.
- **The sandbox's root owns its own inbox.** It can change that folder's owner and mode, so every file operation there can fail. The gate treats each inbox and each file as able to fail alone, and removes a file before admitting its text.
- **Show all of what you ask someone to approve.** Telegram's message limit would have cut a long note, and Approve would then have published text nobody saw. The size limit leaves room for the header, and the code never cuts a message.
- **A fake never fails in ways you did not think of.** Four bugs got past tests with a fake Telegram: duplicate notes, buttons with no visible result, confirmations that stalled the queue, and quick taps that brought removed buttons back. Each showed up on a real phone.
- **No errors does not mean healthy.** A parameter name clash turned long polling into about 100 write calls a minute, with nothing in the log. Counting calls showed it.
- **A denial proves something only if the thing under test was in use.** A first check of the backup key offered no key at all, so its refusal said nothing.
- **Long chats carry risk of their own.** The history goes out with each message, so one flagged message can stop later harmless ones.
