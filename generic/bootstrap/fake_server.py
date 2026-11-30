"""A pretend server for the tests: the real setup scripts run on it, and it records which user ran what.

The scripts and their own files are copied to a temporary folder with /home, /srv, /var, /etc, /usr/local and /run
pointed inside it. `ssh` runs the remote command in that folder. `sudo` only switches the recorded user. The tools
that change files, and the tools that run another program, log one line each and then do the work. The bots' own
programs are stand-ins that log who started them. Nothing needs root, and nothing outside the folder changes.

`violations()` lists what the user separation forbids: root, or the sudo user, running a program a bot user owns, or
changing anything inside a folder a bot user owns (a link planted there would be followed with the writer's rights).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

GENERIC = Path(__file__).resolve().parents[1]
PRIVILEGED = ("root", "opsadmin")
# Folders a bot user owns. Making or changing such a folder itself is fine, because its parent is root's.
BOT_TREES = ("home/bots", "home/claude-runner", "srv/hermes-notes", "var/lib/hermes-notes", "var/lib/hermes-scanner",
             "var/lib/hermes-coder", "var/lib/hermes-posture/work", "var/lib/hermes-posture/results",
             "srv/hermes-coder/mirrors", "srv/hermes-coder/jobs", "srv/hermes-coder/outbox")
WRITERS = {"install", "mkdir", "cp", "mv", "rm", "ln", "tee", "chown", "chmod", "chgrp", "setfacl", "tar", "touch", "sed"}
FILLS = {"cp", "mv", "ln", "tar"}  # aimed at a folder, they write inside it
RUNNERS = {"git", "python3"}  # each runs code it finds beside its files (hooks and config, imports)
REAL = ("mkdir", "cp", "mv", "rm", "ln", "tee", "chmod", "touch", "sed")
FAKED = ("apt-get", "apt-config", "useradd", "userdel", "usermod", "groupadd", "passwd", "loginctl", "systemctl",
         "sshd", "visudo", "sysctl", "iptables", "ip6tables", "chattr", "lsattr", "setfacl", "chown", "chgrp",
         "pkaction", "apparmor_parser", "bwrap", "podman", "docker", "runuser", "ssh-keygen", "ss", "nsenter",
         "pgrep", "tailscale", "curl", "jq", "git", "id", "getent", "stat", "sha256sum", "envsubst", "install",
         "tar", "find", "grep", "python3", "rsync", "ssh", "sudo",
         "sshd", "dpkg", "uname")


def moved_paths(root, text):
    """A script's text, or a command, with the server's folders pointed into the fake server."""
    moved = re.sub(r"(?:(?<=:-)|(?<![\w.$}/-]))/(home|srv|var|etc|usr/local|run)(?=[/\s\"':;)}]|$)",
                   lambda m: f"{root}/{m[1]}", text)
    # A script that sets its own PATH still has to find the stand-ins.
    return moved.replace(":/usr/bin:/bin", f":{root}/stubs:/usr/bin:/bin")


class FakeServer:
    def __init__(self, git_is_real=False):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.bin = self.root / "stubs"
        self.log = self.root / "commands.jsonl"
        self.repo = self.root / "repo"
        self.admin_home = self.root / "home/opsadmin"
        self._copy_scripts()
        self._make_stubs()
        self._make_server()
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.admin_home), "FAKE_ROOT": str(self.root),
                    "ACTOR": "opsadmin", "REAL_PATH": os.environ["PATH"], "SUDO_UID": str(os.getuid()),
                    "GIT_IS_REAL": "1" if git_is_real else "", "LANG": os.environ.get("LANG", "C.UTF-8")}

    def close(self):
        # install -d and chmod may have closed folders to their owner; open them again so they can be removed.
        for d, _, _ in os.walk(self.root):
            os.chmod(d, 0o700)
        self._tmp.cleanup()

    def _copy_scripts(self):
        shutil.copytree(GENERIC, self.repo / "generic", ignore=shutil.ignore_patterns("__pycache__", "terraform", ".venv"))
        for f in (self.repo / "generic").rglob("*"):
            if f.is_file() and (f.suffix == ".sh" or f.parent.name == "services"):
                f.write_text(moved_paths(self.root, f.read_text()))
        for f in self.repo.rglob("*"):
            f.chmod(0o755 if f.is_dir() else 0o644)

    def _make_stubs(self):
        self.bin.mkdir()
        for name in set(FAKED) | set(REAL):
            stub = self.bin / name
            stub.write_text(f"#!/bin/sh\nexec {sys.executable} -I -S {Path(__file__).resolve()} {name} \"$@\"\n")
            stub.chmod(0o755)

    def write(self, rel, text="", mode=0o644):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        f.chmod(mode)
        return f

    def program(self, rel, says=""):
        """A program a bot user owns: it logs who ran it."""
        body = (f"#!/bin/sh\nexec {sys.executable} -I -S {Path(__file__).resolve()} bot-program {self.root / rel} \"$@\"\n")
        self.write(rel, body, 0o755)

    def _make_server(self):
        for d in ("run/tailscale", "etc/apt/sources.list.d", "etc/apt/keyrings", "etc/systemd/system", "etc/ssh/sshd_config.d", "etc/apt/apt.conf.d", "etc/sysctl.d", "etc/logrotate.d",
                  "etc/sudoers.d", "etc/apparmor.d", "etc/tmpfiles.d", "usr/local/lib", "usr/local/sbin", "usr/local/bin",
                  "var/log", "var/lib", "srv", "run", "home/opsadmin", "home/claude-runner", "srv/hermes-coder/mirrors",
                  "home/bots/.hermes/plugins/claude-subscription-directsdk-experimental",
                  "home/bots/.hermes/hermes-agent"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        self.program("home/bots/.local/bin/hermes")
        self.program("home/bots/.local/bin/claude")
        self.write("home/bots/.profile", f'PATH="{self.root}/home/bots/.local/bin:$PATH"\n')
        self.write("home/bots/.hermes/config.yaml",
                   "platform_toolsets:\n  cron: [todo]\ncron:\n  model: haiku\nunauthorized_dm_behavior: ignore\n"
                   'a: "Bearer ${AWS_TOOLS_TOKEN}"\nb: "Bearer ${GITHUB_TOOLS_BEARER}"\n'
                   "  webhook:\n    host: 127.0.0.1\n    chat_id: '1'\n    prompt: '{text}'\n")
        self.write("home/bots/.hermes/.env", "TELEGRAM_ALLOWED_USERS=1\nTELEGRAM_BOT_TOKEN=x\n")
        self.write("home/bots/.hermes/profiles/security/config.yaml")
        self.write("home/bots/.hermes/profiles/security/.env", "TELEGRAM_BOT_TOKEN=x\n")
        self.write("home/bots/.claude-bots/.credentials.json", "{}")
        self.write("etc/subuid", "bots:100000:65536\n")
        self.write("etc/os-release", "VERSION_CODENAME=noble\n")
        self.write("etc/hermes-posture/credentials", "aws_access_key_id=x\n")
        for tool, says in (("gitleaks", "8.30.1"), ("osv-scanner", "osv-scanner version: 2.7.1"),
                           ("trivy", "Version: 0.76.2")):
            self.write(f"usr/local/bin/{tool}", f"#!/bin/sh\necho '{says}'\n", 0o755)

    def instance(self, **values):
        base = {"HERMES_USER": "bots", "CLAUDE_BOTS_DIR": f"{self.root}/home/bots/.claude-bots",
                "HERMES_PROVIDER": "claude-subscription-directsdk-experimental", "HERMES_CHAT_MODEL": "sonnet",
                "HERMES_CRON_MODEL": "haiku", "CONTAINER_MEMORY_MB": "512", "CONTAINER_DISK_MB": "1024",
                "TELEGRAM_ALLOWED_USERS": "1", "NOTES_REPO": "o/vault", "AWS_ACCOUNT_ID": "123456789012",
                "AWS_TOOLS_NAME_PREFIX": "dev", "AWS_TOOLS_PORT": "47321", "GITHUB_TOOLS_PORT": "47322",
                "GITHUB_TOOLS_AUTHORS": "o", "GITHUB_TOOLS_REPOS": "o/r", "DIGEST_SCHEDULE": "'0 9 * * *'",
                "DIGEST_TIMEZONE": "UTC", "CODER_REPOS": "o/r", "ENABLE_SCANNER": "yes", "ENABLE_SECURITY": "yes",
                "SECURITY_POSTURE": "yes", "POSTURE_ROLE_ARN": "arn:aws:iam::123456789012:role/posture",
                "INVESTIGATE_ON_TAP": "yes", **values}
        return self.write("repo/instance.env", "".join(f"{k}={v}\n" for k, v in base.items()))

    def run(self, *argv, actor="opsadmin", stdin="", **env):
        """Runs a copied script from the copied repo, as the Mac does, or as `actor` on the server."""
        return subprocess.run([str(a) for a in argv], cwd=self.repo, env={**self.env, "ACTOR": actor, **env},
                              input=stdin, capture_output=True, text=True, timeout=1200)

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def violations(self):
        found = []
        for c in self.commands():
            if c["actor"] not in PRIVILEGED:
                continue
            if c["tool"] == "bot-program":
                found.append(f"{c['actor']} ran a bot user's program: {' '.join(c['args'])}")
            elif c["tool"] in WRITERS | RUNNERS:
                inside = [p for p in self._targets(c) if self._reaches_a_bot_tree(c, p)]
                if inside:
                    found.append(f"{c['actor']} used {c['tool']} inside a bot user's folder: {' '.join(inside)}")
        return found

    def _reaches_a_bot_tree(self, c, path):
        trees = [f"{self.root}/{t}" for t in BOT_TREES]
        if any(path.startswith(f"{t}/") for t in trees):
            return True
        recursive = any(a == "--recursive" or re.match(r"^-[a-zA-Z]*R", a) for a in c["args"])
        if path in trees and (c["tool"] in FILLS or recursive):
            return True
        # An archive unpacked above a bot's folder with no member named can write anywhere below.
        return c["tool"] == "tar" and not self._members(c["args"]) and any(f"{t}/".startswith(f"{path.rstrip('/')}/") for t in trees)

    @staticmethod
    def _members(args):
        values = {i + 1 for i, a in enumerate(args) if a == "-C" or re.match(r"^-?[a-zA-Z]*f$", a)}
        return [a for i, a in enumerate(args) if i not in values and not a.startswith("-") and not (i == 0 and "x" in a)]

    def _targets(self, c):
        """The paths a command changes or runs from: not the files `install` and `cp` only read."""
        args, base = c["args"], c["cwd"]
        if c["tool"] == "sed" and not any(a.startswith(("-i", "--in-place")) for a in args):
            return []
        if c["tool"] == "tar":
            if not any(re.match(r"^-?[a-zA-Z]*x", a) for a in args[:3]) and "--extract" not in args:
                return []
            if "-O" in args or any(re.match(r"^-[a-zA-Z]*O", a) for a in args):
                return []
            if "-C" in args:
                base = args[args.index("-C") + 1]
            if not self._members(args):
                return [os.path.normpath(base)]
        paths = [os.path.normpath(os.path.join(base, a)) for a in args if not a.startswith("-")]
        if c["tool"] in ("install", "cp") and "-d" not in args:
            return paths[-1:]
        return paths


# --- The stubs -------------------------------------------------------------------------------------------------

def real(name, args):
    path = shutil.which(name, path=os.environ["REAL_PATH"])
    os.execv(path, [name, *args])


def inside(root, p):
    """An absolute path outside the fake server is moved into it, so a test can never write the machine's own."""
    full = os.path.abspath(p)
    return full if full.startswith(root + os.sep) or full.startswith("/dev/") else root + full


