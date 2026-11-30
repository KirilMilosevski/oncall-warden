# The rebuild drill

## Goal

Prove that the repo alone rebuilds the server: [`tools/ci-drill.sh`](../../tools/ci-drill.sh) creates a throwaway server with the Terraform module ([18](18-terraform.md)), runs `bootstrap-all.sh` ([ORDER.md](ORDER.md)) twice, checks the result and deletes the server. It runs from the Mac or from the manual GitHub Actions workflow `rebuild-drill`.

```mermaid
flowchart LR
  guard[token check<br/>and leftovers] --> tf[terraform apply<br/>one-time key] --> run1[bootstrap run 1] --> run2[bootstrap run 2] --> check[install-check.sh] --> del[terraform destroy]
```

| Stage | Passes when |
|---|---|
| token check | the token's project has no server without the label `role=ci-drill`, so a live token is refused |
| bootstrap, runs 1 and 2 | both exit 3 at `claude-login`, every step before it passed, and run 2 reports `changes on the server: none`; the Tailscale steps are skipped |
| [`install-check.sh`](../../generic/bootstrap/install-check.sh) | `bots` has no login shell or extra groups, the gateway is enabled and stopped, the sandbox firewall and its per-user jump are in place, `bots` reads the vault, no root-owned file in its home, the optional modules match their flags, the pinned versions, no failed unit |
| destroy | runs on success and failure, and a failed destroy fails the run; in Actions a last `if: always()` step runs `--cleanup`, which deletes every drill resource and fails if any is left, so a cancelled or timed-out run does not leak a server |

The drill stops at `claude-login` on purpose: the logins and tokens after it are the owner's, and a drill server never gets them. [`instances/ci/ci.env`](../../instances/ci/ci.env) holds made-up values and the installer checksums the owner has read.

`DRILL_UPGRADE_FROM` adds the life cycle ([22](22-life-cycle.md)): old versions first, then `upgrade.sh`, the data backup, `uninstall.sh`, a fresh run and the restore.

## Steps

### 1. The CI project and its token (owner)

Hetzner console: a new project `hermes-ci`, then Security, API tokens, a **Read & Write** token `ci-drill`. For runs from the Mac:

```bash
security add-generic-password -a "$USER" -s hermes-ops-hcloud-ci -w
```

### 2. Run it from the Mac

```bash
tools/live.sh 'HCLOUD_TOKEN="$(security find-generic-password -s hermes-ops-hcloud-ci -w)" tools/ci-drill.sh'
```

The Terraform state and the SSH key live in a temporary folder that the script deletes; the module folder keeps pointing at the live state. After stopping it with Ctrl-C, run the same command with `--cleanup`: the interrupt can cut its own cleanup short.

### 3. Run it from GitHub Actions

Once, before the first run: a repository environment `ci-drill` that allows the `main` branch only, then the token as its secret `HCLOUD_CI_TOKEN` (the prompt hides it). Create the environment first: a workflow that names a missing environment creates it with no branch rule, and the branch rule is what keeps a branch's changed script from reading the token.

```bash
gh api -X PUT repos/<owner>/<repo>/environments/ci-drill --input - <<<'{"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}'
gh api -X POST repos/<owner>/<repo>/environments/ci-drill/deployment-branch-policies -f name=main -f type=branch
gh secret set HCLOUD_CI_TOKEN --env ci-drill
```

Branch rules on environments of a private repository need a paid GitHub plan. If GitHub refuses the first command, do not fall back to a repository secret, which any branch's workflow can read: keep running the drill from the Mac.

Then Actions, `rebuild-drill`, Run workflow. Pressing Run is the approval for one server, created and deleted inside the run.

### 4. Weekly (optional)

The workflow also has a schedule: every Monday at 05:17 UTC. It does nothing until you turn it on, so a fork without the token above gets no failing run:

```bash
gh variable set WEEKLY_DRILL --body true     # on
gh variable set WEEKLY_DRILL --body false    # off again
```

Each run costs about 20 minutes of one small server (cents) and about 20 Actions minutes. A failed run emails the repository's watchers; nothing is repaired automatically. GitHub pauses scheduled workflows in a public repository after 60 days without a push, so a quiet project needs a push or a manual run now and then.

### When it stops at `installers`

An upstream installer changed. Download both (`https://claude.ai/install.sh`, `https://hermes-agent.nousresearch.com/install.sh`), read them, and put their sha256 in `instances/ci/ci.env`.

## Verify

First runs from the Mac, 2026-11-22, in `hermes-ci`:

| Run | Result |
|---|---|
| 1 | The server came up, then the script failed on its own bug (`terraform output` takes no `-input`). The cleanup still deleted all three resources: the failure path works. |
| 2 | Stopped at `tools`: the step copied all of `generic/` to the server, the local Terraform provider folder included, and the vault tools' ownership check refused it. Fixed in `bootstrap-all.sh`: `generic/terraform/` is not copied ([troubleshooting](../troubleshooting.md)). |
| 3 | Both bootstrap runs stopped at `claude-login`, the second in 97 s; all nine checks passed; destroyed. 522 s from first boot. |
| 4 | With the change report: exit 1 instead of 3, because `diff` exits 1 when files differ and `set -e` ended the report early. Fixed with `\|\| true`. |
| 5 | Run 1 listed what it wrote; run 2 printed `changes on the server: none` in 178 s; nine checks passed; destroyed after 832 s. |

Run 3 is also the first server made by the Terraform module, so [18](18-terraform.md) step 4b and the cloud-init user are proven: `bootstrap-all.sh` found `opsadmin` with working sudo and never logged in as root.

Not covered: the steps after `claude-login` (the logins, tokens and the running gateway), the Tailscale steps, and the coder.

## Undo

- Delete the workflow and the `ci-drill` environment, then the `hermes-ci` project in the console (it deletes everything in it).
- The Mac's copy of the token: `security delete-generic-password -s hermes-ops-hcloud-ci`.

## Lessons

- **A fresh server finds what a long-lived one hides.** The `.terraform` copy would hit any later run of the `tools` step from a checkout where Terraform had run; only a clean build showed it.
- **Cleanup that runs on failure is the part to test first.** Run 1 failed early, and the trap still deleted everything. A drill that leaks servers costs money quietly.
- **A CI token gets its own blast radius.** A separate project, plus a check that refuses any non-drill server, means a mistake with the token cannot reach the live server.
