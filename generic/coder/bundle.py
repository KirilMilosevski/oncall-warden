"""Checks the git bundle a job leaves, in a scratch repo this user owns, before anything is pushed."""
import fnmatch
import os
import posixpath
import re
import stat
import subprocess
from pathlib import Path

from common import SECRET_RE, clean, git, refuse

MAX_BUNDLE = 20 * 1024 * 1024
MAX_COMMITS = 20
# CI runs what is under .github/ (workflows, composite actions) with the repo's secrets, on the gate's push.
GITHUB_DIR = ".github"
MAX_NAMES = 20000  # Touched paths, or names reached through symlinks, that one check reads.
MAX_UNPACKED = 64 * 1024 * 1024  # All new objects together, unpacked. The gate's unit has 256 MB.
MAX_LINK_HOPS = 40  # Linux gives up after 40 too.


def protecting(path, patterns):
    """The first pattern that matches `path` or a folder above it, so `.husky` covers `.husky/pre-commit`."""
    parts = path.lower().split("/")
    names = ["/".join(parts[:count]) for count in range(1, len(parts) + 1)]
    return next((pattern for pattern in patterns for name in names if fnmatch.fnmatchcase(name, pattern)), None)


def lands(path, links, passed=None):
    """The repo path that `path` leads to, following every symlink on the way and the last name itself, the
    way the kernel would. `links` maps every symlink in the tree to its target. None if the walk leaves the
    repo, meets an absolute target, or takes more than MAX_LINK_HOPS links (a loop). Each link the walk
    follows is added to the list `passed`."""
    where, steps, hops = [], path.split("/"), 0
    while steps:
        part = steps.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not where:
                return None
            where.pop()
            continue
        where.append(part)
        hop = links.get("/".join(where))
        if hop is not None:
            hops += 1
            if passed is not None:
                passed.append("/".join(where))
            if hops > MAX_LINK_HOPS or hop.startswith("/"):
                return None
            where.pop()  # A link's target is relative to the folder that holds it.
            steps = hop.split("/") + steps
    return "/".join(where)


def escapes(path, target, links=None):
    """True if the symlink at `path` could lead outside the repo (`s -> .` with `t -> s/..` leads to the
    repo's parent). An absolute target, or a loop, counts as leading outside."""
    return target.startswith("/") or lands(f"{posixpath.dirname(path)}/{target}", links or {}) is None


def protected_names(files, links, patterns):
    """Every name in one tree that a pattern protects, as {name: (the file it lands on, the links on the way)}.

    The names are the ones a reader such as CI can open, so they include names that exist only through a
    symlink: with `.github/actions -> ../ci`, the file `ci/setup/action.yml` is also
    `.github/actions/setup/action.yml`. The walk goes down from the root and follows links the way the kernel
    would. A folder is skipped only when no pattern could match a name inside it. A name that leaves the
    repo lands on None. A name more than MAX_LINK_HOPS links deep, a loop among them, is refused if a pattern
    protects it and skipped if none does: the kernel opens neither, so only the protected one is worth a
    refusal. Names reached through a link are counted, since links can multiply them without end.
    """
    children = {}
    for name in files:
        parts = name.split("/")
        for count, part in enumerate(parts):
            children.setdefault("/".join(parts[:count]), set()).add(part)
    heads = [re.split(r"[*?\[]", pattern, maxsplit=1)[0] for pattern in patterns]  # The text before any wildcard.
    names, stack, read = {}, [("", "", ())], 0
    while stack:
        seen, real, passed = stack.pop()
        for child in children.get(real, ()):
            name, at, via = f"{seen}/{child}".lstrip("/"), f"{real}/{child}".lstrip("/"), list(passed)
            inside, prefix = protecting(name, patterns), name.lower() + "/"
            if not inside and not any(head.startswith(prefix) or prefix.startswith(head) for head in heads):
                continue
            if at in links:
                at = lands(at, links, via)
            if len(via) > MAX_LINK_HOPS:
                if inside:
                    refuse("protected paths", f"{clean(name, 80)} is protected and loops, or is over "
                                              f"{MAX_LINK_HOPS} symlinks deep.")
                continue
            read += bool(via)
            if read > MAX_NAMES:
                refuse("protected paths", f"the repo's symlinks give over {MAX_NAMES} names that a pattern could "
                                          "match, too many to check.")
            if at in children:
                stack.append((name, at, tuple(via)))
            elif inside:
                names[name] = (at, frozenset(via))
    return names


