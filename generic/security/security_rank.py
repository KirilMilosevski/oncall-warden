"""What the security bot is allowed to interrupt the owner with, decided by rules and not by a model.

Pure functions over the scanner's enriched items (scan.py writes them with the KEV and EPSS data attached).
`tier` says how loud an item may be, `plan` applies "announce once" and the daily cap on interruptions, and
`facts` prints the plan as plain lines that a model only has to word. Standard library only.
"""
import datetime as dt
import hashlib

RANK = {"vault": 0, "digest": 1, "immediate": 2}
SEVERITIES = ("unknown", "low", "medium", "high", "critical")
CAP_PER_DAY = 2
# A pin that only a test, example or sample folder uses does not reach production. A top-level docs folder is
# the same; a docs site deeper in the tree (apps/docs) is deployed, so it counts. vendor/ and node_modules/ are
# shipped code and are never listed here.
UNUSED_DIRS = {"examples", "example", "samples", "sample", "test", "tests", "testdata", "fixtures"}
UNUSED_TOP = {"docs", "doc"}
MAX_LINES = 12
MAX_FACTS_CHARS = 3000  # the model words these into a message; Telegram refuses one over 4,096 UTF-16 units
KEEP_DAYS = 14  # an item a scan did not list (a repo whose scan failed) is remembered this long


def is_used(item):
    """Whether the item's file could reach production. A path in a docs, example or test folder cannot."""
    folders = [part.lower() for part in (item.get("file") or "").split("/")[:-1]]
    return not (any(part in UNUSED_DIRS for part in folders) or (folders and folders[0] in UNUSED_TOP))


def severity_at_least(item, level):
    return SEVERITIES.index(item.get("severity", "unknown")) >= SEVERITIES.index(level)


def tier(item):
    """immediate (a message now), digest (the next digest) or vault (a note only), first match wins:
    a secret in git; known exploited in the wild; a likely-exploited severe flaw on an internet-facing repo; a
    critical or likely-exploited flaw; a high-severity config or code finding."""
    if item.get("kind") == "secret":
        return "immediate"
    if item.get("kind") == "dependency":
        if not is_used(item):
            return "vault"
        epss = item.get("epss") or 0
        if item.get("kev"):
            return "immediate"
        if epss >= 0.5 and severity_at_least(item, "high") and item.get("exposure") == "internet":
            return "immediate"
        if severity_at_least(item, "critical") or epss >= 0.3:
            return "digest"
        return "vault"
    if item.get("kind") == "posture":
        if item.get("baseline"):  # found by the first AWS scan: one digest, never an interruption
            return "digest" if severity_at_least(item, "high") else "vault"
        if item.get("high_risk") and severity_at_least(item, "high"):
            return "immediate"
        return "digest" if severity_at_least(item, "high") else "vault"
    return "digest" if severity_at_least(item, "high") else "vault"


def item_id(item):
    """What makes it the same problem tomorrow: the item's own id and, for a dependency, its CVEs."""
    return hashlib.sha256(f"{item['repo']}|{item['id']}|{','.join(item.get('cves') or [])}".encode()).hexdigest()[:12]


def plan(items, state, today, digest_day=False, cap=CAP_PER_DAY):
    """(immediate, digest, held, new_state). An item is announced when it is new or its tier went up. At most `cap`
    immediate messages go out a day; the rest wait, never dropped: on a digest day they join the digest (`held`),
    on any other day they stay unannounced and are tried again tomorrow. Digest-tier items are announced only on a
    digest day, so a day that sends no digest does not use them up."""
    seen = state.get("seen", {})
    used = state.get("sent", {}).get(today, 0)
    immediate, digest, held, now_seen = [], [], [], {}
    ordered = sorted(items, key=lambda i: (-RANK[tier(i)], -(i.get("epss") or 0),
                                           -SEVERITIES.index(i.get("severity", "unknown")), item_id(i)))
    for item in ordered:
        key, level = item_id(item), tier(item)
        prev = seen.get(key)
        entry = now_seen[key] = {"announced": prev["announced"] if prev else "vault", "first": prev["first"] if prev else today,
                                 "last": today}
        if level == "vault" or RANK[level] <= RANK[entry["announced"]]:
            continue
        if level == "immediate" and used + len(immediate) < cap:
            immediate.append(item)
            entry["announced"] = "immediate"
        elif digest_day:
            (held if level == "immediate" else digest).append(item)
            entry["announced"] = "immediate" if level == "immediate" else "digest"
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for key, entry in seen.items():
        if key not in now_seen and entry.get("last", entry.get("first", today)) >= cutoff:
            now_seen[key] = entry  # not in this scan, so not fixed for sure: remembered, never announced twice
    return immediate, digest, held, {"seen": now_seen, "sent": {today: used + len(immediate)}}


