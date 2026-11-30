# The security scanner (stage 4b)

## Goal

Once a week, find known problems in the repos the coder works on: vulnerable dependencies, exposed secrets, risky Dockerfile and Terraform settings, and unsafe code patterns. Post one ranked list to the chief's chat, offer the dependency upgrades as coding-task cards, and keep the findings as vault notes. **No model is in the scan**, and the scanner is not a new write-capable agent: it reads mirrors and writes files. A fix still goes through the coder gate: the owner taps Approve on a card, a PR opens, the owner merges.

Off by default: `ENABLE_SCANNER=no`. It needs the coder ([15](15-coder.md)), because it reads the coder's mirrors.

With `ENABLE_SECURITY=yes` ([25](25-security-bot.md)) the scan runs every day instead of on Mondays, the refresh also downloads CISA's known-exploited list and the EPSS scores (three more hosts, for the scanner user, while the refresh runs), and the scan writes one more result file for the `security` bot. The chief's Monday post and the vault note stay weekly (the summary file is rewritten daily).

## How it works

| Part | What it does | What it cannot do |
|---|---|---|
| The `scanner` user | Runs every scan tool. No login shell, no groups, no GitHub token, no Claude login, no Telegram token. | Reach the internet, except for the refresh below. Write anywhere but `/var/lib/hermes-scanner` and its notes inbox. |
| `hermes-scanner-refresh` | Downloads the vulnerability databases (OSV, for each ecosystem a repo uses). The only moment the user has a network. | Reach any host but the database's: `hermes-scanner-egress` allows port 443 to that host's current addresses and rejects the rest, for the scanner's user ID only. It closes again when the unit ends, however it ends. |
| `hermes-scanner-scan` (weekly, Monday 05:00 UTC) | Reads each repo's mirror, runs the four tools **offline** (no network in the unit at all), merges and ranks the findings, ignores the accepted ones, writes the results. | Start a job. It has no way to talk to the coder gate. |
| The coder gate's hourly fetch | The scanner has no network, so the coder gate keeps the mirrors current: every hour (and at once when it starts) it fetches `main` of every `CODER_REPOS` entry with a read-only App token, and writes the time into the mirror (`hermes-main.json`). It needs the App key, and it waits while a coding job runs. The scan reports a repo as a `PROBLEM` when that record is missing or unreadable, when the last fetch failed, or when the last good fetch is over three hours old. The text names the date of the copy it read. | Give the scanner a token or a network: the gate fetches, the scanner only reads the record. |
| The four tools | OSV-Scanner (dependencies), Trivy (Dockerfile and Terraform settings, built-in checks only), gitleaks (secrets, in the git history, run with `--redact` so a secret's value never leaves the tool), Semgrep (a few rules of our own in `generic/scanner/rules.yml`, no registry). All pinned with checksums; Semgrep and its 67 dependencies are hash-locked. | Phone home: telemetry and version checks are off, and the network is closed anyway. |
| `scan-report` (Monday 09:30) | A Hermes `--no-agent` cron job of the chief: it prints `summary.txt` and the gateway sends it to Telegram. | Add words: no model reads or rewrites it. A summary older than nine days is reported as "the scan did not run". |
| `/scan <repo>` in the coder bot | The coder gate reads the repo's results file and sends up to three Approve/Reject cards, one per vulnerable package, most severe first. Each task says "upgrade X from A to B in FILE; tests must pass", built from fields the gate checks again (plain names and plain dotted versions only). | Run on its own: it answers the owner's message, and Approve is the only way a job starts. |
| The notes inbox `scanner` | A short note per scan reaches the vault through the notes gate like any bot's note, so the chief can search it. The note uses a small fixed vocabulary, so the gate's rules (links, commands, credential words) let it in without a tap. | Put a finding's text in the vault: the note names counts, kinds, packages and advisory ids. |
| The ignore list | `/etc/hermes-scanner/ignore.txt`: `<repo> <id> <reason>`. A finding on it is not shown, not carded and not noted again. A line without a reason is rejected, and a line that matches nothing is reported, so the list does not collect old lines. | Be edited by the scanner (root-owned). |

What each reader can see: the chief's user reads `results/chief/summary.txt` only; the coder gate reads `results/gate/<repo>.json` only; the scanner's full list (`last.json`) is private to it. These are file ACLs, and the drill checks them.

A repo cannot switch its own scan off: OSV-Scanner runs with an empty config (so an `osv-scanner.toml` is not read), gitleaks ignores `gitleaks:allow` comments and Semgrep ignores `nosemgrep`. One gap remains: Trivy honours an inline ignore comment inside a Terraform file. A finding that cannot be read (an odd package name) is reported as a problem, never dropped quietly, and the oldest database decides whether the databases are stale. The same holds for the code: a scan of an old copy of `main` is said as a problem, never shown as a clean scan of current code.

Two limits to know. The network rule is by address, and Google's storage servers share addresses with other buckets, so "only the database" means "only Google's storage front door while the refresh runs". And the offline scan sees only the packages the repo's files name (a pinned `requirements.txt` line, a lock file), not the packages an unpinned line pulls in, because working those out needs deps.dev, a network service. A lock file in the repo covers them.

## Steps

1. Set up the coder first ([15](15-coder.md)), with its repos in `CODER_REPOS`.
2. In the instance file set `ENABLE_SCANNER=yes`, then run `bootstrap-all.sh` ([ORDER.md](ORDER.md)). Its `scanner` step installs the tools, the user, the units and the cron job for every repo in `CODER_REPOS`, and `install-check.sh` checks the result. Without `bootstrap-all.sh`: copy `generic/` to the server and run `sudo SCANNER_SRC=<dir> NOTES_BOT_USER=<bots user> bash <dir>/bootstrap/scanner-setup.sh <chat-id> <timezone> <repo-name>...`.
3. Run the first scan now instead of waiting for Monday: `sudo systemctl start hermes-scanner-scan` (the refresh runs first), then `cat /var/lib/hermes-scanner/results/chief/summary.txt`. Add `-n 50 -u hermes-scanner-scan` to `journalctl` if it fails.
4. In the coder bot, send `/scan <repo>`. Approve a card only after reading its task.

To accept a finding: `sudo hermes-scanner-ignore <repo> <id> <reason>`, where `<id>` is the `[…]` at the end of its line in the summary. For a dependency the id covers the advisories it has today; a new advisory is raised again.

## Verify

The rebuild drill ([19](19-rebuild-drill.md)) has a scanner stage that plants a vulnerable pin and a fake secret in a test repo (the secret is put together at run time, so the repo's own secret scan stays clean):

```bash
tools/live.sh 'DRILL_SCANNER=yes HCLOUD_TOKEN="$(security find-generic-password -s hermes-ops-hcloud-ci -w)" tools/ci-drill.sh'
```

It checks: the scanner's network is closed (it cannot reach `example.com`; root can), opens for the database host and nothing else, the refresh downloads the databases and closes behind itself, the scan finds the secret, the pin, a Dockerfile problem and an unsafe call, ranked with the critical one first, the secret's value is nowhere (results, inbox, journal), the chief's user cannot read the gate's file, the note passes the notes gate's own rules, the coder gate's own reader builds an upgrade task from the real results, an accepted finding does not come back, and the weekly timer is on.

Drill 13, 2026-11-23, passed in 1,150 s on a fresh x86 server (the scanner stage, then an uninstall that left nothing). It planted `requests==2.19.0`, a Dockerfile with `ADD` and no `USER`, an `eval` call and a fake secret, and found all four: one critical (the secret), two high (the pin with 5 advisories, upgrade to 2.33.0, and the Dockerfile), one medium and two low. The secret's value appeared nowhere in the results, the inbox or the journal. The coder gate's own reader turned the real results into the card task "Upgrade the PyPI package requests from 2.19.0 to 2.33.0 in requirements.txt". An accepted finding did not come back on the next scan. `uninstall.sh` then removed the scanner user, its state, its tools and its firewall rules.

Drills 11 and 12 failed first, and each failure was a real bug: an Ubuntu image unit (`cloud-init-hotplugd`) failing on first boot stopped `install-check`, and inside the scan unit's sandbox the note hand-over (`link` of an unnamed file) failed with "Invalid cross-device link" because the inbox is a mount of its own there. The hand-over now falls back to a staged write and a rename inside the inbox.

## Limits

- Without the App key the coder gate fetches nothing, so every scan reports every repo as possibly old. After an update that changes `gate.py`, restart the gate (`sudo systemctl restart hermes-coder-gate`, when no job runs): `coder-setup.sh` replaces the file and leaves the running gate alone.
- On a live server (2026-11-30), the fetch at the gate's start wrote a record for each of three mirrors, the `scanner` user could read each one through the mirrors' default ACL from `scanner-setup.sh`, and the installed scanner called each copy fresh. The hourly repeat, a failed fetch and a full scan with this check are not shown there. The drill plants its mirror and the record by hand, so it does not exercise the gate's fetch.
- `uninstall.sh` removes `/usr/local/bin/osv-scanner`, `trivy` and `gitleaks` wherever the scanner was installed, including a copy you put there yourself (the setup script overwrites such a copy on a version mismatch anyway).
- When the scanner's firewall chain is rebuilt (`open` or `close`), it is empty for a few milliseconds before its closing REJECT is added. Nothing in the units can use that window (the scan unit has no network, and the refresh process is not running while the chain is rebuilt), and the scanner user has no login. A process started by hand as that user could.

## Lessons

- **Close the network, then open one door for one job.** A scanner needs a database, and a database download is a network. Opening it only inside the refresh unit, by user ID, and closing it in `ExecStopPost`, keeps "no network" true for everything else, including the part that reads hostile repos.
- **Offline scans need fresh data, so say when it is old.** A scan against a three-week-old database looks clean. The scan reports databases older than three days as a problem, and the chief's job reports a summary older than nine days.
- **A tool that fails must not look like a clean repo.** Each tool's failure is a line in the summary, and the exit code says so.
- **A card is built from checked fields, never from text.** The scanner's file is written by another user and quotes advisories and repos. The gate checks every field against a plain pattern and writes the task itself.
- **Hand over a file in one step.** The notes gate reads its inbox every minute and removes what it cannot read, so the scanner writes the note to an unnamed file and gives it its name last (`O_TMPFILE`, then a link).