def through_link(path, target, links):
    """True if the walk from `path` to `target` passes through any symlink in `links` on the way.
    The walk ends where it leaves the repo: past that, the names are not repo paths."""
    if target.startswith("/"):
        return False
    where = posixpath.dirname(path).split("/") if posixpath.dirname(path) else []
    for part in target.split("/")[:-1]:
        if part == "..":
            if not where:
                return False
            where.pop()
        elif part not in ("", "."):
            where.append(part)
            if "/".join(where) in links:
                return True
    return False


def out(repo, *args, data=None):
    """A check's git output. Any failure refuses the bundle: an out-of-memory kill leaves partial output,
    and a check that ran on part of the data must not pass."""
    if data is None:
        done = git(repo, *args)
    else:
        done = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True, timeout=120)
    if done.returncode:
        refuse("git check", f"git {args[0]} failed while checking the bundle.")
    return done.stdout


def outside_links(repo, rev, every=False):
    """The symlinks in `rev`'s tree that could lead outside the repo, as {path: target}; all of them with `every`.

    A name or target git cannot give as clean UTF-8, a NUL or an over-long target is refused: decoding
    would make two names one, and the kernel reads a target only up to a NUL.
    """
    entries = [e.split("\t", 1) for e in out(repo, "ls-tree", "-r", "-z", rev).split("\0") if e]
    blobs = {path: meta.split()[2] for meta, path in entries if meta.startswith("120000 ")}
    targets = {path: out(repo, "cat-file", "blob", blob) for path, blob in blobs.items()}
    for path, target in targets.items():
        if "\ufffd" in path + target or "\0" in target or len(target.encode()) > 4096:
            refuse("no outside symlinks", f"{clean(path, 80)} has a name or target the gate cannot check.")
    return targets if every else {path: target for path, target in targets.items() if escapes(path, target, targets)}


