"""One shape for every message the owner reads in Telegram (docs/design/message-format.md).

    <icon> <what happened> · <where>
    → <what to do>            or "→ Nothing to do"
    Why: ...                  at most three labelled lines, in this order: Why, Impact, Seen before
    Impact: ...
    Seen before: ...
    <details>                 evidence: folded behind a tap where the sender can fold, else kept short
    <links>                   last

Scripts and gates build their text with compose(); a model is told the same shape by PROMPT_LAYOUT, which the three
setup scripts that hold prompts must repeat word for word (a test checks it). Plain text only: no parse_mode, so nothing
here needs escaping. Standard library only, because cron scripts are copied next to this file one by one.
"""
import dataclasses

ICONS = {"act": "🔴", "warn": "🟠", "ok": "✅", "info": "🔵", "approve": "✋"}
LABELS = ("Why", "Impact", "Seen before")
NOTHING = "Nothing to do"
SEP = " · "
ARROW = "→ "
MAX_VISIBLE = 8  # lines the owner sees without a tap
LINE_CAP = 180  # characters of one visible line
TELEGRAM_LIMIT = 4096  # UTF-16 code units in one message

PROMPT_LAYOUT = """LAYOUT: plain text only, no markdown, no tables, at most 8 lines per message, or per alarm or finding block.
Never drop a PROBLEM or NO DATA line to fit: it says something could not be checked.
Line 1: one status icon (🔴 act now, 🟠 needs a look, ✅ fine or resolved, 🔵 report), what happened, then " · " and where.
Line 2: "→ " and what the owner should do, or "→ Nothing to do".
Then only the labelled lines that apply, in this order, one short sentence each: Why:, Impact:, Seen before:.
Links go last. No ARNs, JSON or log text: say it in plain words."""


def units(text):
    """Telegram counts UTF-16 code units, so an emoji is two."""
    return len(text.encode("utf-16-le")) // 2


def one_line(text, cap=LINE_CAP):
    text = " ".join(str(text).split())
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "…"


def cut(text, limit):
    """text cut to `limit` UTF-16 units, whole lines first, with a mark."""
    if units(text) <= limit:
        return text
    mark = "\n[cut]"
    lines = text.split("\n")
    while len(lines) > 1 and units("\n".join(lines) + mark) > limit:
        lines.pop()
    out = "\n".join(lines)[:limit]
    while out and units(out + mark) > limit:
        out = out[:-1]
    return out + mark


@dataclasses.dataclass(frozen=True)
class Message:
    visible: tuple  # lines shown at once
    details: tuple  # evidence lines that may be trimmed, or sit behind a tap
    keep: tuple = ()  # lines never trimmed or folded, so they may take the message past MAX_VISIBLE: a "this is data"
    # marker, a safety sentence, the text of a notice the sender does not own, a warning that a list is incomplete
    links: tuple = ()  # last

    def plain(self, limit=TELEGRAM_LIMIT - 200):
        """For a sender that cannot fold: visible lines, the details that fit in MAX_VISIBLE, the kept lines, links.
        Only the details are trimmed; kept lines and links are cut only by the Telegram limit."""
        lines = list(self.visible)
        tail = list(self.keep) + list(self.links)
        room = MAX_VISIBLE - len(lines) - len(tail)
        if len(self.details) <= room:
            lines += self.details
        elif room >= 1:
            left = len(self.details) - (room - 1)
            lines += self.details[: room - 1]
            lines.append(f"… {left} more detail line{'s' if left != 1 else ''} not shown")
        return cut("\n".join(lines + tail), limit)

    def folded(self, limit=TELEGRAM_LIMIT - 200):
        """For a sender that can fold: (text, (start, end) of the folded part in UTF-16 units, or None)."""
        head = "\n".join(self.visible)
        tail = "\n".join(list(self.keep) + list(self.links))
        end = ("\n" + tail) if tail else ""
        if not self.details:
            return cut(head + end, limit), None
        body = "\n".join(self.details)
        if units(head + "\n" + body + end) > limit:
            body = cut(body, max(0, limit - units(head + "\n" + end)))
        start = units(head + "\n")
        return head + "\n" + body + end, (start, start + units(body))


def compose(kind, what, where="", todo=None, why=None, impact=None, seen=None, details=(), keep=(), links=()):
    """The message for `kind` (a key of ICONS). Each argument is one short sentence; details are evidence lines."""
    first = ICONS[kind] + " " + one_line(what, LINE_CAP) + (SEP + one_line(where, 80) if where else "")
    lines = [first, ARROW + one_line(todo or NOTHING)]
    for label, value in zip(LABELS, (why, impact, seen)):
        if value:
            lines.append(f"{label}: {one_line(value)}")
    return Message(tuple(lines), tuple(str(d) for d in details), tuple(str(k) for k in keep), tuple(str(x) for x in links))
