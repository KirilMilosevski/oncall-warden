"""The scanner's data model: what the four tools report, turned into one list of findings that is ranked,
filtered by the owner's ignore list and rendered as a chat summary, a vault note or a coding-task card.

Pure functions, no I/O. Every text that comes from a scanned repo or an advisory is hostile: it is cleaned and
masked on the way in, so nothing downstream has to remember to do it. No model reads any of it.
"""
import hashlib
import os
import re
import sys
import unicodedata

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "hermes_mask.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "lib"))
from hermes_mask import mask  # noqa: E402
import hermes_msg  # noqa: E402

SEVERITIES = ("unknown", "low", "medium", "high", "critical")  # the index is the rank
KIND_ORDER = {"secret": 3, "dependency": 2, "config": 1, "code": 0}  # breaks ties between equal severities
KEY_LEN = 12
PATH_RE = re.compile(r"[A-Za-z0-9_.@+=,~ -]+(/[A-Za-z0-9_.@+=,~ -]+)*")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
CVE_RE = re.compile(r"CVE-[0-9]{4}-[0-9]{4,7}")
# An npm scope is @scope/name, a Maven name is group:artifact.
PACKAGE_RE = re.compile(r"@[A-Za-z0-9][A-Za-z0-9_.-]{0,48}/[A-Za-z0-9][A-Za-z0-9_.-]{0,48}|[A-Za-z0-9][A-Za-z0-9_.@/+:-]{0,99}")
VERSION_RE = re.compile(r"[0-9][A-Za-z0-9.+_~-]{0,39}")
ECOSYSTEMS = ("PyPI", "npm", "Go", "Maven", "crates.io", "RubyGems", "Packagist", "NuGet", "Pub", "Hex")


def clean(text, cap):
    """One line of plain text: control and format characters out, masked, capped."""
    kept = "".join(" " if c in "\n\r\t" else c for c in str(text)
                   if c in "\n\r\t" or unicodedata.category(c)[0] != "C")
    return mask(" ".join(kept.split()))[:cap]


def safe(pattern, text, cap):
    """The text if it is a plain path, id, package or version, else an empty string."""
    text = str(text)
    return text if len(text) <= cap and pattern.fullmatch(text) and ".." not in text.split("/") else ""


def severity_from_score(score):
    """OSV groups carry a CVSS score as text."""
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "unknown"
    return "critical" if value >= 9 else "high" if value >= 7 else "medium" if value >= 4 else "low" if value > 0 else "unknown"


def version_key(version):
    """Numeric parts of a version for ordering, or None when it is not a plain dotted number."""
    parts = re.split(r"[.]", version)
    return tuple(int(p) for p in parts) if parts and all(p.isdigit() for p in parts) else None


def lowest_fix(versions, current):
    """The lowest fixed version above `current`, or "" when none can be compared."""
    here = version_key(current)
    options = sorted((k, v) for v in versions if (k := version_key(v)) and (here is None or k > here))
    return options[0][1] if options else ""


def finding(repo, tool, kind, severity, rule, file, line, title, **extra):
    """One finding. `key` is stable between scans, so the ignore list can name it. A line number is part of it
    for code, config and secrets, so a moved finding is raised again rather than hidden."""
    out = {"repo": repo, "tool": tool, "kind": kind, "severity": severity if severity in SEVERITIES else "unknown",
           "rule": safe(ID_RE, rule, 80) or "unknown", "file": safe(PATH_RE, file, 200),
           "line": line if isinstance(line, int) and 0 <= line < 10**7 else 0, "title": clean(title, 160),
           "package": "", "version": "", "ecosystem": "", "fixed": "", "cves": []}
    out.update(extra)
    place = "" if kind == "dependency" else f"{out['file']}:{out['line']}"
    raw = "|".join((repo, kind, out["rule"], out["file"], place, out["package"], out["version"]))
    out["key"] = hashlib.sha256(raw.encode()).hexdigest()[:KEY_LEN]
    return out


