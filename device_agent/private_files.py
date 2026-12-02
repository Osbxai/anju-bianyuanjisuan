"""Owner-only files on POSIX and explicit owner ACLs on Windows."""

import functools
import os
import re
import subprocess
from pathlib import Path


@functools.lru_cache(maxsize=1)
def windows_user_sid():
    output = subprocess.check_output(["whoami.exe", "/user", "/fo", "csv", "/nh"], timeout=5)
    found = re.search(rb"S-\d(?:-\d+)+", output)
    if found is None:
        raise OSError("Cannot identify current Windows account for private storage")
    return found.group().decode("ascii")


def protect(path, directory=False):
    path = Path(path)
    if os.name != "nt":
        path.chmod(0o700 if directory else 0o600)
        return
    # Reset first: a directory created with mode 0700 can carry a protected DACL
    # whose inherited ACEs /inheritance:r cannot remove on its own.
    subprocess.run(
        ["icacls.exe", str(path), "/reset"],
        check=True,
        timeout=5,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    permission = "*" + windows_user_sid() + (":(OI)(CI)F" if directory else ":F")
    subprocess.run(
        ["icacls.exe", str(path), "/inheritance:r", "/grant:r", permission],
        check=True,
        timeout=5,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
