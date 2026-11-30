"""Prowler's AWS findings, reduced to a few checked fields the security bot can rank and quote.

Prowler writes OCSF JSON: a list of findings. This keeps only the failed ones of medium severity or worse and, for each,
a check id, a severity, a service, a region and a resource's short name, every one cut to a short length and a plain
character set. Prowler's free text (`status_detail`, `risk_details`, resource tags) never leaves this module: a
resource name or a tag is written by whoever made the resource, so it is data to quote, never text to pass on whole.
`clean_item` runs again on the reading side, so a posture file that was altered after it was written is cleaned too.
Standard library only; the posture runner, the tool server and the daily job all import this one file.
"""
import datetime as dt
import hashlib
import json
import os
import re

# "Open doors": a new one of these is worth an interrupting message. Everything else that fails waits for the digest.
HIGH_RISK = frozenset({
    "s3_bucket_public_access", "s3_bucket_public_list_acl", "s3_bucket_public_write_acl", "s3_bucket_policy_public_write_access",
    "ec2_securitygroup_allow_ingress_from_internet_to_tcp_port_22", "ec2_securitygroup_allow_ingress_from_internet_to_tcp_port_3389",
    "ec2_securitygroup_allow_ingress_from_internet_to_any_port", "ec2_ebs_public_snapshot", "ec2_ami_public",
    "rds_instance_no_public_access", "rds_snapshots_public_access", "sqs_queues_not_publicly_accessible", "sns_topics_not_publicly_accessible",
    "iam_root_mfa_enabled", "iam_no_root_access_key", "iam_user_mfa_enabled_console_access", "iam_rotate_access_key_90_days",
    "iam_policy_allows_privilege_escalation",
})
KEPT = ("critical", "high", "medium")
SEV = {"critical": 2, "high": 1, "medium": 0}
MAX_FINDINGS = 200_000  # records read; a real account has thousands
MAX_ITEMS = 2000  # findings listed in the result file, criticals aside; a full file is about 1 MB
LEGACY_CAP = 300  # what versions before the grouped digest cut the list to, in silence
MAX_BYTES = 50_000_000
MAX_RESULT = 5_000_000  # the reduced result file the bot reads
MAX_BASELINE_IDS = 20000  # ids are about 50 bytes each, so a full list is about 1 MB; MAX_RESULT holds both
SCHEMA = 2
STALE_HOURS = 48  # the scan is daily; a missed night is not a problem yet
CHECK_RE = re.compile(r"[a-z][a-z0-9_]{2,100}")
TOKEN_RE = re.compile(r"[a-z0-9-]{1,30}")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TEXT_RE = re.compile(r"[^A-Za-z0-9 ._:/@=+(),-]")


def text(value, limit):
    """Plain characters only (letters, digits, space and . _ : / @ = + ( ) , -), cut to `limit`."""
    return TEXT_RE.sub("", str(value))[:limit].strip() if isinstance(value, (str, int)) else ""


def token(value):
    value = str(value or "").lower()
    return value if TOKEN_RE.fullmatch(value) else ""


def short_name(uid):
    """The resource's own name, never its ARN: the ARN carries the account ID."""
    tail = str(uid or "").rsplit(":", 1)[-1].rsplit("/", 1)[-1]
    return text(tail, 60) or "unknown"


def clean_item(item):
    """A checked copy of one posture item, or None when its identity is not usable."""
    if not isinstance(item, dict) or item.get("kind") != "posture":
        return None
    check = item.get("check")
    sev = str(item.get("severity", "")).lower()
    if not isinstance(check, str) or not CHECK_RE.fullmatch(check) or sev not in KEPT:
        return None
    ident = text(item.get("id", ""), 140)
    if not ident.startswith(check + ":"):
        return None
    out = {"repo": "aws", "kind": "posture", "id": ident, "check": check, "severity": sev,
           "title": text(item.get("title", ""), 120), "service": token(item.get("service")), "region": token(item.get("region")),
           "resource": text(item.get("resource", ""), 60) or "unknown", "high_risk": check in HIGH_RISK,
           "baseline": item.get("baseline") is True, "file": ""}
    first = str(item.get("first_seen", ""))
    out["first_seen"] = first if DATE_RE.fullmatch(first) else ""
    return out