def stub_sudo(args):
    user = "root"
    while args and args[0].startswith("-"):
        flag = args.pop(0)
        if flag == "-u":
            user = args.pop(0)
        elif flag == "-g":
            args.pop(0)
        elif flag == "--":
            break
    env = dict(os.environ, ACTOR=user)
    while args and re.match(r"^\w+=", args[0]):
        key, value = args.pop(0).split("=", 1)
        env[key] = value
    if user not in PRIVILEGED:
        home = f"{env['FAKE_ROOT']}/home/{user}"
        env.update(HOME=home, PATH=f"{home}/.local/bin:{env['PATH']}")
        # A bot user cannot write what root installed.
        if args[:2] == ["test", "-w"] and not args[2].startswith(home):
            sys.exit(1)
    if args[:1] == ["test"] or args[:1] == ["true"]:
        sys.exit(subprocess.run(["/bin/sh", "-c", '"$@"', "_", *args], env=env).returncode)
    os.execvpe(args[0], args, env)


def stub_ssh(args):
    actor = "opsadmin"
    while args and args[0].startswith("-"):
        flag = args.pop(0)
        if flag == "-G":
            print("hostname 100.64.0.1")
            return
        if flag == "-o":
            if args.pop(0) == "User=root":
                actor = "root"
    args.pop(0)  # the host
    home = f"{os.environ['FAKE_ROOT']}/home/opsadmin"
    # A script on stdin comes from the copied repo, so its paths are moved already; the command itself is not.
    command = moved_paths(os.environ["FAKE_ROOT"], " ".join(args))
    sys.exit(subprocess.run(["bash", "-c", command], cwd=home, env=dict(os.environ, ACTOR=actor, HOME=home)).returncode)


