import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from directadmin_health_check.cli import main
from directadmin_health_check.models import CheckResult
from directadmin_health_check.report import build_report, render_table

CLI = "directadmin_health_check.cli."


class CLITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / "config.json"
        self.backups = self.root / "backups"
        self.backups.mkdir()
        self.write_config(
            {
                "ssl": {"domains": ["site.example"]},
                "backups": {"min_size_mb": 0, "directories": [str(self.backups)]},
            }
        )
        (self.backups / "a.tar.gz").write_bytes(b"data")
        self.set_ssl("ok")
        clean = {key: value for key, value in os.environ.items() if not key.startswith("DAHC_")}
        self.start(mock.patch.dict(os.environ, clean, clear=True))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def set_ssl(self, status):
        self.start(
            mock.patch(CLI + "check_ssl", return_value=CheckResult("ssl", "site.example", status, "msg"))
        )

    def write_config(self, data):
        self.config.write_text(json.dumps(data), encoding="utf-8")

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(["--config", str(self.config), *args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes(self):
        for status, expected in (("ok", 0), ("warning", 1), ("critical", 2)):
            with self.subTest(status):
                self.set_ssl(status)
                self.assertEqual(self.run_cli()[0], expected)

    def test_json_output(self):
        self.set_ssl("warning")
        code, out, err = self.run_cli("--json")
        report = json.loads(out)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(
            set(report),
            {
                "schema_version", "tool_version", "hostname", "generated_at",
                "status", "exit_code", "summary", "checks",
            },
        )
        self.assertEqual((report["schema_version"], report["status"], report["exit_code"]), (1, "warning", 1))
        self.assertEqual(report["summary"], {"total": 2, "ok": 1, "warning": 1, "critical": 0})
        self.assertEqual([check["type"] for check in report["checks"]], ["ssl", "backup"])
        for check in report["checks"]:
            self.assertEqual(set(check), {"type", "target", "status", "message", "details"})

    def test_only(self):
        self.set_ssl("critical")
        code, out, _ = self.run_cli("--only", "backup", "--json")
        self.assertEqual((code, len(json.loads(out)["checks"])), (0, 1))
        code, _, err = self.run_cli("--only", "disk")
        self.assertEqual(code, 3)
        self.assertIn("nothing configured", err)

    def test_quiet(self):
        self.assertEqual(self.run_cli("--quiet"), (0, "", ""))
        self.set_ssl("warning")
        self.assertIn("WARNING", self.run_cli("--quiet")[1])

    def test_errors_exit_3_with_empty_stdout(self):
        self.config.write_text("{", encoding="utf-8")
        code, out, err = self.run_cli("--json")
        self.assertEqual((code, out), (3, ""))
        self.assertIn("invalid JSON", err)
        self.assertEqual(self.run_cli("--bogus")[0], 3)

    def test_crashing_check_does_not_hide_the_others(self):
        self.start(mock.patch(CLI + "check_ssl", side_effect=RuntimeError("boom")))
        code, out, _ = self.run_cli("--json")
        checks = json.loads(out)["checks"]
        self.assertEqual(code, 2)
        self.assertIn("boom", checks[0]["message"])
        self.assertEqual(checks[1]["status"], "ok")

    def test_no_notification_without_flag(self):
        (self.root / ".env").write_text("DAHC_WEBHOOK_URL=https://hooks.example\n")
        self.set_ssl("critical")
        with mock.patch(CLI + "send_notifications") as send:
            self.run_cli()
        send.assert_not_called()

    def test_notify_reads_env_next_to_config_and_environment_wins(self):
        (self.root / ".env").write_text(
            "DAHC_WEBHOOK_URL=https://file.example\nDAHC_NOTIFY_ON=always\n"
        )
        os.environ["DAHC_WEBHOOK_URL"] = "https://real.example"
        with mock.patch(CLI + "send_notifications", return_value=[]) as send:
            self.assertEqual(self.run_cli("--notify")[0], 0)
        settings = send.call_args.args[0]
        self.assertEqual(settings.webhook.url, "https://real.example")
        self.assertEqual(settings.min_status, "ok")

    def test_notification_failure_exit_code(self):
        os.environ["DAHC_WEBHOOK_URL"] = "https://hooks.example"
        for status, expected in (("ok", 3), ("warning", 1), ("critical", 2)):
            with self.subTest(status), mock.patch(CLI + "send_notifications", return_value=["failed"]):
                self.set_ssl(status)
                code, _, err = self.run_cli("--notify")
                self.assertEqual(code, expected)
                self.assertIn("failed", err)

    def test_notify_without_channels(self):
        code, out, _ = self.run_cli("--notify")
        self.assertEqual((code, out), (3, ""))


class TableTests(unittest.TestCase):
    def test_alignment_and_summary(self):
        report = build_report(
            [CheckResult("ssl", "a.example", "ok", "fine"), CheckResult("disk", "/", "critical", "full")]
        )
        lines = render_table(report).splitlines()
        self.assertEqual(lines[0].index("MESSAGE"), lines[2].index("fine"))
        self.assertEqual(lines[0].index("MESSAGE"), lines[3].index("full"))
        self.assertIn("CRITICAL (1 ok, 0 warning, 1 critical)", lines[-1])

    def test_color(self):
        report = build_report([CheckResult("disk", "/", "ok", "fine")])
        self.assertNotIn("\033", render_table(report))
        self.assertIn("\033[32mOK", render_table(report, color=True))

    def test_control_characters_are_neutralised(self):
        report = build_report([CheckResult("ssl", "a", "critical", "bad\033[2J\nfake")])
        self.assertIn("bad?[2J?fake", render_table(report))
