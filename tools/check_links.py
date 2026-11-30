#!/usr/bin/env python3
"""List the relative links and images in Markdown files that point at a missing file or a missing heading.

    tools/check_links.py <root>

One line per broken link: file, line, target. A #anchor is checked when it points into a Markdown file, against
GitHub's heading names and <a id="..."> tags. Web links are not followed, and fenced code blocks are skipped.
Exit 0 when none are broken, 3 when some are. Python itself exits 1 on a crash, so a caller can tell the two apart.
"""

import re
import sys
from pathlib import Path
from urllib.parse import unquote

LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HEADING = re.compile(r" {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$")
TAG_ID = re.compile(r"<a\s+(?:id|name)=\"([^\"]+)\"")


def prose(md):
    """The numbered lines of a Markdown file that are outside fenced code blocks."""
    in_fence = False
    for number, line in enumerate(md.read_text(errors="replace").splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        if not in_fence:
            yield number, line


def anchors(md):
    """The anchors GitHub gives a file: each heading lowercased, punctuation removed, spaces as hyphens."""
    found, seen = set(), {}
    for _, line in prose(md):
        found.update(TAG_ID.findall(line))
        heading = HEADING.match(line)
        if not heading:
            continue
        text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading.group(1))
        slug = re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(f"{slug}-{count}" if count else slug)
    return found


def broken(root):
    root = Path(root).resolve()
    out = []
    for md in sorted(root.rglob("*.md")):
        if ".git" in md.relative_to(root).parts:
            continue
        for number, line in prose(md):
            for target in LINK.findall(line):
                if re.match(r"[a-z][a-z0-9+.-]*:", target) or target.startswith("<"):
                    continue
                path, _, anchor = target.partition("#")
                linked = md.parent / path if path else md
                missing = not linked.exists()
                if not missing and anchor and linked.suffix == ".md" and linked.is_file():
                    missing = unquote(anchor) not in anchors(linked)
                if missing:
                    out.append((md.relative_to(root).as_posix(), number, target))
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    found = broken(sys.argv[1])
    for md, number, target in found:
        print(f"{md}:{number}: {target}")
    sys.exit(3 if found else 0)
