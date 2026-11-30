"""Turns the scanner's results file into coding-task cards.

The file is written by another Linux user, and the text in it came from scanned repos and advisory databases, so
nothing in it is used as written. Each field is checked against a plain pattern, the fix is worked out again
here from the advisories' fixed versions, and the task text is built here. A card only ever asks to upgrade
one named package to a version the file names, and the owner still taps Approve. The scanner has no way to
start a job: this runs when the owner sends /scan.
"""
import json
import re
from datetime import datetime, timezone

MAX_BYTES = 1_000_000
STALE_SECONDS = 14 * 86400
MAX_CARDS = 3
SEVERITY = {"unknown": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
ECOSYSTEMS = {"PyPI", "npm", "Go", "Maven", "crates.io", "RubyGems", "Packagist", "NuGet", "Pub", "Hex"}
PACKAGE_RE = re.compile(r"@[A-Za-z0-9][A-Za-z0-9_.-]{0,48}/[A-Za-z0-9][A-Za-z0-9_.-]{0,48}|[A-Za-z0-9][A-Za-z0-9_.@/+:-]{0,99}")
VERSION_RE = re.compile(r"[0-9]+(\.[0-9]+){0,5}")  # plain dotted numbers only: no range or tag can ride in
PATH_RE = re.compile(r"[A-Za-z0-9_.@+=,~-]+(/[A-Za-z0-9_.@+=,~-]+)*")
ADVISORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")


def load(path, now):
    """(document, problem). A missing, big, unreadable or old file is a problem the owner is told about."""
    try:
        if path.stat().st_size > MAX_BYTES:
            return None, "the results file is too big to read"
        doc = json.loads(path.read_text())
        scanned = datetime.strptime(doc["scanned"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except FileNotFoundError:
        return None, "there is no scan result for this repo yet"
    except (OSError, ValueError, KeyError, TypeError):
        return None, "the results file cannot be read"
    if now - scanned.timestamp() > STALE_SECONDS:
        return None, f"the last scan is from {scanned:%Y-%m-%d}, over two weeks old"
    if not isinstance(doc.get("findings"), list):
        return None, "the results file cannot be read"
    return doc, ""


def version_key(version):
    return tuple(int(p) for p in version.split("."))


def dependency_items(doc):
    """One item per package version, most severe first, each with the one version that clears every advisory the
    scan knows a fix for. Entries that fail a check are dropped, not repaired."""
    packages = {}
    for f in doc["findings"]:
        if not isinstance(f, dict) or f.get("kind") != "dependency":
            continue
        fixed, version = f.get("fixed", ""), f.get("version", "")
        ok = (f.get("ecosystem") in ECOSYSTEMS and isinstance(f.get("package"), str) and PACKAGE_RE.fullmatch(f["package"])
              and isinstance(version, str) and VERSION_RE.fullmatch(version) and isinstance(f.get("file"), str)
              and PATH_RE.fullmatch(f["file"]) and ".." not in f["file"].split("/")
              and isinstance(f.get("rule"), str) and ADVISORY_RE.fullmatch(f["rule"]) and f.get("severity") in SEVERITY
              and isinstance(fixed, str) and (fixed == "" or VERSION_RE.fullmatch(fixed)))
        if not ok:
            continue
        key = (f["ecosystem"], f["package"], version, f["file"])
        item = packages.setdefault(key, {"ecosystem": key[0], "package": key[1], "version": version, "file": key[3],
                                         "severity": "unknown", "advisories": [], "fixes": []})
        item["advisories"].append(f["rule"])
        item["fixes"].append(fixed) if fixed else None
        if SEVERITY[f["severity"]] > SEVERITY[item["severity"]]:
            item["severity"] = f["severity"]
    out = []
    for item in packages.values():
        fixes = [v for v in item["fixes"] if version_key(v) > version_key(item["version"])]
        if fixes:
            item["target"] = max(fixes, key=version_key)
            item["key"] = f"{item['ecosystem']}:{item['package']}:{item['version']}->{item['target']}"
            out.append(item)
    return sorted(out, key=lambda i: (-SEVERITY[i["severity"]], i["package"], i["file"]))


def task(item):
    """The task the coder gets. Only checked fields, plain words."""
    ids = ", ".join(sorted(set(item["advisories"]))[:5])
    return (f"Upgrade the {item['ecosystem']} package {item['package']} from {item['version']} to {item['target']} in "
            f"{item['file']}. The security scan lists {len(item['advisories'])} known advisories for the old "
            f"version ({ids}). Change only what the upgrade needs, keep the repo's own style, and make sure the "
            "tests pass.")
