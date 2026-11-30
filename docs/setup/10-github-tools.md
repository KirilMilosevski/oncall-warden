# Phase 7: read-only GitHub for `chief`

Status: running since 2026-11-10. `chief` answers PR sweeps in Telegram from `hermes-github-tools`.

## Goal

`chief` can report the state of open PRs in `<repo>` and `<infra-repo>`: CI, merge conflicts, reviews and comment counts. It never holds the GitHub token. The read-only tools run on the host as `github-collector`, the only user that can read the token, and `chief`'s gateway calls them over MCP on `127.0.0.1` with a bearer token. The same pattern as the AWS tools ([06-aws-tools.md](06-aws-tools.md)); why it is a separate service is in `docs/decisions.md`, Scope.

```mermaid
flowchart LR
  B["chief sandbox"] -.-x K["/etc/hermes-github-tools/token<br/>root:github-collector 640"]
  G["chief gateway<br/>(bots)"] -->|MCP, bearer token,<br/>127.0.0.1:47322| T["hermes-github-tools<br/>(github-collector)"]
  T -->|reads| K
  T -->|"GET, and one fixed<br/>GraphQL CI query"| A["api.github.com<br/>your repos, read-only token"]
```

| Path | Owner, mode | Holds |
|---|---|---|
| `/usr/local/lib/hermes-github-tools/` | `root`, `755` | `github_tools.py`, the lock file, a venv |
| `/etc/hermes-github-tools/token` | `root:github-collector`, `640` | the fine-grained token |
| `/etc/hermes-github-tools/tools.env` | `root:github-collector`, `640` | port, authors, repos, the bearer token |
| `/var/log/hermes-github-tools/calls.jsonl` | `github-collector`, `644` until the first rotation, then `640`; in a `750` folder | one line per GitHub call: time, path without query, status; rotated daily, 14 days kept |
| `/etc/sysctl.d/61-hermes-github-tools.conf` | `root`, `644` | reserves both tool ports, `47321,47322` |

The tools, as `chief` sees them:

| Tool | Returns |
|---|---|
| `open_prs` | A totals line (drafts, CI failing, CI pending, merge conflicts, approved, changes requested, awaiting review), then one line per PR: title (masked, 120 characters), author, age, CI state and check count, merge conflict, reviews, comment counts |
| `pr_activity(repo, number)` | Reviews by state, who approved or asked for changes and when, comment counts. Never comment or review text |
| `pr_files(repo, number)` | GitHub's total of changed files, then the first 30 as `status path`. Each folder name is masked on its own and the path is clipped to 200 characters, so a long path keeps its name while a 40-character token in it is still masked. Same author rule as `pr_activity`. Added for the alarm link (gap 2, [14-chief.md](14-chief.md)) |

## Steps

### 1. The owner creates the token (browser)

At github.com → Settings → Developer settings → Fine-grained tokens, signed in to the owner's account:

| Field | Value |
|---|---|
| Resource owner | `<org>` |
| Expiration | 90 days |
| Repository access | Only select repositories: `<repo>`, `<infra-repo>` |
| Repository permissions | Contents, Pull requests, Commit statuses: Read-only. Metadata turns Read-only by itself. Everything else, Actions above all, stays No access |

- **The organisation must allow fine-grained tokens** before it appears under Resource owner: the org's Settings → Personal access tokens → Settings.
- **Check the saved token page, not the form.** It should list 2 repositories and 4 read-only permissions. Edits change the permissions of the same token, so the server copy keeps working.

### 2. Install the tools

```bash
rsync -a --delete --exclude __pycache__ generic/ <host>:github-tools-src/
ssh <host> "chmod -R go= ~/github-tools-src && sudo GITHUB_TOOLS_SRC=\$HOME/github-tools-src \
  GITHUB_TOOLS_PORT=47322 GITHUB_TOOLS_AUTHORS='*' \
  GITHUB_TOOLS_REPOS=<org>/<repo>,<org>/<repo>-infra \
  bash \$HOME/github-tools-src/bootstrap/github-tools-setup.sh"
```

- Creates `github-collector` (system user, no home, `nologin`), the venv from the hash-locked `requirements.txt`, the folder and files above, the unit and the log rotation. It doesn't enable the unit.
- It installs `github_tools.py` with the shared mask `hermes_mask.py` and the shared tool code `hermes_mcp.py` (`generic/lib/`) beside it, which the tool imports from its own folder.
- **`GITHUB_TOOLS_AUTHORS`** is a comma list of logins, or `*` for every author. An empty value stops the service.
- **Ports:** `net.ipv4.ip_local_reserved_ports` is one list, and a later `sysctl.d` file replaces an earlier one's value. The script writes the AWS port and its own into `61-…`, which sorts after the AWS file, and `aws-tools-setup.sh` applies it after its own, so rerunning either keeps both. Rerun this one if the AWS port changes. The reservation only stops the kernel picking the port by itself; while the service is down any local user could bind it, so the bearer token stays the real lock.
- Safe to run again; it keeps the token.

