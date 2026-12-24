"""Command-line entry point."""

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, List, NoReturn, Optional, Sequence, Tuple

from . import __version__
from .backup_check import check_backup
from .config import Config, ConfigError, load_config
from .disk_check import check_disk
from .models import CRITICAL, EXIT_ERROR, OK, CheckResult
from .notify import parse_settings, read_env_file, send_notifications
from .report import build_report, render_json, render_table
from .ssl_check import check_ssl

CHECK_TYPES = ("ssl", "disk", "backup")
_MAX_WORKERS = 16


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse exits with 2, which here would read as "critical".
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, "error: {}\n".format(message))


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="directadmin-health-check",
        description="Read-only SSL, disk and backup health checks for hosting servers.",
        epilog="Exit codes: 0 ok, 1 warning, 2 critical, 3 configuration or notification error.",
    )
    parser.add_argument(
        "-c", "--config", default="config.json", help="JSON config file (default: ./config.json)"
    )
    parser.add_argument(
        "--only",
        action="append",
        choices=CHECK_TYPES,
        metavar="TYPE",
        help="run only this check type: ssl, disk or backup (repeatable)",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("-q", "--quiet", action="store_true", help="print nothing when all checks are ok")
    parser.add_argument(
        "--notify", action="store_true", help="send webhook/email notifications configured via DAHC_* variables"
    )
    parser.add_argument(
        "--env-file", help="file with DAHC_* variables (default: .env next to the config file, if present)"
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return parser


def _run_one(job: Tuple[str, Callable[[Any], CheckResult], Any, str]) -> CheckResult:
    kind, check, target, label = job
    try:
        return check(target)
    except Exception as exc:  # a crashing check must be reported, not hide the others
        return CheckResult(
            kind, label, CRITICAL, "internal error: {}: {}".format(type(exc).__name__, exc)
        )


def run_checks(config: Config, only: Optional[Sequence[str]] = None) -> List[CheckResult]:
    jobs: List[Tuple[str, Callable[[Any], CheckResult], Any, str]] = []
    jobs += [("ssl", check_ssl, target, target.label) for target in config.ssl]
    jobs += [("disk", check_disk, target, target.path) for target in config.disk]
    jobs += [("backup", check_backup, target, target.name) for target in config.backup]
    if only:
        missing = sorted(set(only) - {job[0] for job in jobs})
        if missing:
            raise ConfigError("--only {}: nothing configured".format(", ".join(missing)))
        jobs = [job for job in jobs if job[0] in only]
    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as pool:
        return list(pool.map(_run_one, jobs))


def _load_environment(args: argparse.Namespace) -> dict:
    path = args.env_file
    if path is None:
        default = os.path.join(os.path.dirname(os.path.abspath(args.config)), ".env")
        path = default if os.path.exists(default) else None
    # Real environment variables take precedence over the file.
    return {**(read_env_file(path) if path else {}), **os.environ}


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        settings = parse_settings(_load_environment(args)) if args.notify else None
        results = run_checks(config, args.only)
    except ConfigError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return EXIT_ERROR

    report = build_report(results)
    if not (args.quiet and report["status"] == OK):
        if args.json:
            print(render_json(report))
        else:
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(errors="replace")  # cron may use an ASCII locale
            color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
            print(render_table(report, color=color))
        sys.stdout.flush()

    errors = send_notifications(settings, report) if settings else []
    for error in errors:
        print("error: {}".format(error), file=sys.stderr)
    # Health problems keep their own exit code; an otherwise ok run must not hide the failure.
    return report["exit_code"] or (EXIT_ERROR if errors else 0)