def stub_install(args):
    # Owners cannot change without root, so only the mode and the content are real.
    root, mode, directory, parents, rest = os.environ["FAKE_ROOT"], 0o755, False, False, []
    while args:
        a = args.pop(0)
        if a == "-m":
            mode = int(args.pop(0), 8)
        elif a in ("-o", "-g"):
            args.pop(0)
        elif a == "-d":
            directory = True
        elif a == "-D":
            parents = True
        else:
            rest.append(a)
    if directory:
        for d in rest:
            d = inside(root, d)
            os.makedirs(d, exist_ok=True)
            os.chmod(d, mode | 0o700)
        return
    *sources, dest = rest
    dest = inside(root, dest)
    if parents:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
    for src in sources:
        target = os.path.join(dest, os.path.basename(src)) if os.path.isdir(dest) else dest
        data = sys.stdin.buffer.read() if src == "/dev/stdin" else Path(src).read_bytes()
        if os.path.exists(target):
            os.chmod(target, 0o600)
        Path(target).write_bytes(data)
        os.chmod(target, mode | 0o600)


def stub_python3(args):
    if args[:2] == ["-m", "venv"]:
        for tool, says in (("python", ""), ("pip", ""), ("semgrep", "1.186.0"), ("prowler", "Prowler 5")):
            f = Path(args[2]) / "bin" / tool
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"#!/bin/sh\necho '{says}'\n")
            f.chmod(0o755)
        return
    os.execv(sys.executable, [sys.executable, *args])


