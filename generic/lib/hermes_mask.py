"""The one mask for text that people or systems outside the owner's control wrote: CI logs, PR titles and
file names, AWS log lines and alarm text, vault notes. The coder gate calls `mask`; the AWS, GitHub and vault
tools call `mask_tool_output`. Both run the named rules in MASKS, so a rule fixed here is fixed for every reader.
Each tool's setup script installs this file beside the tool."""
import os
import re


def hidden_value(match):
    """The name and gap kept, the value masked inside its quotes."""
    name, gap, value = match.groups()
    quote = value[0] if value[0] in "\"'" else ""
    return f"{name}{gap}{quote}[masked]{quote}"


def masked_value(match):
    """The name and gap kept, the value masked inside its quotes, and a value a previous pass already replaced
    left as it is, so masking again changes nothing. Without that, a second pass took `password="x"tail` to
    `password=[masked]`, losing the word after the value, and `--password [long-value].` to `[masked]`. Only a
    whole `[masked]`, or `[long-value]` (the last step, so text after it was outside the run), counts: the token
    rules run earlier in the same pass, so `password=[github-token]:hunter2` is masked whole. The cost: a log
    that itself prints `--password [long-value]hunter2` keeps `hunter2`."""
    value = match.group(3)
    if value == "[masked]" or value.startswith("[long-value]"):
        return match.group(0)
    return hidden_value(match)


