"""Hands a finished note to the notes gate: whole, readable, and in one rename.

The gate takes every file it finds in an inbox and deletes it, so a note must appear complete. It is written in a
folder of its own inside the inbox (the gate ignores folders) and renamed out. The folder has to be in the inbox
itself: the gateway's unit has the inbox as a mount of its own (ProtectSystem=strict with ReadWritePaths), so a
rename from the bot's home fails with EXDEV there. Standard library only.
"""
import errno
import os
import shutil
import tempfile
import time

STAGE_PREFIX = ".handover-"
STALE_SECONDS = 600  # a staging folder this old belongs to a run that was killed


def hand_over(inbox, name, data):
    """Writes data as inbox/<name>.md (644, one link). A note of that name still waiting is this one from an
    earlier run, so it is kept and False is returned; True means the note was handed over."""
    target = os.path.join(inbox, name + ".md")
    if os.path.lexists(target):
        return False
    _sweep(inbox)
    stage = tempfile.mkdtemp(dir=inbox, prefix=STAGE_PREFIX)  # created 700
    try:
        temp = os.path.join(stage, name)
        with open(temp, "wb") as f:
            f.write(data)
        os.chmod(temp, 0o644)  # the gate runs as another user
        os.replace(temp, target)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return True


def _sweep(inbox):
    """Removes staging folders a killed run left, so the gate does not count them as folders for ever."""
    try:
        entries = list(os.scandir(inbox))
    except OSError:
        return
    for entry in entries:
        try:
            if (entry.name.startswith(STAGE_PREFIX) and entry.is_dir(follow_symlinks=False)
                    and time.time() - entry.stat(follow_symlinks=False).st_mtime > STALE_SECONDS):
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError:
            continue


def failure_kind(error):
    """A short name for a failure that says what it was: the errno name for an OS error, else the type name."""
    code = getattr(error, "errno", None)
    return f"{type(error).__name__} {errno.errorcode[code]}" if code in errno.errorcode else type(error).__name__