def stub_systemctl(args):
    units = Path(os.environ["FAKE_ROOT"]) / "etc/systemd/system"
    if args[:1] == ["show"] and "Id" in args:
        alias = units / args[-1]
        print(os.path.basename(os.readlink(alias)) if alias.is_symlink() else args[-1])
    elif args[:1] == ["show"] and "MainPID" in args:
        print(0)


def stub_id(args):
    if args == ["-u"]:
        print(0 if os.environ["ACTOR"] == "root" else 1000)
    elif args[:1] == ["-un"]:
        print(os.environ["ACTOR"])
    elif args[:1] == ["-u"]:
        print(1001)
    elif args[:1] in (["-gn"], ["-nG"]):
        print(args[-1])


def stub_stat(args):
    mode = os.stat(args[-1]).st_mode & 0o7777
    print(args[1].replace("%a", f"{mode:o}").replace("%U", "root").replace("%G", "root"))


def stub_sha256sum(args):
    if "-c" in args:
        sys.stdin.read()
        return
    for f in [a for a in args if not a.startswith("-")] or ["-"]:
        data = sys.stdin.buffer.read() if f == "-" else Path(f).read_bytes()
        print(f"{hashlib.sha256(data).hexdigest()}  {f}")


def stub_envsubst(args):
    text = sys.stdin.read()
    for name in re.findall(r"\w+", args[0]):
        text = text.replace("${%s}" % name, os.environ.get(name, ""))
    sys.stdout.write(moved_paths(os.environ["FAKE_ROOT"], text))


def stub_git(args):
    if os.environ.get("GIT_IS_REAL"):
        real("git", args)
    if "ls-remote" in args:
        print(f"{'b' * 40}\trefs/tags/v9")
    elif "rev-parse" in args:
        print("a" * 40)


