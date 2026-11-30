#!/usr/bin/env python3
"""The weekly security scan, run by the `scanner` user. No model runs here, and the scanner holds no token.

  scan.py refresh   downloads the vulnerability databases (the refresh unit opens the network for this and
                    nothing else)
  scan.py run       scans every repo's mirror offline with OSV-Scanner, Trivy, gitleaks and Semgrep, then writes
                    the ranked results for the chief's chat, the coder gate and the vault
  scan.py ignore <repo> <id> <reason...>   accepts a finding, with a reason (run as root)

The scanner reads mirrors and writes files. It cannot start a coding job: the coder gate reads the results only
when the owner sends /scan. Settings come from the environment (/etc/hermes-scanner/scanner.env).
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import scan_feeds as ff  # noqa: E402
import scan_findings as sf  # noqa: E402

MAX_OUT = 64 * 1024 * 1024
TOOL_SECONDS = 900
DB_MAX_DAYS = 3
IGNORE_DAYS = 90  # how long an accepted finding stays accepted
MAIN_RECORD = "hermes-main.json"  # in each mirror, written by the coder gate (gate.py): its last fetch of main
MAIN_RECORD_BYTES = 4096
MAIN_MAX_HOURS = 3  # the gate fetches every hour


def settings(env):
    get = lambda name, default="": env.get(name, default).strip()
    repos = [r for r in get("SCAN_REPOS").split(",") if r]
    if not repos or not all(sf.safe(sf.PATH_RE, r, 80) and "/" not in r for r in repos):
        raise SystemExit("scanner: SCAN_REPOS must list the repos' short names, comma-separated")
    return {"repos": repos, "mirrors": Path(get("SCAN_MIRRORS", "/srv/hermes-coder/mirrors")),
            "state": Path(get("SCAN_STATE", "/var/lib/hermes-scanner")),
            "ignore": Path(get("SCAN_IGNORE", "/etc/hermes-scanner/ignore.txt")),
            "inbox": get("SCAN_NOTES_INBOX"), "rules": get("SCAN_RULES", "/usr/local/lib/hermes-scanner/rules.yml"),
            "feeds": get("SCAN_FEEDS", "no") == "yes",  # the security bot's KEV and EPSS feeds
            "internet_repos": [r for r in get("SCAN_INTERNET_REPOS").split(",") if r],
            "daily": get("SCAN_DAILY", "no") == "yes",  # a daily scan writes its vault note on Mondays only
            "bin": Path(get("SCAN_BIN", "/usr/local/bin")), "semgrep": get("SCAN_SEMGREP", "/usr/local/lib/hermes-scanner/venv/bin/semgrep")}


def tool_env(cfg):
    """A small environment: tools get a home in the scanner's state and no telemetry, and git may read the
    mirrors although another user owns them."""
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(cfg["state"] / "home"), "XDG_CACHE_HOME": str(cfg["state"] / "cache"),
            "SEMGREP_SEND_METRICS": "off", "SEMGREP_ENABLE_VERSION_CHECK": "0", "TRIVY_DISABLE_TELEMETRY": "true",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}


def run(argv, cfg, ok=(0,), timeout=TOOL_SECONDS):
    """The tool's stdout, or an error text. Output is capped, and a tool that fails is reported, never read as
    a clean repo."""
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, env=tool_env(cfg), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as error:
        return None, f"{Path(argv[0]).name} could not run ({type(error).__name__})"
    if done.returncode not in ok or len(done.stdout) > MAX_OUT:
        return None, f"{Path(argv[0]).name} failed (exit {done.returncode})"
    return done.stdout, ""


def plain_files_only(member, path):
    """Links, devices and pipes are left out of the tree, so no tool follows a link out of it and a repo that holds
    one is still scanned. A name that leaves the folder is an error: that archive is not trusted at all."""
    return tarfile.data_filter(member, path) if member.isfile() or member.isdir() else None


def extract(mirror, tree, cfg):
    """The mirror's HEAD as plain files. The archive is hostile input."""
    git = subprocess.Popen(["git", "--git-dir", str(mirror), "archive", "--format=tar", "HEAD"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=tool_env(cfg))
    try:
        with tarfile.open(fileobj=git.stdout, mode="r|") as archive:
            archive.extractall(tree, filter=plain_files_only)
    finally:
        git.stdout.close()
        git.wait()
    if git.returncode:
        raise OSError(f"git archive failed ({git.returncode})")


def parsed(out, error, parse, errors):
    if error:
        errors.append(error)
        return []
    try:
        return parse(json.loads(out or b"null"))
    except ValueError:
        errors.append("a tool wrote output that is not JSON")
        return []


def main_problem(mirror, now):
    """Why the mirror's main may not be GitHub's, as a list of at most one text. The scanner has no network, so it
    goes by the coder gate's record. The text names the date of the copy and never its age, so it is the same on
    every run while the cause lasts: the security bot reports a problem again when its text changes."""
    try:
        with open(mirror / MAIN_RECORD, "rb") as handle:
            text = handle.read(MAIN_RECORD_BYTES + 1)
        record = json.loads(text if len(text) <= MAIN_RECORD_BYTES else b"")
        fetched, failed = record["fetched"], record["failed"]
        # A good fetch always has a time. Only a fetch that never worked has none.
        if type(failed) is not bool or not (type(fetched) is int or fetched is None and failed):
            raise ValueError
        day = "" if fetched is None else dt.datetime.fromtimestamp(fetched, dt.timezone.utc).strftime("%Y-%m-%d")
        age = now.timestamp() - (fetched or 0)
        if age < -300:  # a time in the future is no proof of a fresh copy
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return ["no readable record of when main was last fetched from GitHub, so this may be an old copy"]
    if failed:
        return ["main could not be fetched from GitHub; this scan read "
                + (f"the copy from {day}" if day else "a copy of unknown date")]
    if age > MAIN_MAX_HOURS * 3600:
        return [f"main was last fetched from GitHub on {day}, over {MAIN_MAX_HOURS} hours before this scan"]
    return []


def scan_repo(cfg, repo, now):
    """(findings, errors) for one repo, from the four tools. The databases are already on disk."""
    mirror, found = cfg["mirrors"] / f"{repo}.git", []
    errors = main_problem(mirror, now)
    with tempfile.TemporaryDirectory(dir=cfg["state"] / "work") as tree:
        try:
            extract(mirror, tree, cfg)
        except (OSError, tarfile.TarError) as error:
            return [], [f"{repo}: could not read the mirror ({type(error).__name__})"]
        # OSV-Scanner exits 1 when it finds something, and 128 when the repo has nothing it reads.
        # --offline: no network feature at all. (--offline-vulnerabilities alone still asks deps.dev for a lock
        # file's packages, which this unit cannot reach, so the result would differ from a scan with a network.)
        # --config points at an empty file, so a repo's own osv-scanner.toml cannot ignore its own advisories.
        out, err = run([str(cfg["bin"] / "osv-scanner"), "scan", "source", "--offline", "--config", str(cfg["state"] / "empty.toml"),
                        "--verbosity", "error", "--format", "json", "-r", tree], cfg, ok=(0, 1, 128))
        dropped = []
        found += parsed(out, err, lambda d: sf.parse_osv(d or {}, repo, tree, dropped), errors)
        if dropped:
            errors.append(f"{len(dropped)} dependency findings could not be read ({', '.join(sorted(set(dropped)))})")
        out, err = run([str(cfg["bin"] / "trivy"), "fs", "--scanners", "misconfig", "--skip-check-update", "--quiet",
                        "--format", "json", tree], cfg)
        found += parsed(out, err, lambda d: sf.parse_trivy(d or {}, repo), errors)
        out, err = run([cfg["semgrep"], "scan", "--config", cfg["rules"], "--json", "--metrics", "off", "--quiet",
                        "--disable-nosem", "--disable-version-check", "--timeout", "30", tree], cfg)
        found += parsed(out, err, lambda d: sf.parse_semgrep(_relative(d or {}, tree), repo), errors)
    # Secrets live in history as much as in the current files, so gitleaks reads the mirror itself.
    out, err = run([str(cfg["bin"] / "gitleaks"), "git", "--no-banner", "--redact", "--report-format", "json",
                    "--report-path", "-", "--log-level", "error", "--ignore-gitleaks-allow", "--exit-code", "0", str(mirror)], cfg)
    found += parsed(out, err, lambda d: sf.parse_gitleaks(d, repo), errors)
    return found, [f"{repo}: {e}" for e in errors]


def _relative(doc, tree):
    """Semgrep names a path as given on the command line, so it is made relative to the scanned folder."""
    for r in doc.get("results") or []:
        r["path"] = os.path.relpath(r.get("path", ""), tree) if str(r.get("path", "")).startswith(tree) else r.get("path", "")
    return doc


def write_atomic(path, text):
    """Group-readable (the unit's umask is 027), so the ACLs on the results folders let the chief and the gate read
    it, and a half-written file is never seen."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text)
    os.replace(temp, path)


def drop_note(directory, name, text):
    """Puts a finished note into the note gate's inbox in one step: the gate scans that folder every minute, reads
    every file in it and deletes it, so a half-written file would be lost or filed. Two ways, best first:
    1. an unnamed file (O_TMPFILE) given its name last; the scan unit's sandbox refuses this with EXDEV, since the
       inbox is a mount of its own there (found on a drill server);
    2. a file written in a folder of its own inside the inbox (the gate ignores folders) and renamed out, which
       stays inside one mount.
    There is no plain-write fallback: a note that cannot be handed over whole fails the scan, where the unit's
    failure shows, instead of leaving a half-written file for the gate."""
    flag = getattr(os, "O_TMPFILE", None)
    if flag:
        try:
            fd = os.open(directory, flag | os.O_WRONLY, 0o644)
        except OSError:  # the folder's filesystem has no unnamed files
            fd = None
        if fd is not None:
            try:
                os.write(fd, text.encode())
                os.fchmod(fd, 0o644)  # the gate runs as another user and has to read it
                final = os.path.join(directory, name)
                try:
                    os.link(f"/proc/self/fd/{fd}", final, follow_symlinks=True)
                except FileExistsError:
                    os.unlink(final)
                    os.link(f"/proc/self/fd/{fd}", final, follow_symlinks=True)
                return
            except OSError:
                pass  # EXDEV in a unit's sandbox: the next way
            finally:
                os.close(fd)
    stage_write(directory, name, text)


def stage_write(directory, name, text):
    """Writes the note in a folder of its own inside the inbox and renames it out: one mount, one atomic step.
    A folder left by an earlier killed run is reused, and one that cannot be removed afterwards is left empty."""
    stage = os.path.join(directory, ".stage")
    os.makedirs(stage, mode=0o700, exist_ok=True)
    temp = os.path.join(stage, name)
    try:
        with open(temp, "w") as handle:
            handle.write(text)
        os.chmod(temp, 0o644)
        os.replace(temp, os.path.join(directory, name))
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    try:
        os.rmdir(stage)
    except OSError:
        pass  # not empty because of an old leftover: the next run reuses the folder


def db_problem(cfg, now):
    """A scan against old databases looks clean when it is not, so old or missing databases are reported."""
    # The oldest database counts: one ecosystem whose refresh keeps failing must not hide behind another's.
    times = [p.stat().st_mtime for p in (cfg["state"] / "cache").rglob("all.zip")]
    newest = min(times, default=0)
    days = (now.timestamp() - newest) / 86400
    if not newest:
        return ["the vulnerability databases are missing: run the refresh"]
    return [f"the vulnerability databases are {int(days)} days old: the refresh is failing"] if days > DB_MAX_DAYS else []


def head_of(mirror, cfg):
    out, _ = run(["git", "--git-dir", str(mirror), "rev-parse", "HEAD"], cfg, timeout=60)
    return (out or b"").decode().strip()[:40]


def cmd_run(cfg, now):
    day, stamp = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%dT%H:%M:%SZ")
    shared, found, errors = db_problem(cfg, now), [], []
    for repo in cfg["repos"]:
        part, bad = scan_repo(cfg, repo, now)
        found, errors = found + part, errors + bad
    errors = shared + errors
    try:
        entries, problems = sf.parse_ignore(cfg["ignore"].read_text(), today=now.strftime("%Y-%m-%d"))
    except OSError:
        entries, problems = {}, []
    unified = sf.unify(found)
    kept, ignored, unused = sf.apply_ignore(unified, entries)
    results = cfg["state"] / "results"
    for repo in cfg["repos"]:
        mine = [f for f in kept if f["repo"] == repo]
        write_atomic(results / "gate" / f"{repo.lower()}.json", json.dumps({
            "repo": repo, "scanned": stamp, "head": head_of(cfg["mirrors"] / f"{repo}.git", cfg),
            "errors": shared + [e for e in errors if e.startswith(f"{repo}:")], "findings": mine}))
    # The full list, ignored findings too, is what `ignore` looks ids up in. Only the scanner reads it.
    write_atomic(cfg["state"] / "last.json", json.dumps(unified))
    shown = sf.items(kept)
    if cfg["feeds"]:
        kev, epss, feed_problems = ff.load(cfg["state"], now.timestamp())
        errors += feed_problems
        ff.enrich_items(shown, kev, epss, cfg["internet_repos"])
        write_atomic(results / "security" / "items.json", json.dumps({
            "scanned": stamp, "repos": cfg["repos"], "errors": errors, "ignored": ignored, "items": shown}))
    write_atomic(results / "chief" / "summary.txt", sf.summary(day, cfg["repos"], shown, ignored, unused, problems, errors) + "\n")
    write_atomic(results / "chief" / "scanned", stamp + "\n")
    if cfg["inbox"] and shown and Path(cfg["inbox"]).is_dir() and (not cfg["daily"] or now.weekday() == 0):
        drop_note(cfg["inbox"], f"scan-{day}.md", sf.note(day, cfg["repos"], shown, ignored) + "\n")
    print(f"scanned {len(cfg['repos'])} repos: {len(shown)} items, {ignored} ignored, {len(errors)} tool errors")
    return 1 if errors else 0


def cmd_refresh(cfg):
    """Downloads each ecosystem's database that a repo uses. It runs the offline scan's own download flag over
    the same trees, so the cache holds exactly what `run` will look for."""
    errors = 0
    for repo in cfg["repos"]:
        with tempfile.TemporaryDirectory(dir=cfg["state"] / "work") as tree:
            try:
                extract(cfg["mirrors"] / f"{repo}.git", tree, cfg)
            except (OSError, tarfile.TarError):
                errors += 1
                continue
            _, err = run([str(cfg["bin"] / "osv-scanner"), "scan", "source", "--offline-vulnerabilities",
                          "--download-offline-databases", "--verbosity", "error", "--format", "json", "-r", tree],
                         cfg, ok=(0, 1, 128))
            errors += bool(err)
    if cfg["feeds"]:
        feed_errors = ff.fetch(cfg["state"])
        for line in feed_errors:
            print(line, file=sys.stderr)
        errors += len(feed_errors)
    print(f"refreshed databases for {len(cfg['repos'])} repos, {errors} errors")
    return 1 if errors else 0


def cmd_ignore(cfg, repo, ident, reason):
    """Writes ignore entries for what the summary shows as `[ident]`: a finding's id, or for a dependency the
    package's id, which covers the advisories it has now (a new advisory is raised again)."""
    if repo not in cfg["repos"] or not reason.strip() or "\n" in reason:
        raise SystemExit("usage: scan.py ignore <repo> <id> <reason>; the repo must be scanned, the reason one line")
    last = json.loads((cfg["state"] / "last.json").read_text())
    kept = [f for f in last if f["repo"] == repo and ident in (f["key"][:8], sf.package_id(f) if f["kind"] == "dependency" else "")]
    if not kept:
        raise SystemExit(f"no finding {ident} in the last scan of {repo}")
    # The scanner user writes last.json, and root appends these keys to the ignore list: only a key's own shape.
    if not all(re.fullmatch(rf"[0-9a-f]{{{sf.KEY_LEN}}}", str(f["key"])) for f in kept):
        raise SystemExit("the last scan holds a key that is not one: nothing was ignored")
    cfg["ignore"].parent.mkdir(parents=True, exist_ok=True)
    until = (dt.date.today() + dt.timedelta(days=IGNORE_DAYS)).isoformat()
    with open(cfg["ignore"], "a") as out:
        for f in kept:
            out.write(f"{repo} {f['key']} until={until} {sf.clean(reason, 200)}\n")
    print(f"ignoring {len(kept)} finding(s) of {repo}: {sf.clean(reason, 200)}")
    return 0


def prepare(cfg):
    """The tools' private folders, made on first use."""
    for name in ("work", "home", "cache"):
        (cfg["state"] / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    (cfg["state"] / "empty.toml").touch()


def main(argv, env, now=None):
    cfg = settings(env)
    prepare(cfg)
    now = now or dt.datetime.now(dt.timezone.utc)
    if argv[:1] == ["run"]:
        return cmd_run(cfg, now)
    if argv[:1] == ["refresh"]:
        return cmd_refresh(cfg)
    if argv[:1] == ["ignore"] and len(argv) >= 4:
        return cmd_ignore(cfg, argv[1], argv[2], " ".join(argv[3:]))
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], dict(os.environ)))