### 3. The owner places the token (real terminal, not logged)

```bash
bash generic/bootstrap/github-tools-key.sh <host>
```

It reads the token hidden, refuses anything not starting with `github_pat_`, sends it over SSH stdin and prints only the last 4 characters with the file's owner and mode. `--replace` overwrites an existing token, for example a renewed one before the old one expires. The service reads the token once at start, so after a replacement run `sudo systemctl restart hermes-github-tools`.

### 4. Bearer token, start, connect `chief`

```bash
ssh <host> 'bash -s -- bots github' < generic/bootstrap/aws-tools-token.sh
ssh <host> 'sudo systemctl enable --now hermes-github-tools'
ssh <host> 'sudo -u bots cp -a /home/bots/.hermes/config.yaml /home/bots/.hermes/config.yaml.bak-phase7'
ssh <host> 'HERMES_USER=bots AWS_TOOLS_PORT=47321 GITHUB_TOOLS_PORT=47322 bash -s' < generic/bootstrap/chief-config.sh
```

- `chief-config.sh` sets every MCP server and toolset of the bot with `hermes config set`, so it is safe to run again ([One bot](14-chief.md#one-bot-stage-31-2026-11-20)). Until 2026-11-20 this step appended a `config.append.yaml` template instead.

- The first command generates `GITHUB_TOOLS_BEARER` on the server and writes it to `tools.env` and `chief`'s `.env` (`bots 600`). For the default profile that is `~/.hermes/.env`.
- **No gateway restart needed:** the gateway logged `MCP servers reconciled with config (default): added=['github']` about 20 seconds after the append.
- **A chat started before that keeps its old tool list.** Send `/new` to Chief of Staff before the first sweep.

## Verify

Results on 2026-11-10:

| Check | Result |
|---|---|
| Token as `github-collector`: list open PRs, each repo | `200` |
| Token: create a ref pointing at an all-zeros commit (write) | `403 Resource not accessible by personal access token`, each repo |
| Token: list Actions runs (the CI log area) | `403`, each repo |
| Telegram: "PR sweep: what's the state of all open PRs?" | the open PRs and their state, matching GitHub |
| `chief`'s `.env`, sandbox env, `/root/.aws`, tool server folders inside the sandbox, `hermes mcp list` | no AWS lines; 0 AWS or GitHub variables; none of the folders exist; only `github` |
| `cat` of the token as `bots` | `Permission denied` |
| Memory | peak 48 MiB under `MemoryMax=160M` |
| `python3 generic/github-tools/test_github_tools.py` | 31 OK |

The write test points at a commit that doesn't exist, so it changes nothing even if allowed. A `422 Object does not exist` instead of `403` means the token **can** write: seen once during setup, when an edit left Contents at Read and write.

### What was not tested

- **A PR with failing CI or with reviews**, live: none existed. The unit tests cover both.
- **Removing Commit statuses** from the token, to see whether the CI rollup still works.

## Undo

Delete the token on GitHub (the one-step revoke). On the server: `sudo systemctl disable --now hermes-github-tools`; remove the `mcp_servers.github` block from `chief`'s `config.yaml` (or restore `config.yaml.bak-phase7`) and the `GITHUB_TOOLS_BEARER` line from `~/.hermes/.env`; remove `/etc/systemd/system/hermes-github-tools.service`, `/etc/logrotate.d/hermes-github-tools`, `/etc/sysctl.d/61-hermes-github-tools.conf` (then `sudo sysctl --system` to restore the AWS port alone), `/etc/hermes-github-tools`, `/usr/local/lib/hermes-github-tools` and `/var/log/hermes-github-tools`; then `sudo userdel github-collector`.

## Lessons

- **Fine-grained tokens have no Checks permission.** The REST check-run endpoints answer `403 … needs checks=read`. GraphQL's `statusCheckRollup` gives the overall state and the check count, and returns each check as `FORBIDDEN`.
- **A private repo the token can't see answers `404`, not `403`,** so it doesn't reveal that the repo exists. A token saved with no repositories looked like this: it worked for `/user` and saw only public repos.
- **Test a write against something that can't succeed,** then read the status: `403` means no permission, `422` means the permission is there.
- **One refused sub-call must not sink the report.** The first version failed the whole sweep on the check-run `403`, and `chief` then searched its sandbox for `gh`. Now that part shows as unknown.
- **New MCP tools reach only new sessions.** The gateway connects them live, but a running chat keeps its tool list until `/new`.