AWS_KEY = (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[aws-key]")
GITHUB_TOKEN = (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,})"), "[github-token]")
JWT = (re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"), "[jwt]")
# The named rules, tried in order. In CI logs GitHub already shows registered secrets as ***; these catch what a
# step printed that was never registered.
MASKS = [
    AWS_KEY,
    GITHUB_TOKEN,
    (re.compile(r"sk-ant-[a-z]{3}[0-9]{2}-[A-Za-z0-9_-]{20,}"), "[claude-token]"),
    JWT,
    (re.compile(r"(?i)\b(bearer|basic)[^\S\n]+[\w.~+/=-]{8,}"), r"\1 [token]"),
    # A whole variable name around the word, so GITHUB_TOKEN=, DB_PASSWORD= and SECRET_ACCESS_KEY= all count;
    # a name ending in PASS or PWD too (SSHPASS, DB_PASS), but not "passed:", "bypass=" or "compass:". A quoted value
    # is masked to its closing quote. Every name part is capped and the match anchored on its left, so a
    # long line cannot make the search backtrack for minutes (tested with 8 KB lines). The gaps in this rule
    # and the next take any space but a newline, so a match never reaches into the line below: `--passWithNoTests`
    # does not mask the next line's PASS. The cost is a value on the line below its name (YAML's `password:`
    # then the value indented under it), which only the long-value check catches.
    (re.compile(r"(?i)(?<![a-z0-9_])([a-z0-9_]{0,40}(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|"
                r"private[_-]?key|credential|authorization|cookie)[a-z0-9_]{0,40}|[a-z0-9_]{0,40}(?<!by)(?<!com)(?:pass|pwd))"
                r"([\"']?[^\S\n]*[:=][^\S\n]*)(\"[^\"\n]*\"?|'[^'\n]*'?|[^\s\"',;&]+)"), masked_value),
    # A command-line flag with its value after a space: --password hunter2.
    (re.compile(r"(?i)(?<![a-z0-9_-])(--?[a-z0-9_-]{0,40}(?:password|passwd|pass|pwd|secret|token|api[_-]?key|"
                r"access[_-]?key|private[_-]?key|credential)[a-z0-9_-]{0,40})([^\S\n]+)"
                r"(\"[^\"\n]*\"?|'[^'\n]*'?|[^\s\"',;&-][^\s\"',;&]*)"), masked_value),
    (re.compile(r"://([^/\s:@]+):[^@\s]+@"), r"://\1:[masked]@"),  # postgres://user:password@host
]


def looks_like_name(run):
    """A path, test or class name: words (test_create_user, PaymentGatewayService, ApiV2Client) with few,
    short numbers. A key or a hash splits into short pieces, many digit groups, long capital runs, or
    pieces with no vowel or four consonants in a row. A property test checks random keys rarely pass (at most 0.5%)."""
    if run.isupper() and "_" in run:
        run = run.lower()  # NEXT_PUBLIC_ANALYTICS_ENDPOINT_URL is words; a random all-caps key has no _.
    pieces = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", run)
    words = [p for p in pieces if not p.isdigit() and len(p) >= 3]
    digits = [p for p in pieces if p.isdigit()]
    letters = sum(len(p) for p in pieces if not p.isdigit())
    short = sum(1 for p in pieces if not p.isdigit() and len(p) < 3)
    return (letters > 0 and sum(map(len, words)) >= 0.8 * letters and short <= max(2, len(pieces) // 5)
            and all(len(p) <= 4 for p in digits) and len(digits) <= max(1, len(words) // 3)
            and sum(1 for w in words if not re.search(r"[aeiouy]", w, re.I) or re.search(r"[^aeiouy]{4}", w, re.I))
            <= max(2, len(words) // 4)
            and all(len(w) <= 20 and not (w.isupper() and len(w) > 5) for w in words))


def path_part(part):
    """One folder or file name of a path: a short lowercase name (src, v1, e2e), lowercase words joined by
    - or _ (svc-grpc-queue), or a name. Each word over 4 letters must read as one: at most 15 letters, a vowel
    and no four consonants in a row, so a random lowercase token between slashes is not taken for a name."""
    if re.fullmatch(r"[a-z0-9]{1,3}", part):
        return True
    if re.fullmatch(r"[a-z]{1,15}(?:[_-][a-z]{1,15})*", part):
        return len(part) <= 40 and all(len(w) <= 4 or (re.search(r"[aeiouy]", w) and not re.search(r"[^aeiouy]{4}", w))
                                       for w in re.split(r"[_-]", part))
    return len(part) <= 40 and looks_like_name(part)


def mask_long(match):
    """A long run that does not read as names is likely a key, even with / inside (base64). A path such as
    services/ledger/src/cmd/svc-grpc-queue is judged a part at a time: a base64 key has long random parts."""
    run = match.group(0)
    if not re.search(r"[A-Za-z0-9]", run):
        return run  # A line of dashes.
    if re.search(r"[+=]", run):
        return "[long-value]"
    parts = [p for p in run.split("/") if p]
    # Short names and short words skip the vowel test, so a run made only of them (a key cut into short chunks,
    # dashed 4-letter groups) gets only the name test: the path rule needs one word over 4 letters.
    if looks_like_name(run) or ("/" in run and any(len(w) > 4 for p in parts for w in re.split(r"[_-]", p))
                                and all(map(path_part, parts))):
        return run
    return "[long-value]"


LONG_RUN_RE = re.compile(r"[A-Za-z0-9+/=_-]{24,}")  # 24: GitLab, Slack and npm tokens can be that short.


def mask(text):
    """The coder gate's mask: the named rules, then every run of 24 or more key characters that does not read as
    names becomes [long-value]. The gate shows file paths and test names, so it judges a run before hiding it."""
    for pattern, replacement in MASKS:
        text = pattern.sub(replacement, text)
    return LONG_RUN_RE.sub(mask_long, text)


def tool_long_value(match):
    return "[github-token]" if GITHUB_TOKEN[0].fullmatch(match.group(0)) else "[long-value]"


# The list the AWS, GitHub and vault tools each carried before they shared this file, with its patterns as they
# were. Its gaps take a newline, so a value on the line below its name is masked (YAML's `password:` then the
# value), and every run of 40 or more key characters goes without being judged. 40, not the gate's 24: a 32-hex
# task ID and a 36-character request ID stay readable, also after `request_id=`, because `=` only ends a run here.
# The GitHub and vault lists also had the GitHub-token rule ahead of the long run. Here the long run goes first
# and whole, as in the AWS list, and is named [github-token] when it is exactly one.
TOOL_MASKS = [
    AWS_KEY,
    JWT,
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 [token]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|cookie)"
                r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+"), r"\1\2[masked]"),
    (re.compile(r"[A-Za-z0-9+/_-]{40,}={0,2}"), tool_long_value),
]


# Account IDs and ARNs identify the owner's AWS account, and the model does not need them to explain an alarm. With
# HERMES_MASK_IDENTIFIERS=1 they are replaced after every secret rule has run, so a placeholder never cuts a key's
# long run and shows the rest of it. An ARN keeps its service and region, and its resource type when the type is one
# of KNOWN_TYPES; the account and the resource name go. A bare resource name (`dev-api-5xx` in an alarm line) stays,
# because the bot passes it back to the next tool call.
KNOWN_TYPES = {"alarm", "service", "task", "task-definition", "cluster", "role", "user", "function", "log-group"}
ARN_HEAD = r"(aws[a-z-]*){0}([a-z0-9-]+){0}([a-z0-9-]*){0}(\d{{12}}|){0}"
# The resource runs to a delimiter. A placeholder an earlier rule left inside it ([long-value], [masked]) is part of
# it, so the rest of the name goes with it. In an encoded ARN, an encoded quote, ampersand or comma ends it.
ARN_NAME = r"(?:[^\s\"',;<>)\[\]}&]|\[[a-z-]+\])+"
# `[long-value]:aws:` is an ARN whose "arn" ran into a path and was cut by the 40-character rule.
ARN_RE = re.compile(r"(?:arn|\[long-value\]):" + ARN_HEAD.format(":") + "(" + ARN_NAME + ")")
# The colons of an encoded ARN are %3A, and %253A when it was encoded twice.
ARN_ENCODED_RE = re.compile("arn%(?:25)?3A" + ARN_HEAD.format("%(?:25)?3A")
                            + "(" + ARN_NAME.replace("(?:[^", "(?:(?!%(?:22|26|27|29|2C|3B|3C|3E))[^", 1) + ")", re.I)
# Any run of exactly 12 digits, so `acct123456789012` and `%3A123456789012` go too; the last group of a UUID stays.
# The digit that ends an escape (`%20`, `%2520`, `*20`, `\x20`, `\u0020`) does not count as part of the run. This is a
# privacy aid and not a security boundary: an account ID is not a secret, and an exotic encoding may still show one.
ACCOUNT_RE = re.compile(r"(?:(?<![0-9])|(?<=%[0-9A-Fa-f]{2})|(?<=%25[0-9A-Fa-f]{2})|(?<=[*$][0-9A-Fa-f]{2})|(?<=\\[xX][0-9A-Fa-f]{2})"
                        r"|(?<=\\u[0-9A-Fa-f]{4})|(?<=\\U[0-9A-Fa-f]{8}))"
                        r"(?<![0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-)\d{12}(?![0-9])")


def arn_resource(service, resource):
    kind = re.match(r"([^:/]+)([:/])", resource)
    return f"{kind.group(1)}{kind.group(2)}[name]" if kind and kind.group(1) in KNOWN_TYPES and service != "s3" \
        else "[name]"


def hide_arn(sep):
    def hide(match):
        partition, service, region, account, resource = match.groups()
        return sep.join(["arn", partition, service, region, "[account]" if account else "", arn_resource(service, resource)])
    return hide


def mask_identifiers(text):
    text = ARN_RE.sub(hide_arn(":"), text)
    return ACCOUNT_RE.sub("[account]", ARN_ENCODED_RE.sub(hide_arn("%3A"), text))


def identifiers_masked():
    return os.environ.get("HERMES_MASK_IDENTIFIERS") == "1"


def mask_secrets(text):
    for pattern, replacement in TOOL_MASKS:
        text = pattern.sub(replacement, text)
    for pattern, replacement in MASKS:
        text = pattern.sub(hidden_value if replacement is masked_value else replacement, text)
    return text


def mask_tool_output(text):
    """The tools' mask: TOOL_MASKS, then the named rules (mask_secrets). The old list runs first and whole, so
    everything the tools masked before is already a placeholder when the named rules add theirs (DB_PASSWORD=, a
    flag's value, a password in a URL, a Claude token). A [long-value] here was made in this pass, so a value that
    starts with one is masked whole: `--token <40 characters>:hunter2` must not show `hunter2`.
    With HERMES_MASK_IDENTIFIERS=1 the account IDs and ARNs go after that, so a placeholder never cuts a key, and
    mask_secrets runs once more: a placeholder next to a word (`123456789012Bearer x`) makes a word boundary the
    first pass did not see. The second pass only reads text the first one left."""
    text = mask_secrets(text)
    return mask_secrets(mask_identifiers(text)) if identifiers_masked() else text
