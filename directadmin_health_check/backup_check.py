"""Backup freshness and size check. Only stats files; never opens them."""

import os
import stat
import time
from fnmatch import fnmatchcase
from typing import Iterator, List, Optional, Tuple

from .config import BackupTarget
from .models import CRITICAL, OK, WARNING, CheckResult

_MIB = 1024 * 1024
_CLOCK_SKEW_SECONDS = 300


def _candidates(target: BackupTarget, errors: List[OSError]) -> Iterator[Tuple[str, os.stat_result]]:
    """Yield matching regular files, collecting anything unreadable in errors."""
    for root, directories, files in os.walk(target.path, onerror=errors.append):
        if not target.recursive:
            directories.clear()
        for name in files:
            if not any(fnmatchcase(name, pattern) for pattern in target.patterns):
                continue
            path = os.path.join(root, name)
            try:
                info = os.stat(path)
            except FileNotFoundError:
                continue  # rotated away while scanning, or a dangling symlink
            except OSError as exc:
                errors.append(exc)
                continue
            if stat.S_ISREG(info.st_mode):
                yield path, info


def check_backup(target: BackupTarget, now: Optional[float] = None) -> CheckResult:
    details = {
        "path": target.path,
        "latest_file": None,
        "modified_at": None,
        "age_hours": None,
        "size_bytes": None,
        "files_matched": 0,
    }

    def result(status: str, message: str) -> CheckResult:
        return CheckResult("backup", target.name, status, message, details)

    if not os.path.isdir(target.path):
        return result(CRITICAL, "directory not found or not accessible")

    errors: List[OSError] = []
    latest = None
    for path, info in _candidates(target, errors):
        details["files_matched"] += 1
        if latest is None or info.st_mtime > latest[1].st_mtime:
            latest = (path, info)

    unreadable = ""
    if errors:
        unreadable = "{} path(s) unreadable, first: {}".format(len(errors), errors[0].strerror)
    if latest is None:
        return result(CRITICAL, unreadable or "no matching backup files")

    path, info = latest
    age_seconds = (time.time() if now is None else now) - info.st_mtime
    age_hours = age_seconds / 3600
    # File names are arbitrary bytes on Linux; keep the report valid UTF-8.
    details["latest_file"] = os.fsencode(path).decode("utf-8", "replace")
    details["modified_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(info.st_mtime))
    details["age_hours"] = round(age_hours, 1)
    details["size_bytes"] = info.st_size

    summary = "latest is {:.1f}h old, {:.1f} MiB".format(max(age_hours, 0), info.st_size / _MIB)
    problems = []
    if age_hours > target.max_age_hours:
        problems.append("older than {:g}h".format(target.max_age_hours))
    if info.st_size < target.min_size_mb * _MIB:
        problems.append("smaller than {:g} MiB".format(target.min_size_mb))
    if problems:
        return result(CRITICAL, "{} ({})".format(summary, ", ".join(problems)))
    if age_seconds < -_CLOCK_SKEW_SECONDS:
        return result(WARNING, "latest file is dated in the future; age cannot be trusted")
    if unreadable:
        return result(WARNING, "{}; {}".format(summary, unreadable))
    return result(OK, summary)
