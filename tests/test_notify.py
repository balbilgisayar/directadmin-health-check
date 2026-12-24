import io
import json
import smtplib
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from directadmin_health_check.config import ConfigError
from directadmin_health_check.models import CheckResult
from directadmin_health_check.notify import (
    _NoRedirect,
    parse_settings,
    read_env_file,
    send_notifications,
)
from directadmin_health_check.report import build_report

EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"
WEBHOOK = {"DAHC_WEBHOOK_URL": "https://hooks.example/secret-path"}
EMAIL = {
    "DAHC_SMTP_HOST": "smtp.example",
    "DAHC_SMTP_USERNAME": "user",
    "DAHC_SMTP_PASSWORD": "hunter2",
    "DAHC_EMAIL_FROM": "from@example.com",
    "DAHC_EMAIL_TO": "a@example.com, b@example.com",
}


def make_report(status="critical", message="broken"):
    return build_report([CheckResult("disk", "/", status, message)])


class EnvFileTests(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(text, encoding="utf-8")
            return read_env_file(str(path))

    def test_parsing(self):
        values = self.read("# note\n\nA=1\nexport B = two \nC=\"x # y\"\nD='q'\nE=\nF=a=b#c\n")
        self.assertEqual(
            values, {"A": "1", "B": "two", "C": "x # y", "D": "q", "E": "", "F": "a=b#c"}
        )

    def test_malformed_line_is_not_echoed(self):
        with self.assertRaises(ConfigError) as caught:
            self.read("A=1\nmy-secret\n")
        self.assertIn(":2:", str(caught.exception))
        self.assertNotIn("my-secret", str(caught.exception))

    def test_example_file_parses_with_everything_disabled(self):
        with self.assertRaisesRegex(ConfigError, "needs DAHC_WEBHOOK_URL"):
            parse_settings(read_env_file(str(EXAMPLE)))


class SettingsTests(unittest.TestCase):
    def test_email_defaults(self):
        settings = parse_settings(EMAIL)
        self.assertEqual((settings.email.security, settings.email.port), ("starttls", 587))
        self.assertEqual(settings.email.recipients, ("a@example.com", "b@example.com"))
        self.assertIsNone(settings.webhook)

    def test_invalid_settings(self):
        for env in (
            {},
            {"DAHC_WEBHOOK_URL": "ftp://hooks.example"},
            {"DAHC_WEBHOOK_URL": "https://"},
            {**WEBHOOK, "DAHC_WEBHOOK_FORMAT": "xml"},
            {**WEBHOOK, "DAHC_NOTIFY_ON": "sometimes"},
            {**EMAIL, "DAHC_EMAIL_TO": ""},
            {**EMAIL, "DAHC_SMTP_PORT": "smtp"},
            {**EMAIL, "DAHC_SMTP_SECURITY": "tls13"},
        ):
            with self.subTest(env=env), self.assertRaises(ConfigError):
                parse_settings(env)


class WebhookTests(unittest.TestCase):
    def send(self, env, report, error=None):
        opener = mock.MagicMock()
        opener.open.side_effect = error
        with mock.patch("urllib.request.build_opener", return_value=opener) as build:
            errors = send_notifications(parse_settings(env), report)
        if build.called:
            build.assert_called_once_with(_NoRedirect)
        request = opener.open.call_args.args[0] if opener.open.called else None
        return errors, request

    def test_json_payload_is_the_report(self):
        report = make_report()
        errors, request = self.send({**WEBHOOK, "DAHC_WEBHOOK_TOKEN": "token"}, report)
        self.assertEqual(errors, [])
        self.assertEqual(json.loads(request.data), report)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer token")

    def test_chat_payloads(self):
        for name, key in (("slack", "text"), ("discord", "content")):
            with self.subTest(name):
                report = make_report(message="x" * 5000)
                _, request = self.send({**WEBHOOK, "DAHC_WEBHOOK_FORMAT": name}, report)
                payload = json.loads(request.data)
                self.assertEqual(list(payload), [key])
                self.assertIn("[CRITICAL] disk /", payload[key])
                self.assertLess(len(payload[key]), 4000 if name == "slack" else 2000)

    def test_minimum_status(self):
        for minimum, status, sent in (
            ("warning", "ok", False),
            ("warning", "warning", True),
            ("critical", "warning", False),
            ("critical", "critical", True),
            ("always", "ok", True),
        ):
            with self.subTest(minimum=minimum, status=status):
                _, request = self.send({**WEBHOOK, "DAHC_NOTIFY_ON": minimum}, make_report(status))
                self.assertEqual(request is not None, sent)

    def test_errors_do_not_leak_the_url(self):
        url = WEBHOOK["DAHC_WEBHOOK_URL"]
        http_error = urllib.error.HTTPError(url, 404, "nope", {}, io.BytesIO())
        self.addCleanup(http_error.close)
        for error, text in (
            (http_error, "HTTP 404"),
            (urllib.error.URLError("refused"), "refused"),
            (ValueError("bad " + url), "ValueError"),
        ):
            with self.subTest(error=error):
                errors, _ = self.send(WEBHOOK, make_report(), error)
                self.assertEqual(len(errors), 1)
                self.assertIn(text, errors[0])
                self.assertNotIn("secret-path", errors[0])


class EmailTests(unittest.TestCase):
    def send(self, env, class_name="SMTP", refused=None):
        with mock.patch("smtplib." + class_name) as smtp:
            client = smtp.return_value
            client.send_message.return_value = refused or {}
            errors = send_notifications(parse_settings(env), make_report())
        return errors, smtp, client

    def test_starttls_before_login(self):
        errors, smtp, client = self.send(EMAIL)
        self.assertEqual(errors, [])
        self.assertEqual(smtp.call_args.args, ("smtp.example", 587))
        calls = [call[0] for call in client.method_calls]
        self.assertEqual(calls, ["starttls", "login", "send_message"])
        message = client.send_message.call_args.args[0]
        self.assertIn("CRITICAL", message["Subject"])
        self.assertEqual(message["To"], "a@example.com, b@example.com")
        self.assertIn("broken", message.get_content())

    def test_ssl_and_plain(self):
        _, smtp, client = self.send({**EMAIL, "DAHC_SMTP_SECURITY": "ssl"}, "SMTP_SSL")
        self.assertEqual(smtp.call_args.args[1], 465)
        client.starttls.assert_not_called()
        _, smtp, client = self.send(
            {**EMAIL, "DAHC_SMTP_SECURITY": "none", "DAHC_SMTP_USERNAME": ""}
        )
        self.assertEqual(smtp.call_args.args[1], 25)
        client.starttls.assert_not_called()
        client.login.assert_not_called()

    def test_partially_refused_recipients_are_an_error(self):
        errors, _, _ = self.send(EMAIL, refused={"b@example.com": (550, b"no")})
        self.assertEqual(len(errors), 1)

    def test_one_failing_channel_does_not_block_the_other(self):
        opener = mock.MagicMock()
        opener.open.side_effect = urllib.error.URLError("down")
        with mock.patch("urllib.request.build_opener", return_value=opener), mock.patch(
            "smtplib.SMTP"
        ) as smtp:
            smtp.return_value.send_message.return_value = {}
            errors = send_notifications(parse_settings({**WEBHOOK, **EMAIL}), make_report())
            smtp.return_value.send_message.assert_called_once()
        self.assertEqual(errors, ["webhook notification failed: down"])

    def test_authentication_failure(self):
        with mock.patch("smtplib.SMTP") as smtp:
            smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"hunter2")
            errors = send_notifications(parse_settings(EMAIL), make_report())
        self.assertEqual(errors, ["email notification failed: SMTPAuthenticationError (535)"])
