"""Symbolic links and junctions for tests.

A test about links makes them here, never with `os.symlink` directly
(tests/test_support_links.py checks that). The helpers skip a test only
where links cannot be made:

- Windows without the symbolic link privilege: `os.symlink` raises an
  OSError whose `winerror` is 1314 (ERROR_PRIVILEGE_NOT_HELD). A standard
  account has no such privilege; Developer Mode or an elevated prompt
  grants it;
- a platform without `os.symlink` (NotImplementedError).

Every other error is raised, so a link test that cannot make its link for
another reason fails instead of skipping. Junctions need no privilege on
Windows, so `junction_or_skip` skips only off Windows or when `_winapi`
lacks `CreateJunction`.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from ulak.platform import paths

# ERROR_PRIVILEGE_NOT_HELD: the account may not create symbolic links.
ERROR_PRIVILEGE_NOT_HELD = 1314


def _target(target: str | Path) -> str | Path:
    # A relative Windows link with forward slashes does not resolve in
    # every API; give it the separator Windows writes.
    if isinstance(target, str) and sys.platform == "win32":
        return target.replace("/", "\\")
    return target


def try_symlink(target: str | Path, link: Path, *, is_dir: bool = False) -> bool:
    """Make `link` point to `target`; False only where links cannot be made.

    The link's parent directory is created first. Raises any OSError other
    than WinError 1314.
    """
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(_target(target), link, target_is_directory=is_dir)
    except NotImplementedError:
        return False
    except OSError as exc:
        if getattr(exc, "winerror", None) == ERROR_PRIVILEGE_NOT_HELD:
            return False
        raise
    return True


def symlink_or_skip(
    test: unittest.TestCase, target: str | Path, link: Path, *, is_dir: bool = False
) -> None:
    """Make `link` point to `target`, or skip `test` where links cannot be made."""
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(_target(target), link, target_is_directory=is_dir)
    except NotImplementedError as exc:
        test.skipTest(f"no symbolic links on this platform: {exc}")
    except OSError as exc:
        if getattr(exc, "winerror", None) == ERROR_PRIVILEGE_NOT_HELD:
            test.skipTest(f"no symbolic link privilege (WinError 1314): {exc}")
        raise


def junction_or_skip(test: unittest.TestCase, target: Path, link: Path) -> None:
    """Make the NTFS junction `link` to the directory `target` (Windows only)."""
    if sys.platform != "win32":
        test.skipTest("junctions are Windows only")
    try:
        import _winapi

        create = _winapi.CreateJunction
    except (ImportError, AttributeError) as exc:
        test.skipTest(f"cannot create a junction here: {exc}")
    # The target stays unprefixed: CreateJunction prepends \??\ itself.
    create(os.path.abspath(target), paths._add_long_prefix(os.path.abspath(link)))


def dir_link_or_skip(test: unittest.TestCase, target: Path, link: Path) -> None:
    """A directory link: a symbolic link on POSIX, a junction on Windows."""
    if sys.platform == "win32":
        junction_or_skip(test, target, link)
    else:
        symlink_or_skip(test, target, link, is_dir=True)
