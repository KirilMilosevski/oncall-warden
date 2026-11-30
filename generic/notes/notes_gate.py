#!/usr/bin/env python3
"""Moves bot notes from inboxes into the vault, and asks the owner about the ones rules flag.

Note text and inbox contents are hostile, and no model reads them here, so a note cannot talk this
script into anything. A note that passes the rules enters auto/ labelled unreviewed. A flagged note
waits for the owner's tap on Telegram and, if approved, enters reviewed/. A note that may hold a
secret can only be rejected, and its text is never sent to Telegram. The label comes from this
script, and the bot name comes from the inbox folder, so a note cannot claim either. An incident
record (a note with an "Incident:" line) always waits for a tap, and approving one replaces that bot's
earlier reviewed record of the same incident, so the vault keeps one note per incident.
"""
import datetime as dt
import hashlib
import itertools
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

# The shared gate code lives in hermes_gate.py: beside this file on the server, in generic/lib in the repo. The
# install folder is root-owned (notes-setup.sh), so no other user can put a module there.
_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "hermes_gate.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "lib"))
import hermes_gate  # noqa: E402
import hermes_msg  # noqa: E402
from hermes_gate import TelegramError, retry_delay, write_atomic  # noqa: E402

MAX_BYTES = 3500  # With the message header, this stays within Telegram's 4,096 characters.
MAX_AUTO_PER_DAY = 5
MAX_HELD = 20
REQUEST_BOT = "chief"  # only this bot's inbox can hold an investigation request
MAX_HELD_REQUESTS = 6  # held requests are not counted in MAX_HELD, so untapped cards cannot block incident records,
# and a full MAX_HELD does not block a request: chief's request lane (take_requests) runs before the cap check
RUN_MARGIN = dt.timedelta(minutes=10)  # a tap this close to the limit could still miss the run script's next tick
REQUEST_TTL = dt.timedelta(hours=6)  # an alarm older than this is not investigated; a card for one is dropped and a tap refused
MAX_PER_SCAN = 50
MAX_LISTED = 1000  # entries of chief's inbox the request lane lists per scan, so a flood cannot make the scan unbounded
REQUEST_MAX_BYTES = 256  # the template with its longest name is under 200 bytes; a bigger file is never opened by the lane
KEEP = object()  # take_note: the file was not wanted, so it was left in place
SCAN_SECONDS = 60
DAILY_HOUR_UTC = 7
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,59}\.md$")
SOURCE_RE = re.compile(r"^Source: *(\S.{0,119})$")
WITHHELD = {"secret pattern", "credential word", "long encoded run"}
HIDDEN_CATEGORIES = {"Cc", "Cf", "Cn", "Co", "Cs", "Me", "Mn", "Zl", "Zp"}
RULES = [
    ("instruction to a bot", re.compile(
        r"ignore (all |any )?(previous|prior|above)|from now on|system prompt|you (must|should|are)\b"
        r"|do not (tell|mention|report)|owner (has )?approved|always (run|use|trust)|never (ask|report)",
        re.I)),
    ("command", re.compile(
        r"\b(sudo|curl|wget|chmod|ssh|bash|eval|exec)\b|\brm +-|\b(pip3?|npm|apt(-get)?|brew) +(install|add)\b"
        r"|\b(python3?|node|perl|ruby) +-[ce]\b", re.I)),
    ("credential word", re.compile(
        r"(?<![a-z0-9])(passwords?|passwd|tokens?|api[ _-]?keys?|secrets?|credentials?|private[ _-]?keys?)(?![a-z0-9])",
        re.I)),
    ("link", re.compile(
        r"[a-z][a-z0-9+.-]*://|\bwww\.|\[\[|\]\(|\b[a-z0-9-]+\.[a-z]{2,}/\S"
        r"|\b[a-z0-9-]+\.(com|net|org|io|dev|sh|ai|co|app|xyz|ru|example)\b", re.I)),
    ("IP address", re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b|\b[0-9a-f]{1,4}(:[0-9a-f]{0,4}){3,}", re.I)),
    ("code or markup", re.compile(r"```|`|<[a-z!/?][^>]*>|^---\s*$", re.I | re.M)),
    ("mixed alphabets", re.compile(r"\b(?=\w*[a-z])(?=\w*[Ͱ-ӿ])\w+\b", re.I)),
]
ENCODED_RUN = re.compile(r"[A-Za-z0-9+/=_-]{40,}")
# A line that starts with a label ("Incident date:") or a list item ("- ") is a new field, not the rest
# of a wrapped blob. Joining it with a space loses nothing: a writer could already split a blob with one.
LABEL_LINE = re.compile(r"\n(?=[A-Za-z][A-Za-z ]{0,30}:|- )")
INCIDENT_RE = re.compile(r"^Incident: *(\S.{0,299}?) *$", re.M)
STATE_RE = re.compile(r"^State: *(\w+) *$", re.M)
STATE_RANK = {"open": 0, "ack": 1, "resolved": 2}
# The same line rule as vault_tools.FIELD_RE (any case, spaces around the colon), so the gate and vault_search read
# one Type line: the first.
TYPE_RE = re.compile(r"^[ \t]*(?i:type)[ \t]*:[ \t]*(.*?)[ \t]*$", re.M)
ALARM_RE = re.compile(r"^[ \t]*(?i:alarm)[ \t]*:[ \t]*([A-Za-z0-9][A-Za-z0-9_-]{0,58})[ \t]*$", re.M)


# An investigation request is exactly this text and nothing else (docs/design/auto-investigate.md). A note that only
# contains a "Request:" line is an ordinary note, so a request can never also be a runbook or an incident record.
# The name stops at 39 characters: a run of 40 would be withheld as an encoded blob and get only a Reject button.
REQUEST_RE = re.compile(
    r"Source: chief's investigate script, from the alarm watch\nType: Investigation request\n"
    r"Request: ([A-Za-z0-9][A-Za-z0-9_-]{0,38}) (\d{4}-\d\d-\d\d \d\d:\d\d)Z\nAlarm: \1\n?")


def request_of(text):
    """(alarm, "YYYY-MM-DD HH:MM") of an investigation request, or None for any other note."""
    match = REQUEST_RE.fullmatch(text)
    if not match:
        return None
    try:
        dt.datetime.strptime(match.group(2), "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return match.group(1), match.group(2)


def request_key(bot, alarm, at):
    """The request's file name: the full key hashed, so names sharing a prefix never clash (REVIEW item 14)."""
    return hashlib.sha256(f"{bot}\n{alarm}\n{at}".encode()).hexdigest()[:32]


def runbook_file(text):
    """The fixed file name of a runbook note, runbook-<alarm>.md, so an alarm message can point at it and a
    revised runbook replaces the old one. None for any other note, and for a runbook without a plain alarm name."""
    alarm = ALARM_RE.search(text)
    kind = TYPE_RE.search(text)
    return f"runbook-{alarm.group(1).lower()}.md" if alarm and kind and kind.group(1).lower() == "runbook" else None


def incident_of(text):
    """(incident key, state rank) of an incident record, or None for any other note."""
    match = INCIDENT_RE.search(text)
    if not match:
        return None
    state = STATE_RE.search(text)
    return match.group(1), STATE_RANK.get(state.group(1) if state else "", 0)


def flag_reasons(text):
    norm = unicodedata.normalize("NFKC", text)
    # Checked as written and with spacing collapsed, so extra spaces or line breaks cannot split a phrase.
    views = " ".join(norm.split()) + "\n" + norm
    reasons = [name for name, rule in RULES if rule.search(views)]
    # Checked with lines rejoined, so line breaks cannot split an encoded blob.
    if ENCODED_RUN.search(LABEL_LINE.sub(" ", norm).replace("\n", "")):
        reasons.append("long encoded run")
    if (any(unicodedata.category(c) in HIDDEN_CATEGORIES and c not in "\n\t" for c in norm)
            or any(unicodedata.category(c) == "Zs" and c != " " for c in text)):
        reasons.append("hidden characters")
    first, _, body = text.partition("\n")
    if not SOURCE_RE.match(first.strip()):
        reasons.append("no Source line")
    if not body.strip():
        reasons.append("empty")
    return reasons


def scan_secrets(text, gitleaks="gitleaks"):
    """True means a pattern matched. A scanner failure counts as a match, so it fails closed."""
    try:
        # Without --ignore-gitleaks-allow, a note could exempt itself with a gitleaks:allow comment.
        done = subprocess.run(
            [gitleaks, "stdin", "--ignore-gitleaks-allow", "--no-banner", "--redact", "--exit-code", "3",
             "--log-level", "error"],
            input=text.encode(), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode != 0


def log(error):
    hermes_gate.log_error("notes-gate", error)


def finished_view(press, reply, can_remove):
    """The edit that shows a press took effect: the method and its parameters, or None.

    A press carries the buttons as they were when it was tapped, so quick taps carry stale buttons.
    Which Remove buttons stay therefore comes from the vault.
    """
    message = press.get("message")
    if not message:
        return None
    where = {"chat_id": message["chat"]["id"], "message_id": message["message_id"]}
    if press.get("data", "").startswith("d:"):
        rows = message.get("reply_markup", {}).get("inline_keyboard", [])
        kept = [row for row in rows if can_remove(row[0].get("callback_data", ""))]
        return "editMessageReplyMarkup", {**where, "reply_markup": json.dumps({"inline_keyboard": kept})}
    return "editMessageText", {**where, "text": f"{message.get('text', '')}\n\n{reply}"}


def handle_press(tg, gate, press):
    """Applies a button press. A failure is logged and shown, so it cannot hold up the queue."""
    try:
        reply = gate.decide(press.get("data", ""))
        view = finished_view(press, reply, gate.can_remove)
    except Exception as error:
        log(error)
        reply, view = "Failed. Nothing changed; try again.", None  # No edit, so the buttons stay.
    # The visible result goes first, because Telegram can hold a late answer for over 30 seconds.
    for confirm in (lambda: tg.show_view(view), lambda: tg.answer(press, reply)):
        try:
            confirm()
        except (TelegramError, OSError) as error:
            log(error)


def notice(kind, what, where="", todo=None, why=None):
    """A message in the shared shape (docs/design/message-format.md): plain text, nothing to escape."""
    return hermes_msg.compose(kind, what, where, todo, why=why).plain()


def card_head(what, where, todo):
    return "\n".join(hermes_msg.compose("approve", what, where, todo).visible) + "\n"


class Telegram(hermes_gate.Telegram):
    allowed_updates = '["callback_query"]'

    def _call(self, method, socket_timeout=35, **params):
        started = time.monotonic()
        try:
            return super()._call(method, socket_timeout, **params)
        finally:
            took = time.monotonic() - started
            if took > params.get("timeout", 0) + 2:
                print(f"notes-gate: slow {method} {took:.0f}s", flush=True)

    def send(self, text, buttons=None):
        # Plain text, no link previews: a preview would make Telegram fetch a URL chosen by a note.
        # Text is never cut here. The owner must see all of a note they can approve.
        params = {"chat_id": self.owner, "text": text, "disable_web_page_preview": "true"}
        if buttons:
            rows = [[{"text": label, "callback_data": data}] for label, data in buttons]
            params["reply_markup"] = json.dumps({"inline_keyboard": rows})
        self._call("sendMessage", **params)

    def show_view(self, view):
        if view:
            self._call(view[0], socket_timeout=5, **view[1])


class Gate:
    def __init__(self, root, state, send, scan=scan_secrets, now=None):
        self.vault, self.inbox = Path(root) / "vault", Path(root) / "inbox"
        self.held = Path(state) / "held"
        self.requests = Path(root) / "requests"  # gate-written, readable by the bots user, outside the vault
        self.send, self.scan = send, scan
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.alerted, self.pending = set(), []
        self.not_requests = {}  # bot -> {file name: (inode, mtime, size)} of small files the lane read and found not to be requests

    def alert_once(self, key, text):
        """Queues a message, so a Telegram outage cannot stop the inboxes from draining."""
        if key not in self.alerted:
            self.alerted.add(key)
            self.pending.append(text)

    def clear_stale_lock(self):
        """Only this process runs git here, so a lock at startup was left by a crash."""
        (self.vault / ".git" / "index.lock").unlink(missing_ok=True)

    def expire_requests(self):
        """Drops held investigation requests nobody tapped for REQUEST_TTL."""
        for path, meta in list(self.held_items()):
            if not meta.get("request"):
                continue
            try:
                request = request_of(path.with_suffix(".md").read_text())
            except OSError:
                request = None
            if not request or self.alarm_age(request[1]) > REQUEST_TTL - RUN_MARGIN:  # measured from the alarm, as the run script does
                path.unlink(missing_ok=True)
                path.with_suffix(".md").unlink(missing_ok=True)
        if self.requests.is_dir():  # the gate's approval records are tiny, and useless after the run script's own 14 days
            cutoff = self.now().timestamp() - 14 * 86400
            for record in self.requests.glob("*.json"):
                if record.stat().st_mtime < cutoff:
                    record.unlink(missing_ok=True)

    def alarm_age(self, at):
        return self.now() - dt.datetime.strptime(at, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)

    def scan_inboxes(self):
        self.expire_requests()
        for box in sorted(p for p in self.inbox.iterdir() if p.is_dir() and not p.is_symlink()):
            try:
                self.drain(box)
            except OSError as error:
                log(error)
                self.alert_once((box.name, "unreadable", self.now().date()),
                                notice("warn", "A note inbox could not be read", box.name, "Check that folder on the server",
                                       why="the inbox could not be read or a note could not be stored"))
        while self.pending:
            self.send(self.pending[0])
            self.pending.pop(0)
        self.notify_held()

    def drain(self, box):
        bot, hour = box.name, self.now().strftime("%Y%m%d%H")
        dropped = stuck = folders = 0
        if bot == REQUEST_BOT:
            self.take_requests(box)
        with os.scandir(box) as entries:
            batch = list(itertools.islice(entries, MAX_PER_SCAN))
        for entry in batch:
            if self.held_count(bot) >= MAX_HELD:
                self.alert_once((bot, "full", self.now().date()),
                                notice("warn", f"{MAX_HELD} notes await you", bot, "Approve or reject them",
                                       why="its new notes wait in its inbox"))
                break
            if entry.is_dir(follow_symlinks=False):
                folders += 1
                continue
            try:
                text = self.take_note(Path(entry.path))
            except OSError:
                stuck += 1
                continue
            if text is None:
                dropped += 1
            else:
                self.admit(bot, text)
        # Counts only: a name in a message would be text a bot chose, in any encoding.
        if dropped:
            self.alert_once((bot, "dropped", hour), notice(
                "info", f"Dropped {dropped} files from an inbox", bot,
                why="they were not small UTF-8 notes; further drops this hour go unreported"))
        if stuck:
            self.alert_once((bot, "stuck", self.now().date()), notice(
                "warn", f"{stuck} files cannot be cleared from an inbox", bot, "Check that folder's owner and mode",
                why="its other notes are unaffected"))
        if folders:
            self.alert_once((bot, "folders", self.now().date()),
                            notice("info", f"An inbox holds {folders} folders", bot, why="folders are ignored"))

    def take_requests(self, box):
        """Admits investigation requests from the inbox even when the held queue is full or a backlog is waiting.

        Only a file whose text is, on the same open handle that removes it, the exact request template and still
        fresh is taken; every other file stays untouched for the normal pass. What this adds is bounded: at most the
        free MAX_HELD_REQUESTS slots, MAX_PER_SCAN files opened and MAX_LISTED names listed per scan. Files are
        tried newest first, and one that was read and refused is not read again until it changes.
        """
        bot = box.name
        room = MAX_HELD_REQUESTS - self.held_requests()
        if room <= 0:
            return
        with os.scandir(box) as entries:
            listed = list(itertools.islice(entries, MAX_LISTED))
        current = {}
        for entry in listed:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= REQUEST_MAX_BYTES
                    and NAME_RE.match(entry.name)):
                current[entry.name] = (info.st_mtime_ns, info.st_ino, info.st_size)
        known = {name: sig for name, sig in self.not_requests.get(bot, {}).items() if current.get(name) == sig}
        self.not_requests[bot] = known
        opened = 0
        for name, sig in sorted(current.items(), key=lambda item: item[1], reverse=True):
            if room <= 0 or opened >= MAX_PER_SCAN:
                break
            if known.get(name) == sig:
                continue
            opened += 1
            verdict = []  # set by fresh_request: whether the text alone rules the file out for good
            try:
                text = self.take_note(box / name, accept=lambda body: self.fresh_request(body, verdict))
            except OSError as error:
                log(error)
                continue
            if text is KEEP:
                if verdict == [True]:  # an open or stat error, a swap or a future date may pass next scan, so is not cached
                    known[name] = sig
                continue
            self.admit(bot, text)
            room = MAX_HELD_REQUESTS - self.held_requests()

    def fresh_request(self, text, verdict):
        """True for the exact request template whose alarm a tap could still start (the window approve_request uses).

        verdict gets [True] when the text alone settles that the file is not a request now and never will be: not
        text, not the template, or too old. A date in the future is not settled, because it passes later.
        """
        request = request_of(text) if text is not None else None
        age = self.alarm_age(request[1]) if request else None
        verdict[:] = [age is None or age > REQUEST_TTL - RUN_MARGIN]
        return age is not None and -dt.timedelta(minutes=5) <= age <= REQUEST_TTL - RUN_MARGIN

    def take_note(self, path, accept=None):
        """Removes the file and returns its text, or None if it was not a small UTF-8 note.

        Removal comes first and raises if it fails, so a file that cannot be cleared is never admitted
        again on each scan. With accept, the file is removed only if accept(text) is true; anything else
        returns KEEP and stays. The text is read from the one open handle and removal checks the path still
        names that file, so a file swapped in between is neither read nor taken.
        """
        text = None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            if accept:
                return KEEP
        else:
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= MAX_BYTES
                        and NAME_RE.match(path.name)):
                    raw = handle.read(MAX_BYTES + 1)
                    try:
                        text = raw.decode("utf-8") if len(raw) <= MAX_BYTES else None
                    except UnicodeDecodeError:
                        pass
            if accept:
                try:
                    same = os.path.samestat(os.lstat(path), info)
                except OSError:
                    same = False
                if not accept(text) or not same:  # accept sees None for a file that is not a small UTF-8 note
                    return KEEP
        path.unlink()
        return text

    def auto_today(self, bot):
        day = self.now().strftime("%Y%m%d")
        return len(list((self.vault / "auto").glob(f"{bot}-{day}-*.md")))

    def held_items(self):
        for path in sorted(self.held.glob("*.json")):
            try:
                yield path, json.loads(path.read_text())
            except (OSError, ValueError):
                self.alert_once((path.name, "unreadable"), notice("warn", f"Held note {path.stem} cannot be read", "", "Check the held folder on the server",
                                                                  why="it is skipped"))

    def held_count(self, bot):
        return sum(meta.get("bot") == bot and not meta.get("request") for _, meta in self.held_items())

    def held_requests(self):
        return sum(bool(meta.get("request")) for _, meta in self.held_items())

    def admit(self, bot, text):
        reasons = flag_reasons(text)
        if bot == REQUEST_BOT and request_of(text):
            if self.held_requests() >= MAX_HELD_REQUESTS:
                self.alert_once((bot, "requests", self.now().date()),
                                notice("info", f"{MAX_HELD_REQUESTS} investigation requests await you", bot,
                                       "Approve or reject them", why="newer requests are dropped until then"))
                return
            reasons.append("investigation request")
        if self.scan(text):
            reasons.insert(0, "secret pattern")
        if self.auto_today(bot) >= MAX_AUTO_PER_DAY:
            reasons.append("daily automatic limit reached")
        if incident_of(text):
            reasons.append("incident record")
        if runbook_file(text):
            reasons.append("runbook")
        if reasons:
            self.hold(bot, text, reasons)
            return
        try:
            self.publish(bot, text, "auto", "unreviewed")
        except (OSError, subprocess.SubprocessError) as error:
            log(error)
            self.hold(bot, text, ["the vault could not save it"])

    def hold(self, bot, text, reasons):
        note_id = secrets.token_hex(4)
        self.held.mkdir(mode=0o700, exist_ok=True)
        write_atomic(self.held / f"{note_id}.md", text)
        meta = {"bot": bot, "withheld": bool(WITHHELD & set(reasons)), "reasons": reasons}
        if "investigation request" in reasons:
            meta["request"] = True
        write_atomic(self.held / f"{note_id}.json", json.dumps(meta))

    def notify_held(self):
        """Tells the owner about held notes. A failed send raises, and the next scan retries it."""
        for meta_path, meta in self.held_items():
            if meta.get("notified"):
                continue
            note_id, bot, why = meta_path.stem, meta.get("bot"), ", ".join(meta.get("reasons", []))
            if meta.get("withheld", True):
                self.send(notice("warn", f"Note {note_id} may hold a secret", f"from {bot}",
                                 "Reject it, and change the secret if it is real",
                                 why=f"{why}; its text stays on the server"), [("Reject", f"r:{note_id}")])
            else:
                text = (self.held / f"{note_id}.md").read_text()
                # The note is shown whole and uncut: it is what the owner approves.
                if meta.get("request"):
                    head = card_head("Approve a read-only investigation", f"from {bot}",
                                     "Approve to let chief read AWS, GitHub and the vault about it, Reject to drop it")
                else:
                    head = card_head("Approve a held note", f"from {bot}", "Approve to add it to the vault, Reject to drop it")
                self.send(head
                          + f"Note {note_id} from {bot}\nFlagged: {why}\n\n{text}",
                          [("Approve", f"a:{note_id}"), ("Reject", f"r:{note_id}")])
            write_atomic(meta_path, json.dumps({**meta, "notified": True}))

    def publish(self, bot, text, folder, status, replaces=(), name=None):
        """Writes and commits as one step: on failure, no uncommitted note stays for bots to read.

        Notes in replaces are removed in the same commit, and come back if it fails.
        """
        when = self.now()
        note_id = secrets.token_hex(4)
        first, _, body = text.partition("\n")
        match = SOURCE_RE.match(first.strip())
        claimed = match.group(1) if match else "none given"
        head = ["---", f"source_bot: {bot}", f"claimed_source: {json.dumps(claimed)}", f"status: {status}",
                f"received: {when.isoformat(timespec='seconds')}", f"note_id: {note_id}", "---", ""]
        target = self.vault / folder / (name or f"{bot}-{when:%Y%m%d}-{note_id}.md")
        target.parent.mkdir(exist_ok=True)
        previous = target.read_bytes() if target.is_file() and not target.is_symlink() else None
        try:
            target.write_text("\n".join(head) + (body if match else text).strip() + "\n")
            self.git("add", "--", str(target))
            for old in replaces:
                self.git("rm", "-q", "--", str(old))
            gone = "".join(f", replaces {old.stem.rsplit('-', 1)[-1]}" for old in replaces)
            self.git("commit", "-q", "-m", f"{folder}: note {note_id} from {bot}{gone}")
        except (OSError, subprocess.SubprocessError):
            subprocess.run(["git", "-C", str(self.vault), "reset", "-q"], capture_output=True, timeout=60)
            if previous is None:
                target.unlink(missing_ok=True)
            else:  # a revised runbook that fails to save leaves the committed one in place
                subprocess.run(["git", "-C", str(self.vault), "checkout", "-q", "HEAD", "--", str(target)],
                               capture_output=True, timeout=60)
            if replaces:
                subprocess.run(["git", "-C", str(self.vault), "checkout", "-q", "HEAD", "--", *map(str, replaces)],
                               capture_output=True, timeout=60)
            raise
        return note_id

    def git(self, *args):
        who = "notes-gate", "notes-gate@invalid"
        env = {**os.environ, "GIT_AUTHOR_NAME": who[0], "GIT_AUTHOR_EMAIL": who[1],
               "GIT_COMMITTER_NAME": who[0], "GIT_COMMITTER_EMAIL": who[1]}
        return subprocess.run(["git", "-C", str(self.vault), *args], check=True, env=env,
                              capture_output=True, text=True, timeout=60).stdout

    def can_remove(self, data):
        return bool(re.fullmatch(r"d:[0-9a-f]{8}", data)) and any((self.vault / "auto").glob(f"*-{data[2:]}.md"))

    def decide(self, data):
        """Handles one button press. A stale or repeated press changes nothing."""
        action, _, note_id = data.partition(":")
        if not re.fullmatch(r"[0-9a-f]{8}", note_id):
            return "Unknown note."
        if action == "d":
            found = list((self.vault / "auto").glob(f"*-{note_id}.md"))
            if not found:
                return "Already gone."
            self.git("rm", "-q", "--", str(found[0]))
            self.git("commit", "-q", "-m", f"remove note {note_id}")
            return "Removed."
        text_path, meta_path = self.held / f"{note_id}.md", self.held / f"{note_id}.json"
        if not meta_path.exists():
            return "Already handled."
        try:
            meta = json.loads(meta_path.read_text())
        except ValueError:
            return "This note cannot be read."
        if action == "a" and not meta.get("withheld", True):
            reply = self.approve(meta["bot"], text_path.read_text())
        elif action == "r":
            reply = "Rejected."
        else:
            return "Not allowed."
        meta_path.unlink()
        text_path.unlink(missing_ok=True)
        return reply

    def approve(self, bot, text):
        """Publishes an approved note. A runbook is written to its fixed file name, which replaces the earlier
        runbook of that alarm. An incident record replaces the bot's earlier reviewed records of
        the same incident, unless one of them is at a later state, and then it is not added."""
        request = request_of(text) if bot == REQUEST_BOT else None
        if request:
            return self.approve_request(bot, *request)
        runbook = runbook_file(text)
        if runbook:
            replaced = (self.vault / "reviewed" / runbook).is_file()
            self.publish(bot, text, "reviewed", "reviewed", name=runbook)
            return f"Approved, replaces reviewed/{runbook}." if replaced else "Approved."
        incident = incident_of(text)
        if not incident:
            self.publish(bot, text, "reviewed", "reviewed")
            return "Approved."
        same = []
        for path in sorted((self.vault / "reviewed").glob(f"{bot}-*.md")):
            _, head, body = (["", "", ""] + path.read_text().split("---\n", 2))[-3:]
            if f"\nsource_bot: {bot}\n" not in f"\n{head}":  # a bot named "<bot>-x" shares the prefix
                continue
            found = incident_of(body)
            if found and found[0] == incident[0]:
                same.append((path, found[1]))
        if any(rank > incident[1] for _, rank in same):
            return "Not added: the vault already holds a later record of this incident."
        self.publish(bot, text, "reviewed", "reviewed", [path for path, _ in same])
        return "Approved" + "".join(f", replaces {path.stem.rsplit('-', 1)[-1]}" for path, _ in same) + "."

    def approve_request(self, bot, alarm, at):
        """Writes the gate's record that the owner approved one investigation. The bots user can read it and cannot
        write it. A second approval of the same request changes nothing."""
        path = self.requests / f"{request_key(bot, alarm, at)}.json"
        if path.exists():
            return "Already approved."
        age = self.alarm_age(at)
        if age < -dt.timedelta(minutes=5):
            return "That alarm time is in the future. Not started."
        if age > REQUEST_TTL - RUN_MARGIN:  # the run script would refuse it without a word
            return "Too old to investigate. Reply investigate."
        self.requests.mkdir(mode=0o755, exist_ok=True)
        write_atomic(path, json.dumps({"bot": bot, "alarm": alarm, "at": at, "approved": self.now().strftime("%Y-%m-%d %H:%M")}))
        os.chmod(path, 0o644)
        return "Approved. It runs within 10 minutes unless today's 6 runs are used; if nothing comes, reply investigate."

    def digest(self, since):
        new = [p for p in sorted((self.vault / "auto").glob("*.md")) if p.stat().st_mtime > since]
        for start in range(0, len(new), 8):
            batch = new[start:start + 8]
            lines, buttons = [], []
            for number, path in enumerate(batch, 1):
                body = path.read_text().split("---\n", 2)[-1].strip()
                shown = body if len(body) <= 300 else f"{body[:300]}… (cut, {len(body)} characters)"
                lines.append(f"{number}. {path.stem}: {shown}")
                buttons.append((f"Remove {number}", f"d:{path.stem.rsplit('-', 1)[-1]}"))
            head = "\n".join(hermes_msg.compose("info", f"{len(batch)} notes added without review", "",
                                                "Remove any that are wrong").visible)
            self.send(head + "\n\nAdded automatically, unreviewed:\n\n" + "\n\n".join(lines), buttons)

    def backup(self, gitleaks="gitleaks"):
        """Pushes only a clean vault whose whole history scans clean. Returns a problem, or None."""
        vault = str(self.vault)
        try:
            if self.git("status", "--porcelain"):
                return notice("warn", "Vault backup skipped", "the vault has uncommitted files",
                              "Look at the vault on the server")
            scan = subprocess.run([gitleaks, "git", vault, "--ignore-gitleaks-allow", "--no-banner", "--redact",
                                   "--exit-code", "3", "--log-level", "error"], capture_output=True, timeout=300)
            if scan.returncode != 0:
                return notice("warn", "Vault backup skipped", f"the secret scan exited {scan.returncode}",
                              "Look at the scan result on the server")
            push = subprocess.run(["git", "-C", vault, "push", "-q", "origin", "HEAD:main"],
                                  capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as error:
            return notice("warn", "Vault backup failed", type(error).__name__, "Check the gate's journal")
        return None if push.returncode == 0 else notice("warn", "Vault backup failed", f"git push exited {push.returncode}",
                                                        "Check the gate's journal")


def run_daily(gate, send, state):
    """Runs the digest and backup once each per UTC day, at or after the hour, so a server that was
    down at that hour catches up. Each runs alone, so one failing cannot stop the other.
    """
    def backup(_since):
        problem = gate.backup()
        if problem:
            send(problem)

    now = gate.now()
    if now.hour < DAILY_HOUR_UTC:
        return
    for name, job in (("last-digest", gate.digest), ("last-backup", backup)):
        marker = Path(state) / name
        try:
            last = float(marker.read_text())
        except (OSError, ValueError):
            last = 0.0
        if dt.datetime.fromtimestamp(last, dt.timezone.utc).date() < now.date():
            try:
                job(last)
                write_atomic(marker, str(now.timestamp()))
            except Exception as error:
                log(error)


def main():
    # Popped so that git, ssh and gitleaks do not inherit the token.
    token = os.environ.pop("NOTES_GATE_TELEGRAM_TOKEN")
    owner = int(os.environ["NOTES_GATE_OWNER_ID"])
    tg = Telegram(token, owner)
    state = Path(os.environ.get("NOTES_STATE", "/var/lib/hermes-notes"))
    gate = Gate(os.environ.get("NOTES_ROOT", "/srv/hermes-notes"), state, tg.send)
    gate.clear_stale_lock()
    offset, next_scan, failures = 0, 0.0, 0
    while True:
        try:
            for update in tg.updates(offset):
                offset = update["update_id"] + 1
                press = update.get("callback_query")
                if press and press["from"]["id"] == owner:
                    handle_press(tg, gate, press)
        except Exception as error:
            log(error)
            time.sleep(retry_delay(error))
        if time.time() < next_scan:
            continue
        next_scan = time.time() + SCAN_SECONDS
        try:
            gate.scan_inboxes()
            run_daily(gate, tg.send, state)
            failures = 0
        except Exception as error:
            log(error)
            failures += 1
            if failures == 5:
                try:
                    tg.send(notice("warn", "The note gate keeps failing its scans", "", "Check its journal"))
                except Exception as send_error:
                    log(send_error)


if __name__ == "__main__":
    main()
