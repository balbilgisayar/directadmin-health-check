"""Disk space and inode usage check."""

import os
from typing import Optional

from .config import DiskTarget
from .models import CRITICAL, OK, WARNING, CheckResult, worst


def _percent(used: int, available: int) -> Optional[float]:
    total = used + available
    return round(100.0 * used / total, 1) if total > 0 else None


def _level(percent: Optional[float], warning: float, critical: float) -> str:
    if percent is None:
        return OK
    if percent >= critical:
        return CRITICAL
    return WARNING if percent >= warning else OK


def check_disk(target: DiskTarget) -> CheckResult:
    details = {
        "path": target.path,
        "total_bytes": None,
        "available_bytes": None,
        "used_percent": None,
        "inodes_total": None,
        "inodes_available": None,
        "inodes_used_percent": None,
    }

    def result(status: str, message: str) -> CheckResult:
        return CheckResult("disk", target.path, status, message, details)

    try:
        stats = os.statvfs(target.path)
    except OSError as exc:
        return result(CRITICAL, "cannot read filesystem: {}".format(exc.strerror))
    if target.require_mount and not os.path.ismount(target.path):
        return result(CRITICAL, "not a mount point (filesystem not mounted?)")

    # Same formula as df: blocks reserved for root count as unavailable.
    space = _percent(stats.f_blocks - stats.f_bfree, stats.f_bavail)
    details["total_bytes"] = stats.f_blocks * stats.f_frsize
    details["available_bytes"] = stats.f_bavail * stats.f_frsize
    details["used_percent"] = space

    inodes = None
    if stats.f_files > 0:  # btrfs and some network filesystems report 0
        inodes = _percent(stats.f_files - stats.f_ffree, stats.f_favail)
        details["inodes_total"] = stats.f_files
        details["inodes_available"] = stats.f_favail
        details["inodes_used_percent"] = inodes

    status = worst(
        (
            _level(space, target.warning_percent, target.critical_percent),
            _level(inodes, target.inode_warning_percent, target.inode_critical_percent),
        )
    )
    message = "space {} used, {:.1f} GiB free; inodes {}".format(
        "n/a" if space is None else "{:.1f}%".format(space),
        details["available_bytes"] / 1024**3,
        "n/a" if inodes is None else "{:.1f}% used".format(inodes),
    )
    return result(status, message)