def package_id(item):
    return hashlib.sha256("|".join((item["repo"], item["ecosystem"], item["package"], item["version"], item["file"])).encode()).hexdigest()[:8]


# Parsers: the tools' JSON, as the tools wrote it.

def parse_osv(doc, repo, root, dropped=None):
    """`dropped` collects what could not be read (a name or version that fails its pattern, an unknown ecosystem),
    so the caller can say so: a finding that vanishes quietly makes a repo look clean."""
    out = []
    dropped = [] if dropped is None else dropped
    for result in doc.get("results") or []:
        path = (result.get("source") or {}).get("path", "")
        file = os.path.relpath(path, root) if path.startswith(root) else ""
        for pkg in result.get("packages") or []:
            info = pkg.get("package") or {}
            name, version = safe(PACKAGE_RE, info.get("name", ""), 100), safe(VERSION_RE, info.get("version", ""), 40)
            ecosystem = info.get("ecosystem", "")
            if not name or not version or ecosystem not in ECOSYSTEMS:
                if pkg.get("groups"):
                    dropped.append(f"{ecosystem or '?'} package not readable")
                continue
            vulns = {v.get("id"): v for v in pkg.get("vulnerabilities") or []}
            for group in pkg.get("groups") or []:
                ids = [i for i in group.get("ids") or [] if safe(ID_RE, i, 80)]
                members = [vulns[i] for i in ids if i in vulns]
                if not ids or not members:
                    dropped.append("an advisory group not readable")
                    continue
                primary = next((i for i in ids if i.startswith("GHSA-")), ids[0])
                shown = next((v for v in members if v["id"] == primary), members[0])
                fixes = [e["fixed"] for v in members for a in v.get("affected") or []
                         if (a.get("package") or {}).get("name", "").lower() == name.lower()
                         for r in a.get("ranges") or [] if r.get("type") == "ECOSYSTEM"
                         for e in r.get("events") or [] if isinstance(e.get("fixed"), str)]
                title = shown.get("summary") or (shown.get("details") or "").split("\n", 1)[0] or primary
                cves = sorted({a for v in members for a in [v["id"], *(v.get("aliases") or [])] if isinstance(a, str) and CVE_RE.fullmatch(a)})[:10]
                out.append(finding(repo, "osv-scanner", "dependency", severity_from_score(group.get("max_severity")),
                                   primary, file, 0, title, package=name, version=version, ecosystem=ecosystem,
                                   fixed=lowest_fix([f for f in fixes if safe(VERSION_RE, f, 40)], version), cves=cves))
    return out


def parse_trivy(doc, repo):
    out = []
    for result in doc.get("Results") or []:
        for m in result.get("Misconfigurations") or []:
            if m.get("Status", "FAIL") != "FAIL":
                continue
            line = ((m.get("CauseMetadata") or {}).get("StartLine"))
            out.append(finding(repo, "trivy", "config", str(m.get("Severity", "")).lower(), m.get("ID", ""),
                               result.get("Target", ""), line, m.get("Title") or m.get("Message", "")))
    return out


def parse_gitleaks(report, repo):
    """The secret itself is never read: the tool is run with --redact, and only the rule and place are kept."""
    return [finding(repo, "gitleaks", "secret", "critical", r.get("RuleID", ""), r.get("File", ""), r.get("StartLine"),
                    r.get("Description") or "possible exposed secret") for r in report or []]


def parse_semgrep(doc, repo):
    levels = {"ERROR": "high", "WARNING": "medium", "INFO": "low"}
    out = []
    for r in doc.get("results") or []:
        extra = r.get("extra") or {}
        out.append(finding(repo, "semgrep", "code", levels.get(extra.get("severity"), "unknown"),
                           str(r.get("check_id", "")).rsplit(".", 1)[-1], r.get("path", ""),
                           (r.get("start") or {}).get("line"), extra.get("message", "")))
    return out


