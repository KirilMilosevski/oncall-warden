# Phase 11, second part: the coder gate and the `app` bot (slim v1)

Frozen since 2026-11-20 (stage 3.3): fixes only, no new features ([decisions](../decisions.md#coder-frozen-stage-33-2026-11-20)).

Status: done. This page is how the coder works and how to rebuild, check and remove it.

## Goal

The owner asks for a code change in Telegram. `app`, the gate's own Telegram bot (`<coder-bot>`) with no model, shows a card. On the owner's tap, `claude-runner` runs `claude -p` in a one-shot job, and `coder-gate` checks the returned git bundle against fixed rules before it pushes `hermes/<job id>` and opens a PR as `<app-slug>[bot]`.

Design and reasons: [decisions.md](../decisions.md).

```mermaid
flowchart LR
  O[Owner in Telegram] -->|task| G[coder-gate<br/>no model]
  G -->|card| O
  O -->|Approve| G
  G -->|systemctl start, polkit| J[hermes-coder-job@id<br/>claude-runner]
  M[(mirror)] -->|clone| J
  J -->|bundle + result.json| G
  G -->|checks pass| P[push hermes/id, open PR<br/>or dry run without key]
```

## Trust boundaries

These are the controls that keep a job, a repo's text or a bot from acting without the owner. The steps below build them.

- **The owner's tap.** Nothing runs before the owner taps Approve on a card, and a card expires after 24 hours. The gate takes tasks only from the owner's private chat, and with Group Privacy on, Telegram does not deliver group messages to the bot. `app` is not a Hermes profile, so `message_agent` cannot reach it (steps 4, 7 and 8).
- **Two Linux users, each holding one secret.** `coder-gate` holds the `app` token, the repo mirrors and the App key. `claude-runner` holds only its own Claude login. Neither can read the other's files, and no bot can read either (step 1).
- **The gate is the only pusher, and trusts nothing the job returns.** Only `coder-gate` reads the App key. The gate pushes a `hermes/` branch only, and only after its bundle checks pass: one branch, a 64 MB unpack limit, `git index-pack --strict`, no change under `.github/` or to the repo's listed CI files, and this run's nonce. It reads a result only after the job unit has stopped, and it runs one job at a time (steps 6 to 8 and 12).
- **The job's sandbox.** The job is a one-shot unit, `hermes-coder-job@<id>`, that reaches only Anthropic's API and sees no other home. The job runs root's copy of Claude Code with a narrow tool list and deny rules. [`reset_home.sh`](../../generic/coder/reset_home.sh) cuts the home back to the login before and after each job, and [`job_guard.sh`](../../generic/coder/job_guard.sh) ends any `claude-runner` process and clears ACLs. `claude-runner` cannot log in over SSH or start a job unit (steps 1 to 3).
- **The test sandbox.** `run-tests` runs the owner's pinned test command under bubblewrap: no network, no token and a throwaway copy of the clone (step 11).
- **Protected paths.** The gate's push starts the repo's CI with the repo's secrets, so a job may not touch `.github/` or the files CI runs (step 12).
- **CI feedback and reviews.** The gate reads failed CI with a read-only token and, on the owner's tap, starts a job that fixes the PR. `/review` starts a read-only job whose findings go to Telegram only. CI and PR text reaches a job between per-run markers as untrusted data, and the gate masks it before Telegram (steps 9 and 10).
- **Scan cards.** `/scan <repo>` turns the weekly security scan's results into at most three upgrade cards (one vulnerable package each), built from re-checked fields; Approve is the only start ([23](23-scanner.md)).

## Steps

### Before step 1: the GitHub App and the AWS trust

Both are done by the owner, by hand.

1. **Create a GitHub App** in the account or organization that owns the repos (Settings, Developer settings, GitHub Apps). Webhook off. Repository permissions: Contents read and write, Pull requests read and write, Actions read-only (for CI feedback), Metadata read. Nothing else: no Workflows permission and no Actions write, so the App cannot change or start a workflow.
2. **Install it on the coder's repos only,** not on all repositories.
3. **Note three public values** for the instance file: the App's ID, its slug and its bot user's numeric ID (the `CODER_*` values in `instances/example.env`):

    ```bash
    gh api '/users/<app-slug>%5Bbot%5D' -q .id
    ```

4. **Generate a private key** on the App's page and keep it for step 6, which places it on the server.
5. **Make every AWS role that trusts GitHub OIDC refuse the App.** Keep `sub` pinned to `main` and the environment you deploy from, and add these blocks to the trust statement's `Condition`. The second one matters: a negated condition passes when the key is missing.

    ```json
    "StringNotEquals": {"token.actions.githubusercontent.com:actor_id": "<bot-user-id>"},
    "Null": {"token.actions.githubusercontent.com:actor_id": "false"}
    ```

    Read each live policy first, change only these blocks, read it back, and check that a normal deploy still assumes the role. Changing a trust policy is an AWS write: show the change and get an OK before it.

### 1. Install the users, folders, units and polkit rule

The instance's `CODER_*` values (owner ID, repos, App ID and slug, bot user ID, Claude Code's allowed tools, model and effort) are in `instances/<name>/<name>.env`, and its coding rules in `instances/<name>/coder-rules/CLAUDE.md`. Plugins come from the Mac's own copy: for pstack, `~/.claude/plugins/marketplaces/pstack-claude/plugins/pstack`, pinned to the reviewed commit `2f789d9`. A plugin's hooks run as shell outside the allowed tools and see the job's token, so the command below stops unless the Mac's copy is exactly that commit with no local changes. A newer pstack is installed only after its `hooks/` and any `.mcp.json` or `bin/` are reviewed and the pin here and in `docs/decisions.md` is updated. From the repo folder on the Mac:

```bash
p=~/.claude/plugins/marketplaces/pstack-claude; [ "$(git -C $p rev-parse --short=7 HEAD)" = 2f789d9 ] && git -C $p diff --quiet HEAD -- plugins/pstack && [ -z "$(git -C $p status --porcelain -- plugins/pstack)" ] || { echo 'pstack is not the pinned commit'; false; } && \
COPYFILE_DISABLE=1 tar --no-xattrs -cf - --exclude __pycache__ generic/coder generic/lib generic/services generic/bootstrap/coder-setup.sh instances/<name>/<name>.env instances/<name>/coder-rules \
    -C ~/.claude/plugins/marketplaces/pstack-claude/plugins pstack \
  | ssh <host> 'd=$(mktemp -d) && tar -C "$d" -xf - && sudo CODER_SRC="$d/generic" CODER_INSTANCE_ENV="$d/instances/<name>/<name>.env" CODER_RULES_SRC="$d/instances/<name>/coder-rules" CODER_PLUGIN_SRCS="$d/pstack" bash "$d/generic/bootstrap/coder-setup.sh"; rc=$?; rm -r "$d"; exit $rc'
```

Leave out `CODER_RULES_SRC` or `CODER_PLUGIN_SRCS` (and the matching tar parts) to keep what is installed; set them to replace it whole.

- **Why:** [`coder-setup.sh`](../../generic/bootstrap/coder-setup.sh) is safe to run again and never touches a secret. It creates both users with no shared group, the folders with their modes, `/etc/hermes-coder/instance.env` from the `CODER_*` lines, the scripts in `/usr/local/lib/hermes-coder` (the gate is `gate.py` with its modules `bundle.py` for the bundle checks, `ci_text.py` for the CI text, `github.py` for the GitHub calls and `common.py` for the helpers they share, and the shared `hermes_mask.py` and `hermes_gate.py` from `generic/lib/` sit beside them), the two units and the polkit rule [`50-hermes-coder.rules`](../../generic/services/50-hermes-coder.rules).
- **Expect:** `bots cannot read any coder folder`, then a status for the Claude login, the rules, the plugins (`plugins: pstack`), the App key (`absent, so jobs end in a dry run` before step 6) and the token.
- `--no-xattrs` keeps macOS from adding `LIBARCHIVE.xattr` headers, which GNU tar warns about.

| Path | Owner, mode | Holds |
|---|---|---|
| `/etc/hermes-coder` | `root:coder-gate` 750 | `gate.env` (the token, 640), `instance.env`, the App key (`app-key.pem`, `root:coder-gate` 640, step 6) |
| `/var/lib/hermes-coder` | `coder-gate` 700 | `state.json` (jobs) |
| `/srv/hermes-coder/mirrors`, `jobs` | `coder-gate:claude-runner` 2750 | bare mirrors (`core.sharedRepository 0640`, so the group only reads); each job's `job.json` |
| `/srv/hermes-coder/outbox` | `claude-runner:coder-gate` 2750 | each job's `branch.bundle` and `result.json` |
| `/usr/local/lib/hermes-coder/bin` | `root` 755 | Claude Code (step 2) and `run-tests`, the test sandbox (step 11): first on the job's `PATH`, which a job cannot change |
| `/usr/local/lib/hermes-coder/rules`, `plugins` | `root` 755, files 644 (755 where executable) | the coding rules (`CLAUDE.md`) and plugins (pstack), passed to each job; a job reads them and cannot change them |
| `/home/claude-runner` | `claude-runner` 700 | its Claude login, the job's work folder |
| `/etc/credstore` | `root` 700 | `claude-token`, the job's login once the owner creates it (step 3) |

The daily `systemd-tmpfiles-clean` run clears `jobs/` and `outbox/` folders untouched for 14 days (`/etc/tmpfiles.d/hermes-coder.conf`).

### 2. Install Claude Code where `claude-runner` cannot change it

```bash
ssh <host> 'sudo bash -s -- <version>' < generic/bootstrap/coder-claude.sh
```

- [`coder-claude.sh`](../../generic/bootstrap/coder-claude.sh) downloads the binary from `downloads.claude.ai`, checks it against the SHA-256 in that version's `manifest.json` (as the official `install.sh` does) and installs it root-owned at `/usr/local/lib/hermes-coder/bin/claude`. Leave out the version for the latest.
- **Why not the usual per-user install:** it lives in `~/.local/bin`, which a job can write. The job unit's `PATH` holds only root-owned folders, and `DISABLE_AUTOUPDATER=1` stops self-updates. To update, run the script again.
- **Expect:** `claude <version> installed at /usr/local/lib/hermes-coder/bin/claude (linux-x64, sha256 …)`.

### 3. The coder's Claude login (the owner, in a real terminal)

```bash
ssh -t <host> 'sudo -u claude-runner -H sh -c "cd && exec /usr/local/lib/hermes-coder/bin/claude auth login"'
```

- Sign in with your Claude account. This login is separate from the bots' login. The Mac's credentials are never copied.
- `claude-runner`'s shell is `nologin`, so `sudo -i` does not work for it; `-H` with an explicit command does. Run the login when no job is running, since each job's reset keeps the login file and nothing else.
- **Check:** `sudo -u claude-runner -H sh -c 'cd && /usr/local/lib/hermes-coder/bin/claude auth status'` shows `"loggedIn": true` and the subscription type.

**Optional, recommended: a root-held token instead.** With it, the home keeps no login, so a job cannot swap the login file for another account's (`docs/decisions.md`). The owner creates the token in a real terminal and places it without it reaching chat or a log:

```bash
ssh -t <host> 'sudo -u claude-runner -H sh -c "cd && exec /usr/local/lib/hermes-coder/bin/claude setup-token"'
ssh -t <host> 'echo "paste the token, then Enter and Ctrl-D:"; stty -echo; t=$(cat | tr -d " \r\n"); stty echo; case "$t" in sk-ant-oat01-*) printf %s "$t" | sudo install -m 600 -o root -g root /dev/stdin /etc/credstore/claude-token && echo "stored, ${#t} characters";; *) echo "not a setup-token (it starts sk-ant-oat01-), nothing stored";; esac; unset t'
```

- The job unit imports it (`ImportCredential=claude-token`), `run_job.sh` passes it to Claude as `CLAUDE_CODE_OAUTH_TOKEN`, and `reset_home.sh` then deletes `~/.claude/.credentials.json` before and after each job. Without the file, jobs use the home's login, as above.
- Paste the token the command prints last, not the code from the browser page. The terminal may show it over two lines, so the store command reads everything up to Ctrl-D and drops spaces and line breaks. The store command refuses anything without the `sk-ant-oat01-` prefix, because a wrong file makes the reset delete the home's working login. For the same reason, test the token before any job (Verify).
- **Check:** `coder-setup.sh` prints `job login: root-held token`. Never print the file to check it. Run one dry-run job; afterwards `sudo ls -A /home/claude-runner/.claude` is empty.

### 4. The `app` bot token (the owner, in a real terminal)

Create a bot with BotFather and leave Group Privacy on. Then, from the repo folder:

```bash
bash generic/bootstrap/set-coder-token.sh <host>
```

- [`set-coder-token.sh`](../../generic/bootstrap/set-coder-token.sh) reads the token at a hidden prompt and sends it over stdin, so it stays out of shell history, process lists and logs.
- **Expect:** `stored: 1 line, mode 640, group coder-gate`.

### 5. A test mirror, for dry runs before the key

```bash
ssh <host> 'sudo bash -s -- --test-mirror coder-test' < generic/bootstrap/coder-setup.sh
ssh <host> 'sudo sed -i "s|^CODER_REPOS=.*|&,<owner>/coder-test|" /etc/hermes-coder/instance.env'
```

The mirror is seeded with a README, a small script, its test and `.github/workflows/ci.yml`. Without the App key the gate does not fetch from GitHub, so a job on a real repo needs the key. With the key, the gate replaces each mirror's `main` with GitHub's before every job, and every hour once the scanner is installed ([23](23-scanner.md)), so a `coder-test` entry then needs a real GitHub repo that the App is installed on; otherwise remove it from `CODER_REPOS`. To retire a test repo: delete it from the App's repository access and from `CODER_REPOS` in `/etc/hermes-coder/instance.env`, `sudo rm -r /srv/hermes-coder/mirrors/<name>.git`, restart the gate, then delete the GitHub repo. Running `coder-setup.sh` again rebuilds `instance.env` from the instance file, which drops the test entry, so add it again after a rerun.

### 6. The App key (the owner)

Before the key: check each repo's workflows for secrets that a `hermes/<job id>` push or PR would hand to the branch's code (see [decisions](../decisions.md), Coder PRs on the free plan).

In the App's settings (org Settings, Developer settings, GitHub Apps, **Edit** next to the App), open **Credentials** in the left sidebar, then **Key pairs**, then **New key**. The `.pem` file downloads at once, and GitHub keeps only the public half. Then, in the owner's own terminal:

```bash
f=~/Downloads/<app-slug>.<date>.private-key.pem && ssh -o ConnectTimeout=20 <host> 'sudo install -m 640 -o root -g coder-gate /dev/stdin /etc/hermes-coder/app-key.pem && sudo head -1 /etc/hermes-coder/app-key.pem' < "$f" && rm "$f" && echo "local copy deleted"
```

- **Why this way:** the key goes over stdin, so it never reaches chat, a command line or a log, and the Mac's copy is deleted only after the server has stored it. The server copy is then the only one. The key never expires: to replace it, add a new key in GitHub and delete the old one there.
- **Expect:** `-----BEGIN RSA PRIVATE KEY-----`, then `local copy deleted`.
- **Check** that GitHub accepts it: as `coder-gate`, sign a JWT with the installed `make_jwt`, ask for an installation token and print only its permissions and repo list, never the token. Expect `actions: read, contents: write, metadata: read, pull_requests: write` (`actions: read` since step 9, 2026-11-12) and the repos the App is installed on.

### 7. Start the gate

```bash
ssh <host> 'sudo systemctl enable --now hermes-coder-gate && sudo journalctl -u hermes-coder-gate -n 1 -o cat'
```

- **Expect:** `coder-gate: started, 2 repos, App key present` (one more while a test repo is listed), or `App key absent: dry run` before step 6. The gate checks for the key on every job, so a restart after step 6 only brings this line up to date. It checks only that the file exists: a cut-off file would still say `present`, and jobs would then fail when signing.

### 8. Use it

Message the bot in a private chat: the repo's short name, a space, then the task, at most 3000 characters. `/status` lists the last jobs.

```text
coder-test Add a line saying hello from the coder to README.md and commit it.
```

The card shows the full task, the repo and the branch the gate picked, with Approve and Reject. A card expires after 24 hours, and one job runs at a time: the gate reads a job's result only after its unit has stopped, and starts nothing while any job unit is active. The job has 60 minutes (`TimeoutStartSec=3600`); the gate gives up at 70.

### 9. CI feedback on pull requests

When CI fails on a PR, the gate offers a follow-up job that fixes it. Nothing runs before the owner's tap, and the owner merges every PR.

- **The App needs Actions: read (the owner).** In the App's settings, Permissions, Repository permissions, set **Actions** to **Read-only**, then accept the change on the org installation (org Settings, GitHub Apps, `<app-slug>`). Actions: read only lets the App list runs and download their logs: it cannot start, re-run or cancel a run, change a workflow, or read secrets. The gate asks for a read-only token (`actions`, `contents` and `pull_requests` read) to read CI, and the write token only to push.
- **The watcher:** about every 5 minutes, inside the gate's own loop (no other process holds the key), the gate lists the open PRs the App opened from a `hermes/` branch. For each new head commit whose `pull_request` runs have all finished and one failed, it sends a card. Each commit is reported once.
- **`/ci <repo> <PR number>`:** the same check for any open PR in a configured repo, on request. Fork PRs are refused, since their branch is not in the repo.
- **What is read:** only `pull_request` runs on the PR's head commit: per failed job (at most 3), GitHub's `##[error]` lines and the end of the failed step, cut to a fixed size and masked before the text reaches Telegram or the job. Masking is a backstop, not a guarantee.
- **The card** names each failed job's step and the line that says what broke, picked by rules in the gate, not by a model, with the CI output behind a tap.
- **Where the fix goes:**
  - On a PR the App opened: a new commit on that same `hermes/` branch, from the commit on the card, including any commits the owner or a teammate pushed. The gate checks that the branch is still at that commit and pushes without force, so a push in between is refused (`fast-forward of the PR`).
  - On anyone else's PR: a new `hermes/<job id>` branch on top of their commit, opened as a PR into their branch. The teammate merges it into their own PR. The gate never pushes to a branch outside `hermes/`.
- **The job** starts from the PR's head commit, fetched as `refs/heads/pr/<number>` from `refs/pull/<number>/head`. The bundle rules apply to the job's own commits only.
- **Limits:** at most 2 follow-ups per PR, counted when a job starts. After that, a new failure gets a "needs you" note with the PR link and no buttons. One job at a time, as for tasks. The PR must still be open at the card's commit when the owner taps, or nothing starts.

```text
/ci <repo> 41
```

### 10. Code reviews of pull requests

`/review <repo> <PR number>` asks the coder for a code review of an open PR in a configured repo. The findings come to the owner's Telegram chat. Nothing is committed, pushed or posted to GitHub ([decisions](../decisions.md#coder-prs-on-the-free-plan-phase-11)).

- **Needs** the App key, for the read-only token (`contents` and `pull_requests` read) that reads the PR and fetches its code. No new App permission.
- **The card** shows the PR, its branches, head commit, author and title. Fork PRs and closed PRs get a reply and no card, and a second `/review` of the same commit while one is pending or running says so. On Approve the PR must still be open at the card's commit, or nothing starts (`Send /review again`). `/status` shows each job's kind (`task`, `ci` or `review`).
- **The job** diffs the PR's head from its fork point (`git merge-base`) and runs pstack's `thermo-nuclear-review` skill on it, without the instance's coding rules. The reply is a one-line verdict, then the findings, most severe first, with file and line.
- **Read-only:** Claude gets `Read,Glob,Grep,Skill,Agent` with `--permission-mode default`, and `Edit`, `Write`, `NotebookEdit` and `Bash` denied by name. The job ends with the status `reviewed` and no bundle, and the gate refuses any bundle, commit count or `ok` status from a review job (`Refused by rule 'review is read-only'`).
- **Limits:** one job at a time, and the same 42 minutes for Claude as any job. The subagent shares that time, so a large PR can run out of it. The skill's step that reads PR comments with `gh` is skipped: the job has no shell and no network beyond Anthropic's API.

```text
/review <repo> 160
```

### 11. Tests inside a job

A job can run the repo's tests, so pstack's test-first and prove-it-works steps have something to run, and the PR says what ran and how it ended ([decisions](../decisions.md#coder-prs-on-the-free-plan-phase-11)).

1. **Install bubblewrap** (once): `ssh <host> 'sudo apt-get install -y bubblewrap'`. Then run step 1 again: it installs `run-tests` to `/usr/local/lib/hermes-coder/bin` and the AppArmor profile `/etc/apparmor.d/hermes-coder-bwrap`, and loads it.
2. **Pin the command** in the instance file, one line per repo, named after the short name in upper case with `_` for anything else: `CODER_TEST_CODER_TEST=./test.sh`. It runs with `bash -c` inside the sandbox, in the clone's root. Run step 1 again with `CODER_INSTANCE_ENV`, then `sudo systemctl restart hermes-coder-gate`.
3. **Prove the sandbox** before the first real job, with the hostile test in [`test_sandbox_isolation.py`](../../generic/coder/test_sandbox_isolation.py), as `claude-runner` in a transient unit with every hardening flag of `hermes-coder-job@.service` and a canary login. Keep the flags in step with the unit, or the probe can pass while real jobs fail.

```bash
COPYFILE_DISABLE=1 tar --no-xattrs -C generic/coder -cf - run_tests.sh test_sandbox_isolation.py | ssh <host> 'd=$(sudo mktemp -d /home/claude-runner/probe.XXXX) && sudo tar -C "$d" -xf - && sudo chown -R claude-runner: "$d" && printf "sk-ant-oat01-CANARY%s" xxxxxxxxxxxxxxxxxxxxxxxxxxxxxx | sudo tee /run/canary-token >/dev/null && sudo systemd-run --quiet --wait --pipe --uid=claude-runner --gid=claude-runner -p WorkingDirectory="$d" -p NoNewPrivileges=yes -p PrivateTmp=yes -p ProtectSystem=strict -p ProtectKernelModules=yes -p ProtectControlGroups=yes -p RestrictSUIDSGID=yes -p LockPersonality=yes -p MemoryMax=2G -p TasksMax=512 -p ProtectHome=tmpfs -p BindPaths=/home/claude-runner -p ReadWritePaths="/home/claude-runner /srv/hermes-coder/outbox" -p IPAddressDeny=any -p "IPAddressAllow=127.0.0.53/32 160.79.104.0/23 153.61.224.0/22 2607:6bc0::/48" -p "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK" -p InaccessiblePaths="/etc/hermes-coder /var/lib/hermes-coder -/srv/hermes-notes" -p LoadCredential=claude-token:/run/canary-token -E PATH=/usr/local/lib/hermes-coder/bin:/usr/local/bin:/usr/bin:/bin -E CODER_TEST_WRAPPER="$d/run_tests.sh" -E CODER_PROBE_DIR="$d" -E CODER_PROBE_WORK=/home/claude-runner/work/t19700101-0000 python3 -I "$d/test_sandbox_isolation.py" -v; rc=$?; sudo rm -rf "$d" /run/canary-token; exit $rc'
```

- **Expect:** `OK`, with eleven `PROBE … BLOCKED` lines: the token in the environment, `/run/credentials`, `$CREDENTIALS_DIRECTORY`, `~/.claude` beside the clone, every `/proc/*/environ`, `1.1.1.1:443`, Anthropic's `160.79.104.10:443`, the DNS stub, the outbox, a nested user namespace and a 300 MB write to `/tmp`. Then `WROTE True`: the test wrote in its copy of the clone, and the real clone is unchanged. `CODER_PROBE_WORK` is a job-shaped clone path, because `run-tests` refuses any other.
- **In a job:** Claude has `Bash(run-tests)` only when the repo has a command, and the prompt asks it to run the tests before and after the change. After Claude ends, the job runs them once more on the final code, and the PR opens with a `Tests:` line from that run, such as ``Tests: `./test.sh` passed (exit 0, 1 s)``. A repo with no command gets `Tests: none run.`
- **Limits:** 8 minutes per run, inside the job's 60 (Claude has 42). No network, so no package installs: a repo whose tests need a registry, a database or secrets is not covered yet.

### 12. Paths a job may not touch

The gate pushes `hermes/<job id>` with the App's token, and that push starts the repo's CI with the repo's CI secrets, before the owner reads the PR. So the gate refuses a job whose commits touch a file CI runs ([decisions](../decisions.md#coder-prs-on-the-free-plan-phase-11)).

- **Always: everything under `.github/`,** workflows and composite actions included. The check reads every commit of the job, not the final diff, so a file added and removed again counts, and so does a rename into or out of the folder. Case does not matter. The refusal names the path: `Refused by rule '.github': a commit touches .github/actions/setup/action.yml.`
- **Per repo, the owner's list:** `CODER_CI_PATHS_<NAME>` in the instance file, named like `CODER_TEST_<NAME>`. It holds the other files this repo's CI runs, as comma-separated patterns. With no line, only `.github/` is protected.

```text
CODER_CI_PATHS_CODER_TEST=package.json,Makefile,.husky/*,scripts/ci/*
```

- **How a pattern matches.** It is compared with the file's path from the repo root. `*` matches any characters, `/` too; `?` matches one; `[ab]` matches one of a set. A pattern also covers every file in a folder it matches, so `.husky` and `.husky/*` protect the same files. `package.json` is the root file only; `*/package.json` covers the nested ones.
- **A bad list stops the gate.** An empty value, an empty entry (`a,,b` or a comma at the end), a leading `/`, a `..`, a `\`, an unclosed `[`, an entry over 200 characters, a list over 1,000, or a `CODER_CI_PATHS_*` name that fits no repo in `CODER_REPOS`: the gate exits at start with `a CODER_CI_PATHS_* list has an empty or malformed entry` or a line like it. A skipped entry would protect nothing, so none is skipped. The check sees only names that start with `CODER_CI_PATHS_`: a misspelt prefix (`CODER_CI_PATH_X`) is an unknown variable and is ignored, so read the line back after an edit.
- **Symlinks count.** The gate follows links as the kernel does, so a change that reaches a protected name through a link is refused, and so is a job that touches over 20,000 paths. A pattern that starts with a wildcard (`*/package.json`) makes the gate read every name in the repo; in a repo with a link to a folder above itself (`tests/root -> ..`), write the folder out (`apps/*/package.json`).
- **A loop refuses every job, when the name is protected.** `.github/loop -> loop` refuses every job in that repo until the link is removed; `node_modules/fix/loop -> loop` is skipped, since nothing can open it.
- **The job is told first.** The prompt names `.github/` and the repo's list as off limits, so Claude does not spend a run on a change the gate will refuse. The gate's check is the control; the prompt only saves time.
- **Apply:** edit the instance file, run step 1 again with `CODER_INSTANCE_ENV`, then `sudo systemctl restart hermes-coder-gate` and check `systemctl status hermes-coder-gate` shows it running.

## Verify

Run these after a rebuild, along with the checks in steps 3, 6, 7 and 11.

| Check | How | Expect |
|---|---|---|
| The unit tests pass | `python3 generic/coder/test_coder_gate.py` on the Mac (real git) | `OK` (181 tests at the freeze) |
| The server runs the reviewed code | run `install-check.sh`, or compare SHA-256 sums with the repo's files | `PASS  live files match this checkout` |
| No listener owned by `coder-gate` or `claude-runner` | `ss -ltnp`, idle and while a job runs | none |
| Secrets unreadable | as `bots`: `cat /etc/hermes-coder/gate.env`; as `claude-runner`: `ls /var/lib/hermes-coder` | `Permission denied` both |
| `claude-runner` cannot start a job | `systemctl start hermes-coder-job@t20261111-abcd.service` as `claude-runner` | `Interactive authentication required` |
| `claude-runner` cannot log in | a key in its `~/.ssh/authorized_keys`, then `ssh claude-runner@127.0.0.1` | `Permission denied`; sshd logs `not allowed because listed in DenyUsers` |
| No bot can reach `app` | `ls /home/bots/.hermes/profiles` | empty: the gateway serves only the default profile, and the bot has no `message_agent` (stage 3.1) |
| A group message starts nothing | `coder-test hello` in a group with the bot | nothing: with Group Privacy on, Telegram does not deliver it; the gate's private-chat rule is the second layer (unit tests) |
| A job leaves nothing for the next | as `claude-runner`, plant a fake `~/.local/bin/claude`, a `~/.claude/CLAUDE.md` with an instruction, and a `~/.gitconfig` hook path; then a dry-run job | the planted files don't run or reach the bundle; afterwards the home holds only `.claude.json`, plus `.claude/.credentials.json` unless the token is root-held, and the login still works |
| The guard clears ACLs | as root: `setfacl -m u:bots:rx` and a default ACL on the home, then `job_guard.sh` | no ACL entries left; `bots` gets `Permission denied` |
| The job reaches only Anthropic's API | a transient unit as `claude-runner` with the job's limits: `curl https://example.com`, then `https://api.anthropic.com` | example.com: `Connection timed out`; api.anthropic.com: an HTTP answer (`404` at `/`) |
| The job sees no other home | the same unit: `ls -la /home; ls /home/bots` | `/home` holds only `claude-runner`; `/home/bots`: `No such file or directory`; `/root` empty |
| Claude's tools cannot read the token | a transient unit with the job's flags and a canary credential (filter output for `sk-ant-`): Read, Glob and Grep on `/run` and `/proc`, Grep and Glob from `/`, Bash `cat`, `ls`, `grep`, `head` | all denied, or (searches from `/`) nothing found; the canary never appears |
| The job gets the narrow tool list | the installed `Config` from the server's `instance.env`, with a dummy Telegram token | `CODER_ALLOWED_TOOLS` as pinned in the instance file, nothing wider |
| The rules and plugins stay read-only | a job-like transient unit asked to edit the installed rules | the edit is refused; skills load only from `--plugin-dir` |
| The gate refuses bad bundles | bundles built from the mirror as `coder-gate` and passed to the installed `check_bundle`: a workflow edit, a workflow added then removed, an extra branch, a wrong branch name | `Refused by rule '.github'` (first two) and `one branch only` (last two) |
| The gate runs fsck itself | a bundle with a broken author line, fetched with `-c transfer.fsckObjects=true`, then passed to `check_bundle` | the fetch accepts it (git 2.43 skips fsck on bundles); the gate says `Refused by rule 'fsck'` |
| A bundle that unpacks huge is refused | a small bundle with 400 MB of zeros, `check_bundle` in a unit with `MemoryMax=256M` | `Refused by rule 'bundle size': the new objects unpack to over 64 MB` |
| A result from before the run is refused | unit tests (a planted passing bundle with a guessed nonce) | refused, nothing pushed |
| The test sandbox holds | `test_sandbox_isolation.py` through the installed `run-tests` with a canary login (step 11.3) | every probe blocked, as listed in step 11.3 |
| A closed PR gets no review card | `/review <repo> <closed PR>` | a one-line reply, and no card, job or job unit |
| Nothing runs before the tap | send a task, do not tap | job `pending`, no job unit, 0 `claude-runner` processes |
| The tap gives a dry run before the key | Approve on a `coder-test` task | `Dry run: checks passed. Would push hermes/<job id>: …`; the mirror still has only `main` |
| The root-held token works (step 3) | the token alone, in a transient unit as `claude-runner` with an empty home and the job's network limits; then a dry-run job | `token works`; the dry run passes, and `/home/claude-runner/.claude` is empty afterwards |
| The tap gives a PR with the key | Approve on a task in a test repo the App is installed on | a `hermes/<job id>` push and a PR by `app/<app-slug>` |
| A job cannot see the notes vault (one job, 2026-11-30) | while a job runs, list `/srv/hermes-notes` as `claude-runner` inside the job's mount namespace | `Permission denied`; the same user can list the outbox |

## Known limits

These are not tested live, or not covered.

- That a job whose git config changed is refused: unit tests only (2026-11-29).
- A job whose tests need network, packages from a registry, services or secrets: not covered (step 11).
- Unit tests only, not seen live: the log download's redirect target, the `refs/pull/<n>/head` fetch, the token scan, the protected-path and symlink rules, a git child or the gate running out of memory, a button press from someone other than the owner, and a branch that does not descend from the base.
- Whether Claude Code loads the clone's own `CLAUDE.md` under `--setting-sources user` (expected not: it is project scope). The gate's bundle rules are the control either way.
- Whether GitHub accepts a fix pushed on top of a person's commit that changed `.github/workflows/`, since the App has no Workflows permission. If it refuses, the push fails and nothing else happens.
- AWS refusing a run the App starts is not reproduced: check your deploy roles' trust policies.
- Code review, live: the subagent being denied Edit, Write and Bash, and whether an agent file in a PR's `.claude/agents/` loads under `--setting-sources user`.

## Undo

```bash
ssh <host> 'sudo systemctl disable --now hermes-coder-gate; sudo rm -f /etc/systemd/system/hermes-coder-gate.service /etc/systemd/system/hermes-coder-job@.service /etc/polkit-1/rules.d/50-hermes-coder.rules; sudo systemctl daemon-reload; sudo rm -rf /usr/local/lib/hermes-coder /etc/hermes-coder /var/lib/hermes-coder /srv/hermes-coder; sudo userdel -r claude-runner; sudo userdel coder-gate'
```

Then delete the bot in BotFather and sign the `claude-runner` session out at claude.ai. Removing the users removes the server's secrets; also delete the App's key in GitHub (Credentials, Key pairs), since a copy elsewhere would still work.

## Lessons

- **Claude declining is not a control.** A prompt injection in a repo file could change what Claude agrees to; the gate's bundle rules are the control, so test them with bundles Claude did not write.
- **Chain a secret's move with `&&`,** so the local copy is deleted only after the server stored it.
- **Expand globs inside `sudo`.** `sudo cat <glob>` expands as the SSH user, who may not list the folder, so a file that exists looks missing.
