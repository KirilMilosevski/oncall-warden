"""What every module of the coder gate uses: the error type, the text and git helpers, and the Claude-token
backstop. Every other module imports this one before hermes_mask or hermes_gate, so the path below is set first."""
import os
import re
import subprocess
import sys
import unicodedata

# hermes_mask.py and hermes_gate.py live beside this file on the server, in generic/lib in the repo. The install
# folder is root-owned (coder-setup.sh), so no other user can put a module there.
_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "hermes_mask.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "lib"))

# A Claude login token (sk-ant-oat01-…, sk-ant-ort01-…) or API key. Only a plain copy is caught: a backstop.
SECRET_RE = re.compile(rb"sk-ant-[a-z]{3}[0-9]{2}-[A-Za-z0-9_-]{20,}")


class Problem(Exception):
    """A failure whose text is safe and useful to show the owner."""


def refuse(rule, detail):
    raise Problem(f"Refused by rule '{rule}': {detail}")


def clean(text, cap, lines=False):
    """Plain text for the owner and for GitHub: control and format characters out, length capped."""
    out = []
    for char in str(text):
        category = unicodedata.category(char)
        if char == "\n" and lines:
            out.append(char)
        elif char in "\n\r\t":
            out.append(" ")
        elif category[0] != "C" and category not in ("Zl", "Zp"):
            out.append(char)
    return "".join(out).strip()[:cap]


def utf16_cap(text, limit):
    """Cuts text to `limit` UTF-16 units, the way Telegram counts, so emoji cannot push a report over."""
    units = text.encode("utf-16-le")
    return text if len(units) <= 2 * limit else units[:2 * limit].decode("utf-16-le", "ignore")


def git(repo, *args, env=None):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, encoding="utf-8",
                          errors="replace", timeout=120, env=env)