# One ranked list

def unify(findings):
    """Duplicates out (the same key from two tools or two paths), then most severe first."""
    seen = {f["key"]: f for f in findings}
    return sorted(seen.values(), key=lambda f: (-SEVERITIES.index(f["severity"]), -KIND_ORDER[f["kind"]],
                                                f["repo"], f["file"], f["line"], f["rule"], f["package"]))


def parse_ignore(text, today=None):
    """(entries, problems). A line is `<repo> <key> [until=YYYY-MM-DD] <reason>`; a line without a reason is a
    problem and is not used, because an accepted finding needs a written reason. A line whose date has passed is
    a problem too, and the finding is back: an accepted risk is a decision for a time, not for ever."""
    entries, problems = {}, []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 3 or not re.fullmatch(r"[0-9a-f]{%d}" % KEY_LEN, parts[1]):
            problems.append(f"ignore list line {n} needs: <repo> <{KEY_LEN}-character id> <reason>")
        else:
            reason = parts[2]
            until = re.match(r"until=(\d{4}-\d{2}-\d{2})\s+(.+)", reason)
            if until:
                reason = until.group(2)
                if today and until.group(1) < today:
                    problems.append(f"ignore list line {n} expired on {until.group(1)}: its finding is back")
                    continue
            entries[(parts[0], parts[1])] = reason
    return entries, problems


def apply_ignore(findings, entries):
    """(kept, ignored count, unused entries): an entry no finding matches any more is reported, so the list does
    not collect lines nobody remembers."""
    used = {(f["repo"], f["key"]) for f in findings} & set(entries)
    kept = [f for f in findings if (f["repo"], f["key"]) not in entries]
    return kept, len(findings) - len(kept), sorted(set(entries) - used)


def items(findings):
    """What a person acts on: a dependency's advisories are one item (one upgrade), anything else is its own."""
    out, packages = [], {}
    for f in findings:
        if f["kind"] != "dependency":
            out.append({**f, "advisories": 0, "id": f["key"][:8]})
            continue
        token = package_id(f)
        if token not in packages:
            packages[token] = {**f, "advisories": 0, "id": token, "fixes": [], "unfixed": 0, "rules": [], "cves": []}
            out.append(packages[token])
        item = packages[token]
        item["advisories"] += 1
        item["rules"].append(f["rule"])
        item["cves"] = sorted(set(item["cves"]) | set(f.get("cves") or []))[:20]
        item["fixes"].append(f["fixed"]) if f["fixed"] else None
        item["unfixed"] += not f["fixed"]
        if SEVERITIES.index(f["severity"]) > SEVERITIES.index(item["severity"]):
            item["severity"] = f["severity"]
    for item in out:
        if item["kind"] == "dependency":
            keys = [(version_key(v), v) for v in item["fixes"] if version_key(v)]
            item["target"] = max(keys)[1] if keys else ""
    return out


def item_line(item):
    if item["kind"] == "dependency":
        fix = f"upgrade to {item['target']}" if item["target"] else "no fixed version known"
        more = f", {item['unfixed']} with no fix" if item["unfixed"] and item["target"] else ""
        return (f"{item['severity'].upper()} dependency {item['repo']}: {item['package']} {item['version']} in "
                f"{item['file'] or '?'}, {item['advisories']} advisories, {fix}{more} [{item['id']}]")
    where = f"{item['file']}:{item['line']}" if item["line"] else item["file"] or "?"
    word = "secret" if item["kind"] == "secret" else item["kind"]
    return f"{item['severity'].upper()} {word} {item['repo']}: {where} {item['rule']} [{item['id']}]"


def counts(entries):
    return {s: sum(e["severity"] == s for e in entries) for s in reversed(SEVERITIES)}


def count_text(entries):
    c = counts(entries)
    return ", ".join(f"{c[s]} {s}" for s in c if c[s]) or "none"