def line(item):
    g = item.get
    where = g("file") or "?"
    if g("kind") == "dependency":
        bits = [f"dependency {g('repo')}: {g('package', '?')} {g('version', '?')} in {where}",
                f"{g('severity', 'unknown')} severity, {g('advisories', 0)} advisories"]
        if g("kev"):
            bits.append(f"KNOWN EXPLOITED ({', '.join(g('kev_cves') or [])})")
        if g("epss") is not None:
            bits.append(f"EPSS {g('epss')}")
        bits.append(f"fix: upgrade to {g('target')}" if g("target") else "no fixed version known")
        bits.append(f"repo is {g('exposure', 'internal')}")
    elif g("kind") == "posture":
        bits = [f"AWS {g('service') or 'account'} {g('resource')} ({g('region') or 'global'}): {g('title') or g('check')}",
                f"{g('severity', 'unknown')} severity, check {g('check')}"]
        if g("high_risk"):
            bits.append("an open door")
        if g("first_seen"):
            bits.append(f"first seen {g('first_seen')}")
        bits.append("the owner fixes it in AWS; this bot cannot change AWS")
    else:
        place = f"{where}:{g('line')}" if g("line") else where
        bits = [f"{'secret' if g('kind') == 'secret' else g('kind')} {g('repo')}: {place}",
                f"{g('severity', 'unknown')} severity, rule {g('rule', '?')}"]
    return "; ".join(bits) + f" [id {g('id')}]"


def grouped(items):
    """Lines for a digest: AWS findings of one check collapse into one line with a count and a few resource names,
    so a check that fails on many resources takes one of the MAX_LINES slots, not all of them. Every other
    item keeps its own line. Order follows the first item of each group."""
    groups, order = {}, []
    for item in items:
        key = (("posture", item.get("check"), item.get("severity")) if item.get("kind") == "posture" and item.get("check")
               else ("single", id(item)))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    out = []
    for key in order:
        members = groups[key]
        if len(members) == 1:
            out.append(line(members[0]))
            continue
        first = members[0]
        bits = [f"AWS {first.get('service') or 'account'}: {len(members)} findings of one check ({first.get('region') or 'global'}): "
                f"{first.get('title') or first.get('check')}", f"{first.get('severity', 'unknown')} severity, check {first.get('check')}"]
        names = sorted({str(m.get("resource")) for m in members if not str(m.get("resource")).isdigit()})  # a bare number says nothing
        if names:
            bits.append("for example " + ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else ""))
        if any(m.get("high_risk") for m in members):
            bits.append("an open door")
        out.append("; ".join(bits))
    return out


def facts(immediate, digest, held, problems=(), mode="immediate"):
    """The text a model words: only lines the rules produced, cut to what one Telegram message can carry.
    Empty when there is nothing to say."""
    out = [f"PROBLEM: {p}" for p in problems]
    if mode == "immediate":
        out += [f"NOW {n}: {line(i)}" for n, i in enumerate(immediate, 1)]
        if immediate:
            out.append("The owner can send /scan <repo> to the coder bot to get a fix card for a dependency. "
                       "Nothing is fixed until the owner approves it.")
    else:
        held_lines, digest_lines = grouped(held), grouped(digest)
        out += [f"HELD BACK (qualified for an immediate message, over the daily cap) {n}: {t}" for n, t in enumerate(held_lines[:MAX_LINES], 1)]
        out += [f"DIGEST {n}: {t}" for n, t in enumerate(digest_lines[:MAX_LINES], 1)]
        if len(digest_lines) > MAX_LINES:
            out.append(f"{len(digest_lines) - MAX_LINES} more digest lines are in the vault note and in the last scan summary.")
    text = "\n".join(out)
    return text if len(text) <= MAX_FACTS_CHARS else text[:MAX_FACTS_CHARS] + "\n[facts cut; the rest is in the last scan summary]"
