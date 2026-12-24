import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from directadmin_health_check.config import DiskTarget
from directadmin_health_check.disk_check import check_disk


def make_target(path="/data", **overrides):
    values = dict(
        path=path,
        require_mount=False,
        warning_percent=80,
        critical_percent=90,
        inode_warning_percent=80,
        inode_critical_percent=90,
    )
    return DiskTarget(**{**values, **overrides})


def fake_statvfs(used=10, reserved=0, inodes_used=10, inodes=100):
    return SimpleNamespace(
        f_frsize=4096,
        f_blocks=100,
        f_bfree=100 - used,
        f_bavail=100 - used - reserved,
        f_files=inodes,
        f_ffree=inodes - inodes_used if inodes else 0,
        f_favail=inodes - inodes_used if inodes else 0,
    )


class CheckDiskTests(unittest.TestCase):
    def check(self, target=None, **stats):
        with mock.patch("os.statvfs", return_value=fake_statvfs(**stats)):
            return check_disk(target or make_target())

    def test_space_thresholds(self):
        for used, status in ((79, "ok"), (80, "warning"), (89, "warning"), (90, "critical")):
            with self.subTest(used=used):
                self.assertEqual(self.check(used=used).status, status)

    def test_inode_thresholds(self):
        for used, status in ((79, "ok"), (80, "warning"), (90, "critical")):
            with self.subTest(used=used):
                self.assertEqual(self.check(inodes_used=used).status, status)

    def test_worst_of_space_and_inodes_wins(self):
        self.assertEqual(self.check(used=85, inodes_used=95).status, "critical")

    def test_reserved_blocks_are_not_available(self):
        # 76 used of 95 usable is 80 %, matching df.
        result = self.check(used=76, reserved=5)
        self.assertEqual(result.details["used_percent"], 80.0)
        self.assertEqual(result.status, "warning")

    def test_filesystem_without_inode_counts(self):
        result = self.check(inodes=0)
        self.assertEqual(result.status, "ok")
        self.assertIsNone(result.details["inodes_used_percent"])
        self.assertIn("inodes n/a", result.message)

    def test_real_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            target = make_target(
                directory,
                warning_percent=100,
                critical_percent=100,
                inode_warning_percent=100,
                inode_critical_percent=100,
            )
            self.assertGreater(check_disk(target).details["total_bytes"], 0)

    def test_missing_path(self):
        with tempfile.TemporaryDirectory() as directory:
            result = check_disk(make_target(directory + "/missing"))
        self.assertEqual(result.status, "critical")
        self.assertIn("No such file", result.message)

    def test_require_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.check(make_target(directory, require_mount=True))
        self.assertEqual(result.status, "critical")
        self.assertIn("not a mount point", result.message)