def parse(raw):
    """(items, accounts, skipped). Items are failed findings of medium severity or worse, one per check and resource, all of
    them: what the result file can list is decided later by `select`, after the baseline has seen every id."""
    if len(raw) > MAX_BYTES:
        raise ValueError("the Prowler output is larger than expected; it was not read")
    try:
        records = json.loads(raw)
    except ValueError as e:
        raise ValueError("the Prowler output is not valid JSON") from e
    if not isinstance(records, list):
        raise ValueError("the Prowler output is not a list of findings")
    items, accounts, skipped = {}, set(), 0
    for rec in records[:MAX_FINDINGS]:
        try:
            account = str(rec["cloud"]["account"]["uid"])
            if re.fullmatch(r"[0-9]{12}", account):
                accounts.add(account)
            if rec.get("status_code") != "FAIL" or str(rec.get("severity", "")).lower() not in KEPT:
                continue
            check = rec["metadata"]["event_code"]
            res = rec["resources"][0]
            uid = str(res.get("uid", ""))
            item = clean_item({"kind": "posture", "check": check, "severity": rec["severity"],
                               "id": f"{check}:{hashlib.sha256(uid.encode()).hexdigest()[:10]}",
                               "title": rec["finding_info"]["title"], "service": (res.get("group") or {}).get("name"),
                               "region": res.get("region"), "resource": short_name(uid)})
        except (KeyError, IndexError, TypeError, AttributeError):
            skipped += 1
            continue
        if item is None:
            skipped += 1
        else:
            items[item["id"]] = item
    return sorted(items.values(), key=lambda i: (-SEV[i["severity"]], i["id"])), accounts, skipped


def old_cut(previous):
    """The (severity, id) after which an older version's cut dropped findings, or None when `previous` was not cut.
    A result written before SCHEMA held at most LEGACY_CAP items, the first by (severity, id). If it is full, anything
    sorting after its last baseline item was never seen, so it may be old; anything sorting before it was seen and is new."""
    previous = previous or {}
    kept = previous.get("legacy_cut")
    if isinstance(kept, dict) and kept.get("severity") in SEV and isinstance(kept.get("id"), str):
        return kept["severity"], kept["id"]
    items = [i for i in previous.get("items") or [] if isinstance(i, dict)]
    if previous.get("schema") or len(items) < LEGACY_CAP:
        return None
    last = max(((SEV[i["severity"]], i["id"]) for i in items if i.get("baseline") and i.get("severity") in SEV and isinstance(i.get("id"), str)),
               key=lambda k: (-k[0], k[1]), default=None)  # the last in the old order: severity first, then id
    return (KEPT[2 - last[0]], last[1]) if last else None


def carry_forward(items, previous, today, baseline=None, legacy=None):
    """Adds first_seen and baseline. Until a full scan has finished, everything new is a baseline item: it goes in one
    digest and never interrupts, so a first run on an old account is not a flood. After that only a new item is new.
    `legacy` is old_cut(previous): until the first full scan after the cut was removed, an item that sorts after it
    and was never remembered is as likely old as new, so it is baseline too (one digest, no interruption)."""
    previous = previous or {}
    known = {i["id"]: i for i in previous.get("items", []) if isinstance(i, dict)}
    # An id once marked baseline stays baseline, even if a run missed it (an API error, the item cut) and it came back.
    remembered = set(previous.get("baseline_ids") or []) | {k for k, v in known.items() if v.get("baseline")}
    if baseline is None:
        baseline = not previous
    edge = (-SEV[legacy[0]], legacy[1]) if legacy else None
    # A run under this version has read every open-door check with no cut, so for those the old cut only matters in the first run.
    first_view = not (previous or {}).get("schema")
    for item in items:
        before = known.get(item["id"])
        item["first_seen"] = (before or {}).get("first_seen") or today
        unseen_by_old_cut = (bool(edge) and not before and (-SEV[item["severity"]], item["id"]) > edge
                              and (first_view or item["check"] not in HIGH_RISK))
        item["baseline"] = True if item["id"] in remembered else (False if before else baseline or unseen_by_old_cut)
    return items


