"""Optional webhook and email notifications, configured from the environment."""

import json
import smtplib
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from . import __version__
from .config import ConfigError
from .models import CRITICAL, OK, WARNING, severity
from .report import render_problems, render_table, summary_line

_TIMEOUT_SECONDS = 15
_NOTIFY_ON = {"always": OK, "warning": WARNING, "critical": CRITICAL}
# Chat formats: JSON key and a safe message length for each service.
_CHAT_FORMATS = {"slack": ("text", 3500), "discord": ("content", 1900)}


@dataclass(frozen=True)
class Webhook:
    url: str
    format: str
    token: str


@dataclass(frozen=True)
class Email:
    host: str
    port: int
    security: str
    username: str
    password: str
    sender: str
    recipients: Tuple[str, ...]


@dataclass(frozen=True)
class NotifySettings:
    min_status: str
    webhook: Optional[Webhook]
    email: Optional[Email]


def read_env_file(path: str) -> Dict[str, str]:
    """Parse KEY=VALUE lines. Values may be quoted; only full-line comments."""
    values = {}
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError("cannot read env file {}: {}".format(path, exc)) from exc
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if key.startswith("export "):
            key = key[len("export ") :]
        key, value = key.strip(), value.strip()
        if not separator or not key:
            # Do not echo the line: it may contain a secret.
            raise ConfigError("{}:{}: expected KEY=VALUE".format(path, number))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def parse_settings(env: Mapping[str, str]) -> NotifySettings:
    def get(name: str, default: str = "") -> str:
        return env.get("DAHC_" + name, "").strip() or default

    def choice(name: str, default: str, allowed: Tuple[str, ...]) -> str:
        value = get(name, default).lower()
        if value not in allowed:
            raise ConfigError("DAHC_{} must be one of: {}".format(name, ", ".join(allowed)))
        return value

    min_status = _NOTIFY_ON[choice("NOTIFY_ON", "warning", tuple(_NOTIFY_ON))]

    webhook = None
    url = get("WEBHOOK_URL")
    if url:
        try:
            parts = urlsplit(url)
            valid = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            valid = False
        if not valid or not url.isascii() or any(char.isspace() for char in url):
            raise ConfigError("DAHC_WEBHOOK_URL must be a valid http(s) URL")
        webhook = Webhook(
            url=url,
            format=choice("WEBHOOK_FORMAT", "json", ("json",) + tuple(_CHAT_FORMATS)),
            token=get("WEBHOOK_TOKEN"),
        )

    email = None
    host, sender = get("SMTP_HOST"), get("EMAIL_FROM")
    recipients = tuple(part.strip() for part in get("EMAIL_TO").split(",") if part.strip())
    if host or sender or recipients:
        if not (host and sender and recipients):
            raise ConfigError(
                "email needs all of DAHC_SMTP_HOST, DAHC_EMAIL_FROM and DAHC_EMAIL_TO"
            )
        security = choice("SMTP_SECURITY", "starttls", ("starttls", "ssl", "none"))
        port = get("SMTP_PORT", {"starttls": "587", "ssl": "465", "none": "25"}[security])
        if not (port.isascii() and port.isdigit()) or not 1 <= int(port) <= 65535:
            raise ConfigError("DAHC_SMTP_PORT must be between 1 and 65535")
        email = Email(
            host=host,
            port=int(port),
            security=security,
            username=get("SMTP_USERNAME"),
            password=env.get("DAHC_SMTP_PASSWORD", ""),
            sender=sender,
            recipients=recipients,
        )

    if webhook is None and email is None:
        raise ConfigError("--notify needs DAHC_WEBHOOK_URL or DAHC_SMTP_HOST to be set")
    return NotifySettings(min_status, webhook, email)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: urllib would drop the body and forward the token."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def send_webhook(webhook: Webhook, report: Dict[str, Any]) -> None:
    payload = report
    if webhook.format in _CHAT_FORMATS:
        key, limit = _CHAT_FORMATS[webhook.format]
        text = render_problems(report)
        if len(text) > limit:
            text = text[:limit] + "\n... (truncated)"
        payload = {key: text}
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "directadmin-health-check/" + __version__,
    }
    if webhook.token:
        headers["Authorization"] = "Bearer " + webhook.token
    request = urllib.request.Request(
        webhook.url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=_TIMEOUT_SECONDS):
        pass


def send_email(email: Email, report: Dict[str, Any]) -> None:
    message = EmailMessage()
    message["Subject"] = "[health-check] " + summary_line(report)
    message["From"] = email.sender
    message["To"] = ", ".join(email.recipients)
    message.set_content(render_table(report) + "\n")

    context = ssl.create_default_context()
    if email.security == "ssl":
        client = smtplib.SMTP_SSL(email.host, email.port, timeout=_TIMEOUT_SECONDS, context=context)
    else:
        client = smtplib.SMTP(email.host, email.port, timeout=_TIMEOUT_SECONDS)
    with client:
        if email.security == "starttls":
            client.starttls(context=context)
        if email.username:
            client.login(email.username, email.password)
        refused = client.send_message(message)
    if refused:
        raise smtplib.SMTPRecipientsRefused(refused)


def _describe(exc: Exception) -> str:
    """Describe a failure without risking a secret (URL, token) in the logs."""
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP {}".format(exc.code)
    if isinstance(exc, urllib.error.URLError):
        return str(exc.reason)
    if isinstance(exc, smtplib.SMTPResponseException):
        return "{} ({})".format(type(exc).__name__, exc.smtp_code)
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return type(exc).__name__


def send_notifications(settings: NotifySettings, report: Dict[str, Any]) -> List[str]:
    """Send to every configured channel; return error messages, never raise."""
    if severity(report["status"]) < severity(settings.min_status):
        return []
    errors = []
    for name, sender, channel in (
        ("webhook", send_webhook, settings.webhook),
        ("email", send_email, settings.email),
    ):
        if channel is None:
            continue
        try:
            sender(channel, report)
        except Exception as exc:  # one broken channel must not block the other
            errors.append("{} notification failed: {}".format(name, _describe(exc)))
    return errors