def summary(day, repos, entries, ignored, unused, problems, errors, cap=3500):
    """The weekly message for the owner's chat (docs/design/message-format.md). `entries` are items();
    `errors` are tools that failed. A list report: the shared two-line head, then every item that fits."""
    trouble = errors + problems
    worst = max((SEVERITIES.index(e["severity"]) for e in entries), default=-1)
    kind = "act" if worst >= SEVERITIES.index("critical") else "warn" if entries or trouble else "ok"
    todo = "Work down the list, worst first" if entries else "Look at the problem below" if trouble else None
    what = f"Security scan {day}: {len(entries)} items ({count_text(entries)})"
    where = f"{len(repos)} repos, {ignored} ignored"
    lines = list(hermes_msg.compose(kind, what, where, todo).visible)
    lines += [f"PROBLEM: {e}" for e in trouble]
    for n, item in enumerate(entries, 1):
        line = f"{n}. {item_line(item)}"
        if sum(len(x) + 1 for x in lines) + len(line) > cap - 400:
            lines.append(f"... and {len(entries) - n + 1} more, in the scanner's results.")
            break
        lines.append(line)
    if unused:
        lines.append(f"{len(unused)} ignore entries match nothing now; remove them.")
    tips = []
    if any(e["kind"] == "dependency" and e["target"] for e in entries):
        tips.append("send /scan <repo> to the coder bot for an upgrade card")
    if entries:
        tips.append("accept a finding with hermes-scanner-ignore <repo> <id> <reason> on the server")
    lines.append(("To act: " + "; ".join(tips) + ". " if tips else "") + "Scanned by script, no model.")
    return "\n".join(lines)[:cap]


def note(day, repos, entries, ignored, cap=3000):
    """The vault note. Words are kept to a short fixed set, so the note gate's rules (which hold back links,
    commands and credential words) pass it without a tap: counts, kinds, package names and advisory ids only."""
    kinds = {"secret": "leak", "dependency": "dependency", "config": "config", "code": "code"}
    lines = ["Source: scanner", f"Security scan {day} of {len(repos)} repos: {count_text(entries)}. {ignored} accepted."]
    for item in entries:
        if item["kind"] == "dependency":
            fix = f"fix {item['target']}" if item["target"] else "no fix known"
            # A package name or version the note gate would hold back (a Go path looks like a link, a four-part
            # version like an address) is not quoted: the note says what, not which.
            name = item["package"] if re.fullmatch(r"[A-Za-z0-9_-]{1,60}", item["package"]) else "a package"
            ver = item["version"] if re.fullmatch(r"[0-9]+(\.[0-9]+){0,2}", item["version"]) else "a version"
            fix = fix if re.fullmatch(r"fix [0-9]+(\.[0-9]+){0,2}|no fix known", fix) else "fix known"
            lines.append(f"- {item['severity']} {item['repo']} {name} {ver}: "
                         f"{item['advisories']} advisories, {fix}")
        else:
            # Only a check's id is quoted, never a rule's name: a name such as eval or api-key is a word the note
            # gate holds back.
            rule = f" {item['rule']}" if item["kind"] == "config" else ""
            lines.append(f"- {item['severity']} {item['repo']} {kinds[item['kind']]}{rule}")
    text = "\n".join(lines)
    return text if len(text.encode()) <= cap else text.encode()[:cap].decode("utf-8", "ignore").rsplit("\n", 1)[0]


def card_task(item):
    """The coding task for one dependency item, built only from validated fields, never from advisory text."""
    base = (f"Upgrade the {item['ecosystem']} package {item['package']} from {item['version']} to "
            f"{item['target']} in {item['file']}. It has {item['advisories']} known security advisories "
            f"({', '.join(item['rules'][:5])}). Change only what the upgrade needs, keep the repo's own style, "
            "and make sure the tests pass.")
    return base