def stub_curl(args):
    url = next(a for a in args if a.startswith("http"))
    out = args[args.index("-o") + 1] if "-o" in args else args[args.index("-fsSLo") + 1] if "-fsSLo" in args else None
    body = '{"ssh_keys": ["k"], "tag_name": "v9"}' if "api.github.com" in url else ""
    if out:
        Path(inside(os.environ["FAKE_ROOT"], out)).write_text(body)
    else:
        print(body)


def stub_rsync(args):
    source, dest = [a for a in args if not a.startswith("-") and a not in ("__pycache__", "/terraform/")]
    target = Path(os.environ["FAKE_ROOT"]) / "home/opsadmin" / dest.split(":", 1)[1]
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(source, target)


def stub_tar(args):
    root = os.environ["FAKE_ROOT"]
    if os.getcwd() == "/":
        os.chdir(root)
    for i, a in enumerate(args[:-1]):
        if a == "-C" and args[i + 1] == "/":
            args[i + 1] = root
    real("tar", args)


def stub_grep(args):
    if args[:1] == ["-qzE"]:  # one match across lines, which BSD grep does not do
        text = Path(args[2]).read_text() if len(args) > 2 else sys.stdin.read()
        sys.exit(0 if re.search(args[1], text, re.DOTALL) else 1)
    real("grep", args)


def stub_sshd(args):
    if "-T" in args:
        print("permitrootlogin no\npasswordauthentication no\nkbdinteractiveauthentication no")


def stub_find(args):
    if sys.platform == "darwin":  # BSD find spells "any of these bits" +022
        args = ["+" + a[1:] if a == "/022" else a for a in args]
    real("find", args)


def stub_bot_program(program, args):
    if "config" in args and "set" in args:  # Hermes writes its own config; later steps read it back
        profile = args[args.index("-p") + 1] if "-p" in args else "default"
        home = Path(program).parents[2] / ".hermes"
        config = (home if profile == "default" else home / "profiles" / profile) / "config.yaml"
        key, value = args[args.index("set") + 1:][:2]
        with open(config, "a") as f:
            f.write(f"{key}: '{value}'\n")
    elif args[:2] == ["gateway", "install"]:  # the real one writes the system unit
        root = os.environ["FAKE_ROOT"]
        Path(root, "etc/systemd/system/hermes-gateway-0000cafe.service").write_text("[Service]\nUser=bots\n")
    elif "list" in args and "tools" in args:
        print("  ✓ todo")
    elif args[:2] == ["plugins", "list"]:
        print("claude-subscription-directsdk-experimental enabled")
    elif "--version" in args:
        print("9.9.9 (stand-in)")


def main(name, args):
    if name not in ("id", "getent", "stat", "find", "grep", "uname"):
        cwd = os.getcwd() if os.access(".", os.X_OK) else "/"
        with open(f"{os.environ['FAKE_ROOT']}/commands.jsonl", "a") as log:
            log.write(json.dumps({"actor": os.environ["ACTOR"], "tool": name, "args": args, "cwd": cwd}) + "\n")
    if name == "bot-program":
        stub_bot_program(args[0], args[1:])
    elif name in REAL:
        if name == "chmod":
            args = [a if a != "go=" else "go-rwx" for a in args]
        real(name, args)
    elif name == "uname":
        print("x86_64")
    elif name == "dpkg":
        print("arm64")
    elif name == "iptables":
        print("-A PREROUTING -j HERMES-SANDBOX")
    elif name == "getent":
        user = args[-1]
        print(f"{user}:x:1001:1001::{os.environ['FAKE_ROOT']}/home/{user}:/usr/sbin/nologin")
    elif name == "runuser":
        sys.exit(1)  # coder-setup.sh asks whether bots can read the coder's folders
    elif name == "ss":
        print("LISTEN")
    elif name == "lsattr":
        print("-----a-- file")
    elif name == "apt-config":
        print('Unattended-Upgrade::Automatic-Reboot "true";')
    elif name == "jq":
        sys.stdin.read()
        print("v9")
    elif name == "ssh-keygen":
        key = Path(args[args.index("-f") + 1])
        key.write_text("")
        Path(f"{key}.pub").write_text("ssh-ed25519 stand-in\n")
    elif f"stub_{name.replace('-', '_')}" in globals():
        globals()[f"stub_{name.replace('-', '_')}"](args)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
