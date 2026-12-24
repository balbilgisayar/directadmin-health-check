"""Build the report and render it as JSON or a terminal table."""

import json
import socket
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List

from . import __version__
from .models import CRITICAL, OK, STATUSES, WARNING, CheckResult, severity, worst

SCHEMA_VERSION = 1
_COLORS = {OK: "\033[32m", WARNING: "\033[33m", CRITICAL: "\033[31m"}
_RESET = "\033[0m"


def build_report(results: List[CheckResult]) -> Dict[str, Any]:
    status = worst(result.status for result in results)
    counts = Counter(result.status for result in results)
    summary = {"total": len(results)}
    summary.update({name: counts[name] for name in STATUSES})
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_version": __version__,
        "hostname": socket.gethostname(),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": status,
        "exit_code": severity(status),
        "summary": summary,
        "checks": [asdict(result) for result in results],
    }


def render_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, indent=2)


def printable(text: str) -> str:
    """Neutralise control characters so remote or on-disk data cannot drive the terminal."""
    return "".join(char if char.isprintable() else "?" for char in text)


def summary_line(report: Dict[str, Any]) -> str:
    counts = report["summary"]
    return "{}: {} ({} ok, {} warning, {} critical)".format(
        printable(report["hostname"]),
        report["status"].upper(),
        counts[OK],
        counts[WARNING],
        counts[CRITICAL],
    )


def render_table(report: Dict[str, Any], color: bool = False) -> str:
    header = ("STATUS", "CHECK", "TARGET", "MESSAGE")
    rows = [
        (check["status"].upper(), check["type"], printable(check["target"]), printable(check["message"]))
        for check in report["checks"]
    ]
    widths = [max(len(row[i]) for row in [header] + rows) for i in range(3)]

    def line(row: Any) -> str:
        return "  ".join([cell.ljust(width) for cell, width in zip(row, widths)] + [row[3]])

    lines = [line(header), line(["-" * width for width in widths] + ["-" * len(header[3])])]
    for row in rows:
        text = line(row)
        if color:
            text = _COLORS[row[0].lower()] + text[: widths[0]] + _RESET + text[widths[0] :]
        lines.append(text)
    return "\n".join(lines + ["", summary_line(report)])


def render_problems(report: Dict[str, Any]) -> str:
    """Short plain-text form used in chat notifications."""
    lines = [summary_line(report)]
    problems = [check for check in report["checks"] if check["status"] != OK]
    for check in sorted(problems, key=lambda item: -severity(item["status"])):
        lines.append(
            "[{}] {} {}: {}".format(
                check["status"].upper(),
                check["type"],
                printable(check["target"]),
                printable(check["message"]),
            )
        )
    return "\n".join(lines)
