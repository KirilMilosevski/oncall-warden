#!/usr/bin/env python3
"""Interactive setup: values in, credentials checked, instance file out (and `--check NAME` to re-check one later).

Reads instances/example.env for the keys, their comments and the ENABLE_* modules, so a new module flag is
picked up without a change here. Every credential is checked with one read-only call. Secrets are read from the
environment or at a hidden prompt, are never printed, and are never written: the instance file holds values only.
"""

import argparse
import getpass
import http.client
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "instances" / "example.env"
TFVARS_EXAMPLE = REPO / "instances" / "example.hetzner.tfvars"
SUBSCRIPTION = "claude-subscription-directsdk-experimental"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
SAFE_HCL = re.compile(r"^[A-Za-z0-9_./~@:+ =-]*$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class Failure(Exception):
    """A value or credential that cannot be used. The message is safe to print."""


@dataclass
class Endpoints:
    telegram: str = "https://api.telegram.org"
    github: str = "https://api.github.com"
    hetzner: str = "https://api.hetzner.cloud"
    anthropic: str = "https://api.anthropic.com"
    aws: str = "aws"

    @classmethod
    def from_env(cls, env):
        e = cls()
        return cls(
            env.get("HERMES_SETUP_TELEGRAM_API", e.telegram), env.get("HERMES_SETUP_GITHUB_API", e.github),
            env.get("HERMES_SETUP_HETZNER_API", e.hetzner), env.get("HERMES_SETUP_ANTHROPIC_API", e.anthropic),
            env.get("HERMES_SETUP_AWS_CLI", e.aws))


@dataclass
class Entry:
    key: str
    value: str
    comment: str


@dataclass
class Module:
    flag: str
    default: str
    comment: str


def parse_example(text):
    """The keys of example.env in order, each with the comment lines right above it."""
    entries, pending = [], []
    for line in text.splitlines():
        if line.startswith("#"):
            pending.append(line.lstrip("# ").rstrip())
            continue
        m = re.match(r"^([A-Z_][A-Z0-9_]*)=(.*)$", line)
        if m:
            words = shlex.split(m.group(2))
            entries.append(Entry(m.group(1), words[0] if words else "", " ".join(pending)))
        pending = []
    return entries


def modules_of(entries):
    return [Module(e.key, e.value, e.comment) for e in entries if re.fullmatch(r"ENABLE_[A-Z0-9_]+", e.key)]


def shell_value(value):
    if "\n" in value or "\r" in value:
        raise Failure("a value cannot hold a line break")
    return value if re.fullmatch(r"[A-Za-z0-9_./:@%+=,-]*", value) else shlex.quote(value)


def render_env(example_text, values):
    """The example with the given keys replaced; comments, order and untouched keys stay."""
    out = []
    for line in example_text.splitlines():
        m = re.match(r"^([A-Z_][A-Z0-9_]*)=", line)
        out.append(f"{m.group(1)}={shell_value(values[m.group(1)])}" if m and m.group(1) in values else line)
    return "\n".join(out) + "\n"


# ---- credential checks: one read-only call each. Messages never hold the secret or a URL that carries it. ----

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib would send the token on to wherever a redirect points; a 3xx is a refusal.


OPENER = urllib.request.build_opener(_NoRedirect)


def http_json(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        with e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
        raise Failure(f"could not reach the service ({type(e).__name__}); check the network and try again") from None


def check_telegram(ep, token, owner_id=""):
    status, body = http_json(f"{ep.telegram}/bot{token}/getMe")
    if status != 200 or not body.get("ok"):
        raise Failure("Telegram refused the bot token (getMe failed). Copy it again from BotFather.")
    msg = f"Telegram bot @{body.get('result', {}).get('username', '?')} accepted."
    if owner_id:
        status, chat = http_json(f"{ep.telegram}/bot{token}/getChat?chat_id={owner_id}")
        if status != 200 or not chat.get("ok"):
            msg += " Warning: the bot cannot see your Telegram ID yet; open the bot in Telegram and press Start."
    return msg


def check_github(ep, token, repos):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    status, _ = http_json(f"{ep.github}/user", headers)
    if status == 403:  # a fine-grained token without account permissions can still read its repos
        pass
    elif status != 200:
        raise Failure(f"GitHub did not accept the token (HTTP {status}). Create a fine-grained token and paste it again.")
    for repo in repos:
        status, _ = http_json(f"{ep.github}/repos/{repo}", headers)
        if status != 200:
            raise Failure(f"the token cannot read {repo} (HTTP {status}). Give it read access to that repo, "
                          "or fix the name.")
    return f"GitHub token accepted, {len(repos)} repo(s) readable."


def check_hetzner(ep, token):
    status, body = http_json(f"{ep.hetzner}/v1/servers?per_page=1", {"Authorization": f"Bearer {token}"})
    if status != 200:
        raise Failure(f"Hetzner refused the token (HTTP {status}). Make a read & write token in the project.")
    return "Hetzner token accepted (servers listed)."


def check_anthropic(ep, key):
    status, _ = http_json(f"{ep.anthropic}/v1/models?limit=1", {"x-api-key": key, "anthropic-version": "2023-06-01"})
    if status != 200:
        raise Failure(f"Anthropic refused the API key (HTTP {status}).")
    return "Anthropic API key accepted."


def check_aws(ep, profile, expected_account="", env=None):
    cmd = [ep.aws, "sts", "get-caller-identity", "--output", "json"] + (["--profile", profile] if profile else [])
    try:
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False,
                             env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failure(f"could not run the AWS CLI ({type(e).__name__}); install it and run `aws configure`") from None
    if run.returncode != 0:
        tried = f"profile '{profile}'" if profile else "the default credentials (no AWS_PROFILE set)"
        raise Failure(f"AWS refused {tried} (sts get-caller-identity failed). Name the profile you use for this "
                      "account (type it at the profile prompt, or AWS_PROFILE=<name> ./setup) (`aws configure list-profiles` shows them), "
                      "and run `aws sso login --profile <name>` first if it uses SSO.")
    try:
        who = json.loads(run.stdout)
        account, arn = who["Account"], who["Arn"]
    except (ValueError, KeyError):
        raise Failure("the AWS CLI answered in a format this wizard does not know") from None
    if expected_account and expected_account != account:
        raise Failure(f"the credentials belong to account {account}, not {expected_account}")
    warn = " Warning: this is the root user; use a named IAM identity." if arn.endswith(":root") else ""
    return account, f"AWS account {account} as {arn}.{warn}"


def aws_cli(ep, args, env=None):
    """Stdout of one AWS CLI call, or None when it failed or the CLI is missing."""
    try:
        done = subprocess.run([ep.aws, *args], capture_output=True, text=True, timeout=30, check=False,
                              env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def aws_profiles(ep, env=None):
    return (aws_cli(ep, ["configure", "list-profiles"], env) or "").split()


def region_note(ep, profile, env=None):
    """One line on the profile's region: the AWS tools read eu-central-1 only."""
    region = aws_cli(ep, ["configure", "get", "region"] + (["--profile", profile] if profile else []), env) or ""
    if region == "eu-central-1":
        return "ok region eu-central-1"
    where = f"region {region}" if region else "no region set"
    return f"! {where}: the AWS tools read eu-central-1 only, so alarms and queues elsewhere stay invisible"


# ---- the run ----

@dataclass
class Result:
    name: str
    target: Path
    values: dict
    enabled: dict
    ssh_host: str
    has_hcloud: bool
    tfvars: object = None


def secret_shaped(value):
    """A long unbroken run of letters and digits is more likely a pasted token than an answer: never saved."""
    return len(value) >= 24 and not re.search(r"[\s,]", value) and bool(re.search(r"\d", value)) and bool(re.search(r"[A-Za-z]", value))


@dataclass
class Session:
    env: dict
    interactive: bool
    ep: Endpoints
    offline: bool = False
    out: object = sys.stdout
    answers: dict = field(default_factory=dict)
    draft: dict = field(default_factory=dict)
    draft_path: object = None

    def use_draft(self, path):
        """Remember non-secret answers in `path`; offer them as defaults when a terminal is attached."""
        if not self.interactive:
            return
        self.draft_path = path
        if path.is_file():
            try:
                saved = json.loads(path.read_text())
                self.draft = {k: v for k, v in saved.items() if isinstance(k, str) and isinstance(v, str)
                              and not secret_shaped(v)}
            except (OSError, ValueError, AttributeError):
                self.draft = {}
            if self.draft:
                self.say(f"Resuming: {len(self.draft)} earlier answers are offered as defaults (no secret is ever saved).")

    def remember(self, key, value):
        if self.draft_path is None or secret_shaped(value):
            return
        self.draft[key] = value
        try:
            self.draft_path.parent.mkdir(parents=True, exist_ok=True)
            self.draft_path.write_text(json.dumps(self.draft, indent=1) + "\n")
            self.draft_path.chmod(0o600)
        except OSError:
            pass

    def clear_draft(self):
        if self.draft_path is not None:
            self.draft_path.unlink(missing_ok=True)

    def say(self, text=""):
        print(text, file=self.out)

    def ask(self, key, prompt, default="", secret=False, required=False, check=None, env_key=None):
        """env > prompt (when a terminal is attached) > default. A rejected value is asked again, unless it came
        from the environment."""
        source = self.env.get(env_key or key, "").strip()
        if self.interactive and not secret and key in self.draft:
            default = self.draft[key]
        for attempt in range(3):
            from_env = bool(source) and attempt == 0
            if from_env:
                value = source
            elif self.interactive:
                shown = "" if secret or not default else f" [{default}]"
                ask = getpass.getpass if secret else input
                value = ask(f"{prompt}{shown}{' (hidden)' if secret else ''}: ").strip() or default
            else:
                value = default
            if not value:
                if not required:
                    return ""
                if self.interactive and not from_env:
                    self.say(f"  x {key} cannot be empty.")
                    continue
                raise Failure(f"{key} is required: set it in the environment ({env_key or key}) or run in a terminal")
            try:
                if secret and re.search(r"\s", value):
                    raise Failure(f"{key} must not hold spaces or line breaks; copy only the token")
                if check:
                    check(value)
                if not secret:
                    self.remember(key, value)
                return value
            except Failure as e:
                self.say(f"  x {e}")
                if from_env or not self.interactive:
                    raise
        raise Failure(f"{key}: three bad answers in a row, stopping")

    def yes_no(self, key, prompt, default):
        value = self.env.get(key, "")
        if self.interactive and key in self.draft:
            default = self.draft[key]
        if not value and self.interactive:
            value = input(f"{prompt} (yes/no) [{default}]: ").strip().lower() or default
        value = (value or default).lower()
        if value not in ("yes", "no"):
            raise Failure(f"{key} must be yes or no, not '{value}'")
        self.remember(key, value)
        return value


def pattern(regex, message):
    def check(value):
        if not re.fullmatch(regex, value):
            raise Failure(message)
    return check


def choose_profile(s):
    """AWS_PROFILE from the environment, else a pick from the profiles `aws` knows about."""
    profile = s.env.get("AWS_PROFILE", "")
    if profile or not s.interactive:
        return profile
    names = aws_profiles(s.ep, s.env)
    default = s.draft.get("AWS_PROFILE", "")
    if names:
        s.say("  AWS profiles found: " + ", ".join(f"{i}) {n}" for i, n in enumerate(names, 1)))
    answer = input(f"AWS profile{', number or name' if names else ''} [{default or 'default credentials'}]: ").strip() or default
    if answer.isdigit() and 1 <= int(answer) <= len(names):
        answer = names[int(answer) - 1]
    if answer:
        s.remember("AWS_PROFILE", answer)
    return answer


def public_ipv4(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        raise Failure("an IPv4 address like 93.184.216.34") from None
    if not ip.is_global:
        raise Failure("that is a private or reserved address; use your public one")


def hcl_string(value):
    """A double-quoted HCL string for a value limited to plain path and name characters (no quotes, `$`, `{`, `\\`)."""
    if not SAFE_HCL.match(value):
        raise Failure("use only letters, digits and _ . / ~ @ : + = - and spaces")
    return f'"{value}"'


def ssh_key_exists(value):
    hcl_string(value)
    if not Path(value).expanduser().is_file():
        raise Failure("no such file; make one with `ssh-keygen -t ed25519 -f <path without .pub>`")


def render_tfvars(template, values):
    """The tfvars template with the given keys replaced (HCL literals); comments and order stay."""
    out = []
    for line in template.splitlines():
        m = re.match(r"^(\w+)(\s*=\s*).*$", line)
        out.append(f"{m.group(1)}{m.group(2)}{values[m.group(1)]}" if m and m.group(1) in values else line)
    return "\n".join(out) + "\n"


def ask_tfvars(s, host, folder):
    """The Hetzner Terraform variables: the answers, or None when the file exists or the owner declines."""
    path = folder / "hetzner.tfvars"
    if path.exists():
        s.say(f"  {path.name} exists and is left as it is.")
        return None
    if s.yes_no("WRITE_HETZNER_TFVARS", "  Write hetzner.tfvars for Terraform now?", "yes" if s.interactive else "no") != "yes":
        return None
    kind = s.ask("HCLOUD_SERVER_TYPE", "Server type", "cx23", check=pattern(r"[a-z0-9]+", "letters and digits, like cx23"))
    where = s.ask("HCLOUD_LOCATION", "Location", "fsn1", check=pattern(r"[a-z0-9]+", "letters and digits, like fsn1"))
    key = s.ask("SSH_PUBLIC_KEY_FILE", "Public SSH key file for the server", f"~/.ssh/id_ed25519_{host}.pub",
                check=ssh_key_exists)
    if not key.startswith("~"):  # Terraform runs from another folder: a relative path would point elsewhere
        key = os.path.abspath(key)
    ip = s.ask("SSH_ALLOWED_IP", "Your public IPv4, the only address allowed to SSH in until you move to Tailscale",
               required=True, check=public_ipv4)
    return {"name": hcl_string(host), "firewall_name": hcl_string(f"{host}-ssh"), "ssh_key_name": hcl_string(f"mac-{host}"),
            "ssh_public_key_file": hcl_string(key), "server_type": hcl_string(kind), "location": hcl_string(where),
            "ssh_allowed_cidrs": f'[{hcl_string(f"{ip}/32")}]'}


def split_repos(text):
    repos = [r.strip() for r in text.split(",") if r.strip()]
    for r in repos:
        if not REPO_RE.match(r):
            raise Failure(f"'{r}' is not owner/name")
    return repos


def run(s, entries, example_text, env_dir=None):
    values = {e.key: e.value for e in entries}
    say = s.say

    def live(fn, *args):
        """A credential check that is skipped offline and prints its result."""
        return lambda value: None if s.offline else say("  ok " + fn(s.ep, value, *args))

    say("hermes-ops setup: values go into an instance file, credentials are only checked, never saved.\n")
    name = s.ask("INSTANCE_NAME", "Instance name (lowercase, becomes instances/<name>/)", required=True,
                 check=pattern(NAME_RE.pattern, "use lowercase letters, digits and dashes, starting with a letter"))
    if name in ("example", "ci"):
        raise Failure(f"'{name}' is reserved")
    target = (env_dir or REPO / "instances") / name / f"{name}.env"
    if target.exists() and s.env.get("HERMES_SETUP_OVERWRITE") != "1":
        raise Failure(f"{target} exists; move it away, or set HERMES_SETUP_OVERWRITE=1 "
                      "(the new file starts from example.env, so values this wizard does not ask for are reset)")

    s.use_draft(target.parent / "setup-draft.json")

    enabled = {}
    say("\nModules (the AWS tools, the notes inbox and incident records are always installed):")
    for m in modules_of(entries):
        enabled[m.flag] = values[m.flag] = s.yes_no(m.flag, f"  {m.flag}: {m.comment.split('.')[0][:70]}", m.default)

    say("\n-- Server --")
    values["TS_HOSTNAME"] = s.ask("TS_HOSTNAME", "Server name on the tailnet (lowercase letters, digits, dashes)", values["TS_HOSTNAME"],
                                  check=pattern(HOST_RE.pattern, "use lowercase letters, digits and dashes, up to 63 characters"))
    hcloud = s.ask("HCLOUD_TOKEN", "Hetzner API token for Terraform (empty if you made the server in the console)",
                   secret=True, check=live(check_hetzner))
    tfvars = ask_tfvars(s, values["TS_HOSTNAME"], target.parent) if hcloud else None

    say("\n-- AWS (read-only tools) --")
    profile = choose_profile(s)
    if s.offline:
        account = s.ask("AWS_ACCOUNT_ID", "AWS account ID (12 digits)", required=True,
                        check=pattern(r"\d{12}", "an AWS account ID has 12 digits"))
    else:
        account, msg = check_aws(s.ep, profile, s.env.get("AWS_ACCOUNT_ID", ""), s.env)
        say("  ok " + msg)
        say("  " + region_note(s.ep, profile, s.env))
    values["AWS_ACCOUNT_ID"] = account
    values["AWS_TOOLS_NAME_PREFIX"] = s.ask("AWS_TOOLS_NAME_PREFIX",
                                            "Name prefix of your AWS resources, for example 'myapp' for myapp-alarms and myapp-queue (only names starting with it are read)", required=True)
    values["AWS_TOOLS_BUDGETS"] = s.ask("AWS_TOOLS_BUDGETS", "Budget names to read, comma-separated (optional)")

    values["NOTES_REPO"] = s.ask("NOTES_REPO", "Private GitHub repo for the notes vault backup, owner/name", required=True,
                                 check=pattern(REPO_RE.pattern, "use owner/name"))

    say("\n-- Telegram --")
    owner = s.ask("TELEGRAM_ALLOWED_USERS", "Your numeric Telegram user ID, digits only, like 123456789 (message @userinfobot to see it)", required=True,
                  check=pattern(r"\d{5,15}", "a Telegram user ID is digits only"))
    values["TELEGRAM_ALLOWED_USERS"] = owner
    s.ask("TELEGRAM_BOT_TOKEN", "Telegram bot token from BotFather, like 123456:ABC-DEF (not the bot's @name)", secret=True, required=True,
          check=live(check_telegram, owner))

    if enabled.get("ENABLE_GITHUB") == "yes":
        say("\n-- GitHub (read-only tools) --")
        repos = s.ask("GITHUB_TOOLS_REPOS", "Repos the tools may read, owner/name comma-separated", required=True,
                      check=split_repos)
        values["GITHUB_TOOLS_REPOS"] = repos
        s.ask("GITHUB_TOKEN", "GitHub fine-grained token, read-only on those repos (github.com/settings/personal-access-tokens/new)", secret=True, required=True,
              check=live(check_github, split_repos(repos)))

    say("\n-- Model --")
    provider = s.ask("HERMES_PROVIDER", "Model source: 'subscription' (Claude subscription) or 'api' (pay per token)",
                     "subscription", check=pattern("subscription|api|anthropic|" + SUBSCRIPTION,
                                                   "answer subscription or api"))
    if provider in ("api", "anthropic"):
        values["HERMES_PROVIDER"] = "anthropic"
        values["HERMES_CHAT_MODEL"] = s.ask("HERMES_CHAT_MODEL", "Chat model id", "claude-sonnet-4-6")
        values["HERMES_CRON_MODEL"] = s.ask("HERMES_CRON_MODEL", "Scheduled-job model id", "claude-haiku-4-5")
        s.ask("ANTHROPIC_API_KEY", "Anthropic API key", secret=True, required=True, check=live(check_anthropic))
    else:
        values["HERMES_PROVIDER"] = SUBSCRIPTION
        say("  Subscription login cannot be checked from here: you log in on the server later.")

    ssh_host = s.ask("SSH_HOST", "SSH host alias of the server to install on (empty to stop after the file)")

    target.parent.mkdir(parents=True, exist_ok=True)
    deny = target.parent / "deny-list.txt"
    if not deny.exists():
        deny.write_text("# Strings that must stay private to this instance, one per line (docs/README.md, conventions).\n")
    target.write_text(render_env(example_text, values))
    say(f"\nWrote {target}")
    tfvars_path = None
    if tfvars:
        tfvars_path = target.parent / "hetzner.tfvars"
        tfvars_path.write_text(render_tfvars(TFVARS_EXAMPLE.read_text(), tfvars))
        say(f"Wrote {tfvars_path}")
    s.clear_draft()
    return Result(name, target, values, enabled, ssh_host, bool(hcloud), tfvars_path)


def checklist(r):
    values, enabled, ssh_host = r.values, r.enabled, r.ssh_host
    host = ssh_host or "<ssh-host>"
    lines = ["", "Still to do by hand (the wizard never touches a server or stores a secret):"]
    lines.append(f"  [ ] BotFather: make the chief bot, then `bash generic/bootstrap/set-secret.sh {host} "
                 f"{values['HERMES_USER']} TELEGRAM_BOT_TOKEN` (docs/setup/03-telegram-gateway.md)")
    if values["HERMES_PROVIDER"] == "anthropic":
        lines.append(f"  [ ] Place the Anthropic key: `bash generic/bootstrap/set-secret.sh {host} "
                     f"{values['HERMES_USER']} ANTHROPIC_API_KEY`")
    else:
        lines.append("  [ ] Log in to Claude on the server: `claude auth login` as the bots' user (docs/setup/04-separate-users.md)")
    lines.append("  [ ] BotFather: the approver bot for the notes, then set-gate-token.sh (docs/setup/05-vault.md)")
    if enabled.get("ENABLE_GITHUB") == "yes":
        lines.append(f"  [ ] Place the GitHub token: `bash generic/bootstrap/github-tools-key.sh {host}` (docs/setup/10-github-tools.md)")
    for flag in sorted(f for f, v in enabled.items() if v == "yes" and f not in ("ENABLE_GITHUB", "ENABLE_VAULT_SEARCH")):
        lines.append(f"  [ ] {flag}=yes: see docs/setup/ORDER.md for what it needs")
    lines.append("  [ ] The coder (optional): its own bot and a GitHub App (docs/setup/15-coder.md)")
    lines.append("  [ ] Tailscale (advised): the installer stops at its `tailscale` gate; on a test server pass --skip tailscale,tailscale-socket (docs/setup/01-hardening.md)")
    if r.tfvars:
        lines.append(f"  [ ] The server: `terraform plan` with {r.tfvars.name} written for you (docs/setup/18-terraform.md, steps 3 and 4b), then an SSH alias")
    elif not r.has_hcloud:
        lines.append("  [ ] The server: make an Ubuntu 24.04 server and an SSH alias (docs/setup/00-prerequisites.md)")
    return lines


def check_instance(s, name, entries, env_dir=None):
    """`--check NAME`: re-validate an instance file. Secrets are not stored, so a credential is checked only when it
    is in the environment. Returns the number of problems."""
    folder = (env_dir or REPO / "instances") / name
    path = folder / f"{name}.env"
    if not NAME_RE.match(name) or not path.is_file():
        raise Failure(f"there is no instance file at {path}")
    expected = {e.key for e in entries}
    problems = []

    def bad(message):
        problems.append(message)
        s.say("  x " + message)

    values = {}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^([A-Z_][A-Z0-9_]*)=(.*)$", line)
        if not m:
            bad(f"line {number} is not KEY=value; bash would run it as a command")
            continue
        try:
            words = shlex.split(m.group(2))
        except ValueError:
            bad(f"line {number}: {m.group(1)} has an unclosed quote")
            continue
        if len(words) > 1:
            bad(f"line {number}: {m.group(1)} holds {len(words)} words; bash would run the rest as a command, so quote the value")
        values[m.group(1)] = words[0] if words else ""

    def attempt(label, fn, *args):
        try:
            s.say("  ok " + fn(*args))
        except Failure as e:
            bad(f"{label}: {e}")

    s.say(f"Checking {path.name}")
    for key in sorted(expected - values.keys()):
        bad(f"{key} is missing; copy its line from instances/example.env")
    for key in sorted(values.keys() - expected):
        s.say(f"  ! {key} is not in example.env")
    enabled = {}
    for m in modules_of(entries):
        enabled[m.flag] = values.get(m.flag, "")
        if enabled[m.flag] not in ("yes", "no"):
            bad(f"{m.flag} must be yes or no, not '{enabled[m.flag]}'")
    rules = [("TS_HOSTNAME", HOST_RE.pattern, "use lowercase letters, digits and dashes, up to 63 characters"),
             ("AWS_ACCOUNT_ID", r"\d{12}", "an AWS account ID has 12 digits"),
             ("AWS_TOOLS_NAME_PREFIX", r"[A-Za-z0-9._-]+", "set the name prefix of your AWS resources"),
             ("NOTES_REPO", REPO_RE.pattern, "use owner/name"),
             ("TELEGRAM_ALLOWED_USERS", r"\d{5,15}", "a Telegram user ID is digits only"),
             ("HERMES_PROVIDER", f"anthropic|{SUBSCRIPTION}", "must be anthropic or the subscription plugin")]
    for key, regex, message in rules:
        if key in values and not re.fullmatch(regex, values[key]):
            bad(f"{key}: {message}")
    repos = []
    if enabled.get("ENABLE_GITHUB") == "yes":
        try:
            repos = split_repos(values.get("GITHUB_TOOLS_REPOS", ""))
            if not repos:
                raise Failure("is empty while ENABLE_GITHUB=yes")
        except Failure as e:
            bad(f"GITHUB_TOOLS_REPOS: {e}")
    if not problems:
        s.say("  ok the file is complete")
    if (folder / "hetzner.tfvars").is_file():
        s.say("  ok hetzner.tfvars is present")

    def credential(label, env_key, fn, *args):
        token = s.env.get(env_key, "").strip()
        if s.offline or not token:
            s.say(f"  - {label}: not checked ({env_key} is not in the environment)" if not s.offline else f"  - {label}: offline")
        else:
            attempt(label, fn, s.ep, token, *args)

    if not s.offline:
        profile = s.env.get("AWS_PROFILE", "")
        before = len(problems)
        attempt("AWS", lambda: check_aws(s.ep, profile, values.get("AWS_ACCOUNT_ID", ""), s.env)[1])
        if len(problems) == before:
            s.say("  " + region_note(s.ep, profile, s.env))
    credential("Hetzner", "HCLOUD_TOKEN", check_hetzner)
    credential("Telegram", "TELEGRAM_BOT_TOKEN", check_telegram, values.get("TELEGRAM_ALLOWED_USERS", ""))
    if enabled.get("ENABLE_GITHUB") == "yes":
        credential("GitHub", "GITHUB_TOKEN", check_github, repos)
    if values.get("HERMES_PROVIDER") == "anthropic":
        credential("Anthropic", "ANTHROPIC_API_KEY", check_anthropic)
    s.say("\n" + ("All checks passed." if not problems else f"{len(problems)} problem(s) found."))
    return len(problems)


def guarded(s, fn):
    """(result, exit code): the code is None when fn succeeded. Never prints a traceback, which could hold a token."""
    try:
        return fn(), None
    except Failure as e:
        done = f"\nStopped: {e}"
        code = 1
    except (KeyboardInterrupt, EOFError):
        done, code = "\nStopped by you; no instance file was written.", 130
    except Exception as e:  # noqa: BLE001 (a traceback could print a secret: say only the type)
        done = (f"\nStopped by an unexpected error ({type(e).__name__}). No instance file was written. Run again, "
                "or report this without any token in it.")
        code = 1
    if s.draft_path is not None and s.draft_path.exists():
        done += "\nYour answers so far (no secrets) are saved: run ./setup again and press Enter to keep them."
    print(done, file=s.out)
    return None, code


def main(argv=None, env=None, ep=None, out=sys.stdout, env_dir=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--offline", action="store_true", help="skip the credential checks")
    ap.add_argument("--no-install", action="store_true", help="do not offer to run the installer")
    ap.add_argument("--list-modules", action="store_true", help="print the modules found in example.env and stop")
    ap.add_argument("--check", metavar="NAME", help="re-check instances/NAME/NAME.env without asking anything")
    args = ap.parse_args(argv)
    env = dict(os.environ if env is None else env)
    ep = ep or Endpoints.from_env(env)
    example_text = EXAMPLE.read_text()
    entries = parse_example(example_text)
    if args.list_modules:
        for m in modules_of(entries):
            print(f"{m.flag} (default {m.default})", file=out)
        return 0
    interactive = sys.stdin.isatty() and not env.get("HERMES_SETUP_NONINTERACTIVE")
    s = Session(env, interactive, ep, args.offline, out)
    if args.check:
        problems, code = guarded(s, lambda: check_instance(s, args.check, entries, env_dir))
        return code if code is not None else (1 if problems else 0)
    result, code = guarded(s, lambda: run(s, entries, example_text, env_dir))
    if code is not None:
        return code
    for line in checklist(result):
        print(line, file=out)
    target, ssh_host = result.target, result.ssh_host
    rel = target.relative_to(REPO) if target.is_relative_to(REPO) else target
    cmd = f"tools/live.sh 'generic/bootstrap/bootstrap-all.sh {ssh_host or '<ssh-host>'} {rel}'"
    print(f"\nThen run the installer (it stops at each manual step and says what to do):\n  {cmd}", file=out)
    if ssh_host and interactive and not args.no_install and shutil.which("bash"):
        if input("\nRun the installer now? [y/N]: ").strip().lower() == "y":
            return subprocess.run(["bash", "generic/bootstrap/bootstrap-all.sh", ssh_host, str(rel)], cwd=REPO,
                                  check=False).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
