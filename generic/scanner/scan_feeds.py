"""The two public feeds that say which advisories matter: CISA's list of vulnerabilities known to be exploited
(KEV) and FIRST's daily exploit-probability score (EPSS). Both are public and need no key.

`fetch` runs in the refresh unit, the only place the scanner user has a network; `load` and `enrich_items` run in
the scan, offline. A feed that cannot be read or looks wrong is reported and the last good copy stays: a missing
feed makes the ranking fall back to severity, and the scan says so.
"""
import gzip
import zlib
import io
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
EPSS_URL = "https://epss.empiricalsecurity.com/epss_scores-current.csv.gz"
KEV_MIRROR = "https://raw.githubusercontent.com/cisagov/kev-data/main/known_exploited_vulnerabilities.json"  # CISA's own repo
HOSTS = ("www.cisa.gov", "raw.githubusercontent.com", "epss.empiricalsecurity.com")  # what the refresh unit may reach, besides the databases
MAX_KEV_BYTES = 8 * 1024 * 1024
MAX_EPSS_BYTES = 40 * 1024 * 1024  # the file, compressed
MAX_EPSS_ROWS = 2_000_000
MAX_EPSS_TEXT = 80_000_000
MIN_KEV = 100  # the real list has over a thousand; far fewer means a cut-off or wrong file
MIN_EPSS = 10_000
EPSS_KEEP = 0.01  # scores below this are not stored: a missing score reads as "under 1%"
FEED_MAX_DAYS = 3
KEV_SHRINK_KEEP = 0.98
RETRY_TRIES = 3
RETRY_PAUSE = 5  # seconds
CVE_RE = re.compile(r"CVE-[0-9]{4}-[0-9]{4,7}")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """The EPSS host answers `current` with a redirect to today's file on the same host. Anything else (another
    host, plain http) is an error: the network rule would block it anyway, and the check says why."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlparse(newurl)
        if target.scheme != "https" or target.hostname != urllib.parse.urlparse(req.full_url).hostname or target.hostname not in HOSTS:
            raise OSError(f"a feed redirected to {target.scheme}://{target.hostname}, which is not the host that was asked")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


NO_REDIRECT = urllib.request.build_opener(_SameHostRedirect)


def download(url, limit, opener=NO_REDIRECT.open):
    if not url.startswith("https://"):
        raise OSError("feeds are fetched over https only")
    with opener(urllib.request.Request(url, headers={"User-Agent": "hermes-scanner"}), timeout=60) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise OSError(f"the feed is larger than {limit} bytes")
    return data


def download_retry(url, limit, opener):
    """`download`, tried three times: the CISA host answered a drill server with an HTTP error once in four runs
    and with 200 the next time. A feed that is too large or not https is not retried."""
    for attempt in range(RETRY_TRIES):
        try:
            return download(url, limit, opener)
        except (OSError, http.client.HTTPException):  # an HTTP error, a timeout, a reset, a cut-off body
            if attempt == RETRY_TRIES - 1:
                raise
            time.sleep(RETRY_PAUSE)


def download_kev(opener):
    """CISA's site first; its own GitHub copy when the site refuses (a cloud server's address can get a 403 there)."""
    try:
        return download_retry(KEV_URL, MAX_KEV_BYTES, opener), "cisa.gov"
    except (OSError, http.client.HTTPException):
        return download_retry(KEV_MIRROR, MAX_KEV_BYTES, opener), "github.com/cisagov/kev-data"


def parse_kev(data):
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError("the list is not a JSON object")
    out = {}
    for entry in doc.get("vulnerabilities") or []:
        if not isinstance(entry, dict):
            continue
        cve, added = str(entry.get("cveID", "")), str(entry.get("dateAdded", ""))
        if CVE_RE.fullmatch(cve):
            out[cve] = added if DATE_RE.fullmatch(added) else ""
    if len(out) < MIN_KEV:
        raise ValueError(f"only {len(out)} entries; the list has over a thousand")
    return out


def parse_epss(data):
    """(scores of at least EPSS_KEEP, score date). The file is gzip CSV: a comment line with the score date, a
    header, then `cve,epss,percentile` rows."""
    scores, rows, date = {}, 0, ""
    with gzip.open(io.BytesIO(data), "rb") as raw:
        text = raw.read(MAX_EPSS_TEXT + 1)  # a few bytes of gzip can expand to gigabytes; the cap is on what comes out
    if len(text) > MAX_EPSS_TEXT:
        raise ValueError("the scores expand to more text than the feed ever holds")
    for line in text.decode("ascii", "replace").splitlines():
        if line.startswith("#"):
            found = re.search(r"score_date:(\d{4}-\d{2}-\d{2})", line)
            date = found.group(1) if found else date
            continue
        cve, _, rest = line.partition(",")
        if not CVE_RE.fullmatch(cve):
            continue
        rows += 1
        if rows > MAX_EPSS_ROWS:
            raise ValueError("more rows than the feed ever has")
        try:
            value = float(rest.split(",")[0])
        except ValueError:
            continue
        if 0 <= value <= 1 and value >= EPSS_KEEP:
            scores[cve] = round(value, 5)
    if rows < MIN_EPSS:
        raise ValueError(f"only {rows} scored CVEs; the feed has hundreds of thousands")
    return scores, date


def last_kev_count(path):
    try:
        return len(json.loads(path.read_text())["cves"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def write_atomic(path, doc):
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(json.dumps(doc))
    os.replace(temp, path)


def fetch(state, opener=NO_REDIRECT.open, now=None):
    """Downloads both feeds into `state`/feeds. Returns error texts; a feed that fails keeps its old file."""
    errors, stamp = [], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now or time.time()))
    feeds = Path(state) / "feeds"
    try:
        data, source = download_kev(opener)
        cves = parse_kev(data)
        if len(cves) < KEV_SHRINK_KEEP * last_kev_count(feeds / "kev.json"):  # the list only grows: a shorter one is cut off or tampered with
            raise ValueError(f"{len(cves)} entries, fewer than the last copy had")
        write_atomic(feeds / "kev.json", {"fetched": stamp, "source": source, "cves": cves})
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException) as error:
        errors.append(f"the KEV list was not updated ({type(error).__name__} {getattr(error, 'code', '')} {str(error)[:80]})".replace("  ", " "))
    try:
        scores, date = parse_epss(download_retry(EPSS_URL, MAX_EPSS_BYTES, opener))
        write_atomic(feeds / "epss.json", {"fetched": stamp, "date": date, "scores": scores})
    except (OSError, ValueError, EOFError, zlib.error, http.client.HTTPException) as error:
        errors.append(f"the EPSS scores were not updated ({type(error).__name__} {getattr(error, 'code', '')} {str(error)[:80]})".replace("  ", " "))
    return errors


def load(state, now=None):
    """(kev {cve: date added}, epss {cve: score}, problems). A feed missing or older than FEED_MAX_DAYS is a
    problem, and the ranking then uses severity alone for what that feed would have said."""
    now, kev, epss, problems = now or time.time(), {}, {}, []
    for name, key, target in (("KEV list", "cves", kev), ("EPSS scores", "scores", epss)):
        path = Path(state) / "feeds" / ("kev.json" if name == "KEV list" else "epss.json")
        try:
            doc = json.loads(path.read_text())
            target.update(doc[key])
            age = (now - path.stat().st_mtime) / 86400
        except (OSError, ValueError, KeyError):
            problems.append(f"the {name} is missing: run the refresh")
            continue
        if age > FEED_MAX_DAYS:
            problems.append(f"the {name} is {int(age)} days old: the refresh is failing")
    return kev, epss, problems


def enrich_items(items, kev, epss, internet_repos=()):
    """Adds what the feeds know to each dependency item: whether one of its CVEs is known exploited, the highest
    exploit-probability score among them, and whether its repo faces the internet. Other items get no feed data."""
    for item in items:
        cves = item.get("cves") or []
        listed = [c for c in cves if c in kev]
        item["kev"] = bool(listed)
        item["kev_cves"] = listed[:5]
        scores = [epss[c] for c in cves if c in epss]
        item["epss"] = max(scores) if scores else None
        item["exposure"] = "internet" if item["repo"] in set(internet_repos) else "internal"
    return items
