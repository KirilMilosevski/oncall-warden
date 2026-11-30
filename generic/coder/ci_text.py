"""The text of a failed CI run, as the owner and the job see it: the log's useful lines, the one-line summary per
failed job, and the masked, capped whole."""
import re

from common import clean, utf16_cap
from hermes_mask import mask

CI_LINES = 40  # Per failed job: the lines that end its failed step.
CI_LINE_CHARS = 200
CI_ERRORS = 10  # Per failed job: GitHub's own error lines (##[error]) from anywhere in it, put before the tail.
CI_CAP = 2200  # All failures together, for the job and the card.
CI_SUMMARY_CAP = 700  # The card's "What failed" lines.
MAX_LOG_BYTES = 32 * 2**20  # Read from a log before giving up on finding its end.
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
STAMP_RE = re.compile(r"^﻿?\d{4}-\d\d-\d\dT[0-9:.]+Z ?")


def log_excerpt(stream):
    """The first CI_ERRORS error lines, then the last CI_LINES lines, up to the first 'Process completed with
    exit code', which ends the failed step, else the log's end. A compiler's errors can sit far above the end,
    behind other tools' output. Read a line at a time, so a huge log never sits in memory."""
    lines, errors, read = [], [], 0
    while read < MAX_LOG_BYTES:
        raw = stream.readline(8192)
        if not raw:
            break
        read += len(raw)
        while not raw.endswith(b"\n") and read < MAX_LOG_BYTES:
            # The rest of an over-long line is dropped, never read as a line of its own: a split there could
            # part a secret's name from its value, and the value would then miss the mask.
            rest = stream.readline(8192)
            if not rest:
                break
            read += len(rest)
            raw = raw[:8192] + (b"\n" if rest.endswith(b"\n") else b"")
        line = ANSI_RE.sub("", STAMP_RE.sub("", raw.decode("utf-8", "replace")))
        if line.startswith("##[endgroup]"):
            continue
        error = line.startswith("##[error]")
        line = line.replace("##[group]", "", 1).replace("##[error]", "error: ", 1).replace("##[warning]", "warning: ", 1)
        kept = clean(mask(line), CI_LINE_CHARS)
        lines = (lines + [kept])[-CI_LINES:]
        if line.startswith("error: Process completed with exit code"):
            break
        if error and kept and len(errors) < CI_ERRORS and kept not in errors:
            errors.append(kept)
    lines = [line for line in lines if line]
    return [e for e in errors if e not in lines] + lines


# The line that says what broke: a compiler's error, a linter's "file:line:col  error", Prettier's file,
# a test runner's failed test or task. GitHub's generic "Process completed" and "command ... exited" are not.
KEY_LINE_RE = re.compile(r"\berror TS\d+|:\d+:\d+\s+error\b|^\[warn\] (?!Code style issues)|^FAIL\b|^Failed:|^\s*[\u2715\u25cf] ")
GENERIC_ERROR_RE = re.compile(r"^error: (Process completed with exit code|command \()")  # a task runner's "command (dir) ... exited"


def ci_summary(text):
    """One line per failed job of a CI text: the job, its failed step and its most telling line, picked by
    rule, not by a model, so text in a log cannot steer what the summary says beyond quoting itself."""
    out = []
    for block in text.split("\n\n"):
        lines = block.split("\n")
        if not lines[0].startswith("- "):
            continue
        head = re.fullmatch(r"- (?:.* / )?(.*?)(?: \(step: (.*)\))?", lines[0])
        name = f"{head[1]} \u2192 {head[2]}" if head[2] else head[1]
        errors = [line[len("error: "):] for line in lines[1:] if line.startswith("error: ") and not GENERIC_ERROR_RE.match(line)]
        keys = [line for line in lines[1:] if KEY_LINE_RE.search(line) and not line.startswith(("error: ", "warning: "))]
        key = (errors + keys)[:1]
        out.append(f"\u2022 {name}" + (f": {clean(key[0].strip(), 160)}" if key else ""))
    # Whole lines, and a cut is said: a line that would pass the cap goes, with the lines after it.
    units = lambda text: len(text.encode("utf-16-le")) // 2
    kept = []
    for line in out:
        if units("\n".join(kept + [line])) > CI_SUMMARY_CAP - 40:
            break
        kept.append(line)
    if out and not kept:
        kept = [utf16_cap(out[0], CI_SUMMARY_CAP - 40)]
    if len(kept) < len(out):
        kept.append(f"\u2026 and {len(out) - len(kept)} more in the CI output")
    return "\n".join(kept)


def ci_text(parts):
    """The failed jobs' texts, masked, each in an equal share of CI_CAP, so the first job cannot crowd out the
    rest. A part over its share loses lines from the top of its tail first, then error lines from the top;
    its header line always stays."""
    share = (CI_CAP - 2 * (len(parts) - 1)) // max(len(parts), 1)
    fitted = []
    for part in parts:
        lines = mask(part).split("\n")
        while len(lines) > 1 and len("\n".join(lines).encode("utf-16-le")) > 2 * share:
            plain = [i for i, line in enumerate(lines[1:], 1) if not line.startswith("error: ")]
            del lines[plain[0] if plain else 1]
        fitted.append(utf16_cap("\n".join(lines), share))
    return utf16_cap("\n\n".join(fitted), CI_CAP)
