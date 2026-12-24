"""Load and strictly validate the JSON configuration file.

Unknown keys are rejected: a silently ignored typo in a monitoring config means
a check that never runs. Keys starting with "_" are allowed, for comments.
"""

import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


class ConfigError(Exception):
    """The configuration is missing, malformed or inconsistent."""


@dataclass(frozen=True)
class SSLTarget:
    host: str
    port: int
    address: Optional[str]
    verify: bool
    warning_days: float
    critical_days: float
    timeout_seconds: float

    @property
    def label(self) -> str:
        return self.host if self.port == 443 else "{}:{}".format(self.host, self.port)


@dataclass(frozen=True)
class DiskTarget:
    path: str
    require_mount: bool
    warning_percent: float
    critical_percent: float
    inode_warning_percent: float
    inode_critical_percent: float


@dataclass(frozen=True)
class BackupTarget:
    name: str
    path: str
    patterns: Tuple[str, ...]
    recursive: bool
    max_age_hours: float
    min_size_mb: float


@dataclass(frozen=True)
class Config:
    ssl: Tuple[SSLTarget, ...] = ()
    disk: Tuple[DiskTarget, ...] = ()
    backup: Tuple[BackupTarget, ...] = ()


SSL_DEFAULTS = {
    "port": 443,
    "verify": True,
    "warning_days": 14,
    "critical_days": 3,
    "timeout_seconds": 10,
}
DISK_DEFAULTS = {
    "require_mount": False,
    "warning_percent": 80,
    "critical_percent": 90,
    "inode_warning_percent": 80,
    "inode_critical_percent": 90,
}
BACKUP_DEFAULTS = {
    "patterns": ["*"],
    "recursive": False,
    "max_age_hours": 26,
    "min_size_mb": 1,
}


def load_config(path: str) -> Config:
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except OSError as exc:
        raise ConfigError(
            "cannot read config file {}: {}".format(path, exc.strerror)
        ) from exc
    except ValueError as exc:
        raise ConfigError("invalid JSON in {}: {}".format(path, exc)) from exc
    return parse_config(raw)


def parse_config(raw: Any) -> Config:
    data = _object(raw, "config", ("ssl", "disk", "backups"))
    config = Config(
        ssl=tuple(
            _ssl_target(item, where)
            for item, where in _items(data, "ssl", "domains", "host", SSL_DEFAULTS, ("address",))
        ),
        disk=tuple(
            _disk_target(item, where)
            for item, where in _items(data, "disk", "mounts", "path", DISK_DEFAULTS, ())
        ),
        backup=tuple(
            _backup_target(item, where)
            for item, where in _items(
                data, "backups", "directories", "path", BACKUP_DEFAULTS, ("name",)
            )
        ),
    )
    if not (config.ssl or config.disk or config.backup):
        raise ConfigError("no checks configured: add ssl.domains, disk.mounts or backups.directories")
    return config


def _items(
    data: Dict[str, Any],
    section: str,
    list_key: str,
    id_key: str,
    defaults: Dict[str, Any],
    extra_keys: Tuple[str, ...],
) -> List[Tuple[Dict[str, Any], str]]:
    """Merge built-in defaults, section settings and per-item overrides."""
    if section not in data:
        return []
    settings = _object(data[section], section, (list_key,) + tuple(defaults))
    entries = settings.pop(list_key, None)
    where = "{}.{}".format(section, list_key)
    if not isinstance(entries, list):
        raise ConfigError("{} must be a list".format(where))
    merged = []
    for index, entry in enumerate(entries):
        item_where = "{}[{}]".format(where, index)
        if isinstance(entry, str):
            entry = {id_key: entry}
        entry = _object(entry, item_where, (id_key,) + extra_keys + tuple(defaults))
        merged.append(({**defaults, **settings, **entry}, item_where))
    return merged


def _ssl_target(item: Dict[str, Any], where: str) -> SSLTarget:
    host = _string(item, "host", where)
    port = item["port"]
    if host.count(":") == 1:  # "host:port" shorthand
        host, _, port_text = host.partition(":")
        if not (port_text.isascii() and port_text.isdigit()):
            raise ConfigError("{}: invalid port in host".format(where))
        port = int(port_text)
    if not host or "/" in host or any(char.isspace() for char in host):
        raise ConfigError("{}: host must be a bare hostname, not a URL".format(where))
    if type(port) is not int or not 1 <= port <= 65535:
        raise ConfigError("{}: port must be an integer between 1 and 65535".format(where))
    warning, critical = _number(item, "warning_days", where), _number(item, "critical_days", where)
    if critical > warning:
        raise ConfigError("{}: critical_days must not exceed warning_days".format(where))
    timeout = _number(item, "timeout_seconds", where)
    if timeout == 0:
        raise ConfigError("{}: timeout_seconds must be greater than 0".format(where))
    return SSLTarget(
        host=host,
        port=port,
        address=_string(item, "address", where) if "address" in item else None,
        verify=_bool(item, "verify", where),
        warning_days=warning,
        critical_days=critical,
        timeout_seconds=timeout,
    )


def _disk_target(item: Dict[str, Any], where: str) -> DiskTarget:
    limits = {}
    for prefix in ("", "inode_"):
        for level in ("warning", "critical"):
            key = "{}{}_percent".format(prefix, level)
            limits[key] = _number(item, key, where)
            if limits[key] > 100:
                raise ConfigError("{}: {} must be between 0 and 100".format(where, key))
        if limits[prefix + "warning_percent"] > limits[prefix + "critical_percent"]:
            raise ConfigError(
                "{0}: {1}warning_percent must not exceed {1}critical_percent".format(where, prefix)
            )
    return DiskTarget(
        path=_path(item, where), require_mount=_bool(item, "require_mount", where), **limits
    )


def _backup_target(item: Dict[str, Any], where: str) -> BackupTarget:
    patterns = item["patterns"]
    if (
        not isinstance(patterns, list)
        or not patterns
        or not all(isinstance(pattern, str) and pattern for pattern in patterns)
    ):
        raise ConfigError("{}: patterns must be a non-empty list of strings".format(where))
    path = _path(item, where)
    return BackupTarget(
        name=_string(item, "name", where) if "name" in item else path,
        path=path,
        patterns=tuple(patterns),
        recursive=_bool(item, "recursive", where),
        max_age_hours=_number(item, "max_age_hours", where),
        min_size_mb=_number(item, "min_size_mb", where),
    )


def _object(value: Any, where: str, allowed: Tuple[str, ...]) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError("{} must be an object".format(where))
    value = {key: item for key, item in value.items() if not key.startswith("_")}
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise ConfigError("{}: unknown key(s): {}".format(where, ", ".join(unknown)))
    return value


def _string(item: Dict[str, Any], key: str, where: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ConfigError("{}: {} must be a non-empty string".format(where, key))
    return value.strip()


def _path(item: Dict[str, Any], where: str) -> str:
    path = _string(item, "path", where)
    if not path.startswith("/"):
        raise ConfigError("{}: path must be absolute".format(where))
    return path


def _bool(item: Dict[str, Any], key: str, where: str) -> bool:
    if not isinstance(item[key], bool):
        raise ConfigError("{}: {} must be true or false".format(where, key))
    return item[key]


def _number(item: Dict[str, Any], key: str, where: str) -> float:
    value = item[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError("{}: {} must be a number".format(where, key))
    if not math.isfinite(value) or value < 0:
        raise ConfigError("{}: {} must be a finite number >= 0".format(where, key))
    return value
