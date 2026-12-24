import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from directadmin_health_check.backup_check import check_backup
from directadmin_health_check.config import BackupTarget

NOW = 1_900_000_000
MIB = 1024 * 1024


class CheckBackupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def add(self, name, age_hours=1.0, size=2 * MIB):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as handle:
            handle.truncate(size)
        os.utime(path, (NOW - age_hours * 3600,) * 2)
        return path

    def check(self, **overrides):
        values = dict(
            name="backups",
            path=str(self.root),
            patterns=("*.tar.gz",),
            recursive=False,
            max_age_hours=26,
            min_size_mb=1,
        )
        return check_backup(BackupTarget(**{**values, **overrides}), now=NOW)

    def test_fresh_backup(self):
        self.add("old.tar.gz", age_hours=100)
        latest = self.add("new.tar.gz", age_hours=2)
        result = self.check()
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.details["latest_file"], str(latest))
        self.assertEqual(result.details["age_hours"], 2.0)
        self.assertEqual(result.details["size_bytes"], 2 * MIB)
        self.assertEqual(result.details["files_matched"], 2)

    def test_stale_backup(self):
        self.add("a.tar.gz", age_hours=26.5)
        result = self.check()
        self.assertEqual(result.status, "critical")
        self.assertIn("older than 26h", result.message)

    def test_small_latest_backup_is_not_hidden_by_a_good_older_one(self):
        self.add("good.tar.gz", age_hours=5)
        self.add("truncated.tar.gz", age_hours=1, size=100)
        result = self.check()
        self.assertEqual(result.status, "critical")
        self.assertIn("smaller than 1 MiB", result.message)

    def test_limits_are_inclusive(self):
        self.add("a.tar.gz", age_hours=26, size=MIB)
        self.assertEqual(self.check().status, "ok")

    def test_patterns(self):
        self.add("notes.txt")
        self.assertIn("no matching", self.check().message)
        self.add("db.sql.gz")
        self.assertEqual(self.check(patterns=("*.tar.gz", "*.sql.gz")).status, "ok")

    def test_recursive(self):
        self.add("daily/a.tar.gz")
        self.assertEqual(self.check().status, "critical")
        self.assertEqual(self.check(recursive=True).status, "ok")

    def test_directories_and_dangling_symlinks_are_ignored(self):
        (self.root / "dir.tar.gz").mkdir()
        (self.root / "link.tar.gz").symlink_to(self.root / "gone")
        self.assertIn("no matching", self.check().message)

    def test_missing_directory(self):
        result = self.check(path=str(self.root / "missing"))
        self.assertEqual(result.status, "critical")
        self.assertIn("not found", result.message)

    def test_future_timestamp(self):
        self.add("a.tar.gz", age_hours=-48)
        result = self.check()
        self.assertEqual(result.status, "warning")
        self.assertIn("future", result.message)

    def test_unreadable_entries_are_reported(self):
        self.add("a.tar.gz")
        self.add("b.tar.gz")
        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            if str(path).endswith("b.tar.gz"):
                raise PermissionError(13, "Permission denied")
            return real_stat(path, *args, **kwargs)

        with mock.patch("os.stat", side_effect=fake_stat):
            result = self.check()
        self.assertEqual(result.status, "warning")
        self.assertIn("Permission denied", result.message)

    def test_non_utf8_file_name(self):
        path = os.fsencode(str(self.root)) + b"/\xff.tar.gz"
        try:
            with open(path, "wb") as handle:
                handle.truncate(2 * MIB)
        except OSError:
            self.skipTest("filesystem requires UTF-8 names")
        os.utime(path, (NOW, NOW))
        self.check().details["latest_file"].encode("utf-8")  # must not raise

    def test_check_is_read_only(self):
        self.add("sub/a.tar.gz")

        def snapshot():
            return [
                (str(path), path.stat().st_mtime_ns, path.stat().st_ctime_ns, path.stat().st_mode)
                for path in sorted(self.root.rglob("*"))
            ]

        before = snapshot()
        with mock.patch("builtins.open", side_effect=AssertionError("opened a backup")):
            self.assertEqual(self.check(recursive=True).status, "ok")
        self.assertEqual(snapshot(), before)