def check_bundle(mirror, base_sha, branch, bundle, scratch, base_ref=None, protected=()):
    """Returns the scratch repo, tip, commit count and changed paths of a bundle that passes every rule.

    The bundle is copied once, from a descriptor that is not a symlink, so it cannot change after the
    checks. The scratch repo is fresh and holds only the mirror's main, the base ref of a CI fix (the
    pull request's head) and the bundle. Every rule applies to the job's own commits, from the base on.
    `protected` is the owner's list of patterns for this repo that no commit may touch, on top of .github/.
    """
    scratch = Path(scratch)
    scratch.mkdir(parents=True)
    copy, repo = scratch / "in.bundle", scratch / "repo.git"
    try:
        fd = os.open(bundle, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        refuse("bundle present", "the job left no bundle, or it is not a plain file.")
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            refuse("bundle present", "the bundle is not a plain file.")
        raw = handle.read(MAX_BUNDLE + 1)
    if len(raw) > MAX_BUNDLE:
        refuse("bundle size", f"the bundle is over {MAX_BUNDLE // 2**20} MB.")
    copy.write_bytes(raw)
    subprocess.run(["git", "init", "-q", "--bare", str(repo)], check=True, capture_output=True, timeout=60)
    refspecs = ["+refs/heads/main:refs/heads/main"] + ([f"+{base_ref}:{base_ref}"] if base_ref else [])
    if git(repo, "fetch", "-q", "--no-tags", str(mirror), *refspecs).returncode \
            or git(repo, "cat-file", "-e", f"{base_sha}^{{commit}}").returncode:
        refuse("base commit", "the approved base commit is not in the mirror.")
    if git(repo, "bundle", "verify", str(copy)).returncode:
        refuse("bundle verify", "git cannot verify the bundle against the base commit.")
    heads = [line.split(" ", 1) for line in out(repo, "bundle", "list-heads", str(copy)).splitlines()]
    if [h[1:] for h in heads] != [[f"refs/heads/{branch}"]]:
        refuse("one branch only", f"the bundle must hold exactly refs/heads/{branch}.")
    # Git before 2.48 skips transfer.fsckObjects on a fetch from a bundle, so the bundle's own pack, the
    # part after the header's blank line, is checked first. Only the bundle's objects are checked, never main's.
    pack = raw[raw.index(b"\n\n") + 2:] if b"\n\n" in raw else b""
    checked = subprocess.run(["git", "-C", str(repo), "index-pack", "--stdin", "--fix-thin", "--strict"], input=pack,
                             capture_output=True, timeout=120)
    if checked.returncode:
        refuse("fsck", "git found a malformed object in the bundle.")
    if git(repo, "-c", "transfer.fsckObjects=true", "fetch", "-q", "--no-tags", str(copy),
           f"refs/heads/{branch}:refs/heads/{branch}").returncode:
        refuse("bundle verify", "git cannot fetch the branch from the bundle.")
    tip = out(repo, "rev-parse", f"refs/heads/{branch}").strip()
    if git(repo, "merge-base", "--is-ancestor", base_sha, tip).returncode:
        refuse("based on the approved commit", "the branch does not descend from the base commit.")
    span = f"{base_sha}..{tip}"
    commits = int(out(repo, "rev-list", "--count", span))
    if commits > MAX_COMMITS:
        refuse("commit count", f"{commits} commits; the limit is {MAX_COMMITS}.")
    if out(repo, "rev-list", "--min-parents=2", "--count", span).strip() != "0":
        refuse("no merge commits", "a merge commit can hide changes from the per-commit checks.")
    # Every commit, not the final diff, so a workflow added and then removed is still caught.
    # Without rename detection, a rename lists both its old and new path.
    touched = {path.lstrip("\n") for path in
               out(repo, "log", "--format=", "--name-only", "--no-renames", "-z", span).split("\0")} - {""}
    if len(touched) > MAX_NAMES:
        refuse("protected paths", f"the commits touch over {MAX_NAMES} paths, too many to check.")
    patterns = (GITHUB_DIR, *protected)
    tip_links = outside_links(repo, tip, every=True)
    # A protected name can change without a commit touching it: a symlink on the way to it is changed, or
    # the file it lands on is. So each protected name is read in the base and in the tip, links followed.
    before, after = (protected_names([name for name in out(repo, "ls-tree", "-r", "-z", "--name-only", rev).split("\0")
                                      if name], links, patterns)
                     for rev, links in ((base_sha, outside_links(repo, base_sha, every=True)), (tip, tip_links)))
    moved = set()
    for name in before.keys() | after.keys():
        old, new = before.get(name), after.get(name)
        if old is None or new is None or old[0] != new[0] or any(at in touched or via & touched for at, via in (old, new)):
            moved.add(name)
    for path in sorted(touched | moved):
        pattern = protecting(path, patterns)
        how = "touches" if path in touched else "changes, through a symlink,"
        if pattern == GITHUB_DIR:
            refuse(GITHUB_DIR, f"a commit {how} {clean(path, 80)}.")
        if pattern:
            refuse("protected paths", f"a commit {how} {clean(path, 80)}, which the owner's list for this repo "
                                      f"protects ({clean(pattern, 80)}).")
    # Every new object, so a login token in any commit, message or file is caught, even one removed again.
    # Sizes first: a small bundle can unpack to gigabytes, and the gate must not run out of memory.
    objects = out(repo, "rev-list", "--objects", "--no-object-names", span).encode()
    sizes = out(repo, "cat-file", "--batch-check=%(objectsize)", data=objects).split()
    if len(sizes) != objects.count(b"\n") or sum(int(size) for size in sizes) > MAX_UNPACKED:
        refuse("bundle size", f"the new objects unpack to over {MAX_UNPACKED // 2**20} MB.")
    contents = out(repo, "cat-file", "--batch", data=objects)
    if SECRET_RE.search(contents):
        refuse("no Claude tokens", "a commit holds something shaped like a Claude login token or API key.")
    # Every symlink in the tip, not only changed ones: a new link can make an old one lead outside.
    # A link that already led outside in the approved base, with the same target, is the repo's own and is
    # let through, but only if it leads out on its own path: one that passes through another link could be
    # sent somewhere else by changing that link.
    already = outside_links(repo, base_sha)
    for path, target in outside_links(repo, tip).items():
        if already.get(path) != target or through_link(path, target, tip_links):
            refuse("no outside symlinks", f"{clean(path, 80)} is a symlink that points outside the repo.")
    files = []
    changes = out(repo, "diff", "--raw", "--full-index", "-z", "--no-renames", base_sha, tip).split("\0")
    for meta, path in zip(changes[0::2], changes[1::2]):
        mode = meta.split()[1]
        if mode == "160000":
            refuse("no submodules", f"{clean(path, 80)} is a submodule.")
        files.append(path)
    return {"repo": repo, "tip": tip, "commits": commits, "files": files}