def select(items):
    """(listed, omitted): what the result file lists and how many findings it does not. Every critical is listed. The rest
    fill MAX_ITEMS in this order: new before baseline, then by severity, then one finding per check in turn, so a check that
    fails on 400 resources takes a turn like any other and cannot crowd the rest out."""
    place, ranked = {}, []
    for i in sorted(items, key=lambda i: i["id"]):
        group = (i["check"], i["severity"])
        place[group] = place.get(group, -1) + 1
        phase = 0 if i["severity"] == "critical" else (1 if not i.get("baseline") else 2)
        ranked.append(((phase, -SEV[i["severity"]], place[group], i["id"]), i))
    ranked.sort(key=lambda r: r[0])
    criticals = sum(r[0][0] == 0 for r in ranked)
    count = max(criticals, MAX_ITEMS)
    listed = sorted((r[1] for r in ranked[:count]), key=lambda i: (-SEV[i["severity"]], i["id"]))
    return listed, [r[1] for r in ranked[count:]]


def baseline_ids(items, previous):
    """(ids, dropped): every id ever marked baseline, taken from every scanned finding and not only those the file lists.
    `dropped` counts ids over MAX_BASELINE_IDS that were not kept; those findings may look new."""
    old = [i for i in (previous or {}).get("baseline_ids") or [] if isinstance(i, str)]
    ids = sorted(set(old) | {i["id"] for i in items if i.get("baseline")})
    return ids[:MAX_BASELINE_IDS], max(0, len(ids) - MAX_BASELINE_IDS)


def read_file(path):
    """(document, problem). Not installed (no folder) is (None, None); an installed scan whose result is missing,
    unreadable or not JSON is a problem the owner is told, never a silent absence."""
    try:
        if os.path.getsize(path) > MAX_RESULT:
            return None, "the AWS posture result is larger than expected; it was not read"
        with open(path, encoding="utf-8") as f:
            return json.load(f), None
    except FileNotFoundError:
        if os.path.isdir(os.path.dirname(path)):
            return None, "the AWS posture scan is installed but has not written a result yet"
        return None, None
    except (OSError, ValueError):
        return None, "the AWS posture result cannot be read, so open doors in AWS are not being checked"


def merge_file(doc, path, now=None):
    """merge_into for the file at `path`, adding a problem line when an installed scan's result cannot be used."""
    posture, problem = read_file(path)
    merge_into(doc, posture, now)
    if problem:
        doc["errors"] = list(doc.get("errors") or []) + [problem]
    return doc


def merge_into(doc, posture, now=None):
    """Adds the checked posture items to the scanner's result document, and says when the posture scan is old or failed.
    `doc` is changed in place. A posture file that is missing or has the wrong shape adds nothing."""
    if not isinstance(posture, dict) or not isinstance(posture.get("items"), list):
        return doc
    clean = [c for c in map(clean_item, posture["items"]) if c]
    doc["items"] = list(doc.get("items", [])) + clean
    doc["repos"] = list(doc.get("repos") or []) + ["aws"]
    errors = [text(e, 200) for e in (posture.get("errors") or [])[:5]]
    omitted = posture.get("omitted")
    if isinstance(omitted, int) and omitted > 0:
        errors.append(f"{omitted} AWS findings are not listed: the result holds {len(clean)} of {len(clean) + omitted}. "
                      "Do not read the lists as the whole account, and do not call it all clear.")
    if posture.get("legacy_cut") or (not posture.get("schema") and len(clean) >= LEGACY_CAP):
        errors.append(f"the AWS posture result was cut at {LEGACY_CAP} findings by an older version, so the account may have more; "
                      "the next full scan shows how many.")
    scanned = str(posture.get("scanned", ""))
    try:
        age = ((now or dt.datetime.now(dt.timezone.utc)) - dt.datetime.fromisoformat(scanned.replace("Z", "+00:00"))).total_seconds() / 3600
    except ValueError:
        age = None
    if age is None:
        errors.append("the AWS posture scan has no valid time; its items may be old")
    elif age > STALE_HOURS:
        errors.append(f"the AWS posture scan is {age / 24:.1f} days old, so open doors in AWS may have been missed")
    doc["errors"] = list(doc.get("errors") or []) + errors
    return doc
