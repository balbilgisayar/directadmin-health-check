"""Shared result types."""

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable

OK = "ok"
WARNING = "warning"
CRITICAL = "critical"

# Index doubles as severity and as the process exit code.
STATUSES = (OK, WARNING, CRITICAL)

# Exit code for problems with the tool itself (bad config, failed notification).
EXIT_ERROR = 3


def severity(status: str) -> int:
    return STATUSES.index(status)


def worst(statuses: Iterable[str]) -> str:
    return max(statuses, key=severity, default=OK)


@dataclass
class CheckResult:
    type: str
    target: str
    status: str
    message: str
    details: Dict[str, Any] = field(default_factory=dict)
