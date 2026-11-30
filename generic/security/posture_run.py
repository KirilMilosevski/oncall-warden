#!/usr/bin/env python3
"""The AWS posture scan: runs Prowler as the `posture` user, reduces its findings to a few checked fields and writes
one small file the security bot reads (results/posture.json). Run by the hermes-posture-scan unit, which opens the
user's network (443 only) for the run and closes it after.

A daily run checks only the "open door" list (posture_parse.HIGH_RISK); a Sunday run checks everything of medium
severity or worse. The first full scan is a baseline: what it finds goes in one digest and never interrupts. A run that
fails keeps the last good items and says why, so a broken scan shows as an old scan and a problem line, not as an empty
account. Standard library only. `--from-file` replays a saved Prowler OCSF file instead of running Prowler (the drill).
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "posture_parse.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "security"))
import posture_parse as pp  # noqa: E402

STATE = "/var/lib/hermes-posture"
CONFIG = "/etc/hermes-posture"
TIMEOUT = 2400
SUNDAY = 6


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def choose_mode(requested, today):
    return requested if requested in ("daily", "full") else ("full" if today.weekday() == SUNDAY else "daily")


def command(prowler, mode, outdir, regions=()):
    """The Prowler command line. Exit code 3 (findings exist) is not a failure, so -z."""
    cmd = [prowler, "aws", "--profile", "posture", "-M", "json-ocsf", "-o", outdir, "-F", "scan", "-z", "-b"]
    cmd += ["-c", *sorted(pp.HIGH_RISK)] if mode == "daily" else ["--severity", "critical", "high", "medium"]
    if regions:
        cmd += ["-f", *regions]
    return cmd


def environment(state=STATE, config=CONFIG):
    return {"PATH": "/usr/bin:/bin", "HOME": state, "AWS_SHARED_CREDENTIALS_FILE": f"{config}/credentials",
            "AWS_CONFIG_FILE": f"{config}/aws-config", "AWS_PROFILE": "posture", "AWS_EC2_METADATA_DISABLED": "true",
            "PYTHONDONTWRITEBYTECODE": "1"}


def mask(message):
    """Error text may carry an ARN or the account number (AWS puts them in messages): neither reaches the file."""
    return pp.text(re.sub(r"arn:[^\s'\"]+|\b\d{12}\b", "<hidden>", str(message)), 220)


def read_previous(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) and isinstance(doc.get("items"), list) else None
    except (OSError, ValueError):
        return None


def write_atomic(path, doc):
    os.makedirs(os.path.dirname(path), mode=0o750, exist_ok=True)
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(temp, path)


def combine(previous, new_items, mode):
    """A full run replaces everything; a daily run replaces only the open-door checks and keeps the rest of the last full run."""
    if mode == "full" or not previous:
        return new_items
    kept = [i for i in map(pp.clean_item, previous["items"]) if i and i["check"] not in pp.HIGH_RISK]
    return sorted({i["id"]: i for i in kept + new_items}.values(), key=lambda i: i["id"])


def scan(argv, env, now=None, runner=subprocess.run):
    """The new document. Never raises for a scan problem: the problem goes into `errors`."""
    now = now or now_utc()
    args = argparse.ArgumentParser()
    args.add_argument("--mode", default="auto")
    args.add_argument("--from-file")
    args.add_argument("--state", default=STATE)
    opts = args.parse_args(argv)
    out = os.path.join(opts.state, "results", "posture.json")
    previous = read_previous(out)
    mode = choose_mode(opts.mode, now)
    if opts.mode == "auto" and not (previous or {}).get("full_seen"):
        mode = "full"  # until one full scan has finished, every night tries again: a daily run alone never ends the baseline
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    errors = []
    try:
        if opts.from_file:
            with open(opts.from_file, encoding="utf-8") as f:
                raw = f.read(pp.MAX_BYTES + 1)
        else:
            work = os.path.join(opts.state, "work")
            os.makedirs(work, mode=0o700, exist_ok=True)
            for old in glob.glob(os.path.join(work, "*")):  # a killed run leaves its findings (ARNs, account numbers) behind
                shutil.rmtree(old, ignore_errors=True)
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                regions = [r for r in env.get("POSTURE_REGIONS", "").split(",") if pp.TOKEN_RE.fullmatch(r)]
                prowler = os.path.join(os.path.dirname(sys.executable), "prowler")
                done = runner(command(prowler, mode, tmp, regions), env=environment(work, env.get("POSTURE_CONFIG", CONFIG)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=TIMEOUT)
                if done.returncode < 0:  # killed by a signal (the OOM killer sends 9): a half-written file is not a scan
                    raise ValueError(f"Prowler was killed by signal {-done.returncode}, most likely out of memory")
                files = glob.glob(os.path.join(tmp, "*.ocsf.json"))
                if not files:
                    raise ValueError(f"Prowler wrote no findings (exit {done.returncode}): {pp.text(done.stderr or '', 160)}")
                with open(files[0], encoding="utf-8") as f:
                    raw = f.read(pp.MAX_BYTES + 1)
        items, accounts, skipped = pp.parse(raw)
        want = env.get("POSTURE_ACCOUNT_ID", "")
        if accounts and want and accounts != {want}:
            raise ValueError("Prowler scanned an account other than the configured one; the result was discarded")
        if skipped:
            errors.append(f"{skipped} Prowler findings could not be read and were skipped")
    except subprocess.TimeoutExpired:
        errors.append(f"Prowler did not finish in {TIMEOUT // 60} minutes; the last good scan is kept")
        items = None
    except (OSError, ValueError) as e:
        errors.append(mask(f"the AWS posture scan failed: {e}"))
        items = None
    if items is None:  # keep the last good items and say what went wrong
        old = previous or {"scanned": "", "items": []}
        return {**old, "ran": stamp, "errors": errors}
    full_seen = bool((previous or {}).get("full_seen")) or mode == "full"
    baseline = not bool((previous or {}).get("full_seen"))
    cut = pp.old_cut(previous) if baseline is False else None  # the older version's cut, until a full scan has seen past it
    everything = combine(previous, pp.carry_forward(items, previous, now.strftime("%Y-%m-%d"), baseline, cut), mode)
    ids, dropped = pp.baseline_ids(everything, previous)  # from every scanned finding, not only the ones the file lists
    if dropped:
        errors.append(f"the list of known findings is full: {dropped} were not remembered and may look new")
    listed, left_out = pp.select(everything)
    # A daily run does not scan the slow checks, so what the last full run left out of them still counts.
    carried = (previous or {}).get("omitted_slow", 0) if mode == "daily" and isinstance((previous or {}).get("omitted_slow"), int) else 0
    slow = carried + sum(i["check"] not in pp.HIGH_RISK for i in left_out)
    doc = {"scanned": stamp, "ran": stamp, "mode": mode, "full_seen": full_seen, "schema": pp.SCHEMA, "errors": errors, "items": listed,
           "omitted": len(left_out) + carried, "omitted_slow": slow, "baseline_ids": ids}
    if cut and mode != "full":
        doc["legacy_cut"] = {"severity": cut[0], "id": cut[1]}
    return doc


KILLED = {"oom-kill": "ran out of memory and was killed", "signal": "was killed by a signal", "timeout": "timed out",
          "watchdog": "stopped answering", "core-dump": "crashed", "resources": "could not start"}


def record_failure(state, result, now=None):
    """Run after the unit by ExecStopPost. A unit the kernel killed never reached write_atomic, so the file still looks like
    last night's. Add the reason, keep the last good items, and leave `scanned` alone so the age still grows."""
    reason = KILLED.get(result)
    if not reason:
        return None  # a clean run, or a failure posture_run wrote itself (exit code 1)
    path = os.path.join(state, "results", "posture.json")
    doc = read_previous(path) or {"scanned": "", "items": []}
    errors = [e for e in doc.get("errors") or [] if "the AWS posture scan unit" not in str(e)]
    errors.append(f"the AWS posture scan unit {reason}; the last good scan is kept")
    write_atomic(path, {**doc, "ran": (now or now_utc()).strftime("%Y-%m-%dT%H:%M:%SZ"), "errors": errors})
    return doc


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--record-failure" in argv:
        state = next((argv[i + 1] for i, a in enumerate(argv) if a == "--state" and i + 1 < len(argv)), STATE)
        record_failure(state, os.environ.get("SERVICE_RESULT", ""))
        return 0
    doc = scan(argv, os.environ)
    state = next((argv[i + 1] for i, a in enumerate(argv) if a == "--state" and i + 1 < len(argv)), STATE)
    write_atomic(os.path.join(state, "results", "posture.json"), doc)
    print(f"posture scan: {len(doc['items'])} items, {len(doc['errors'])} problems")
    return 0 if not doc["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
