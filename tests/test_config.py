import json
import tempfile
import unittest
from pathlib import Path

from directadmin_health_check.config import ConfigError, load_config, parse_config

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.json"


class ParseConfigTests(unittest.TestCase):
    def test_example_config_is_valid(self):
        config = load_config(str(EXAMPLE))
        self.assertEqual([target.label for target in config.ssl][2], "server.example.com:2222")
        self.assertFalse(config.ssl[2].verify)
        self.assertTrue(config.disk[1].require_mount)
        self.assertEqual(config.backup[1].max_age_hours, 170)

    def test_defaults_section_settings_and_overrides(self):
        config = parse_config(
            {"ssl": {"warning_days": 30, "domains": ["a.example", {"host": "b.example", "warning_days": 7}]}}
        )
        self.assertEqual([target.warning_days for target in config.ssl], [30, 7])
        self.assertEqual(config.ssl[0].critical_days, 3)
        self.assertEqual(config.ssl[0].port, 443)

    def test_host_port_shorthand(self):
        target = parse_config({"ssl": {"domains": ["a.example:2222"]}}).ssl[0]
        self.assertEqual((target.host, target.port), ("a.example", 2222))

    def test_backup_name_defaults_to_path(self):
        self.assertEqual(parse_config({"backups": {"directories": ["/b"]}}).backup[0].name, "/b")

    def test_invalid_configs(self):
        cases = {
            "root type": [],
            "empty": {},
            "empty lists": {"ssl": {"domains": []}},
            "unknown section": {"sssl": {}},
            "missing list": {"ssl": {}},
            "list type": {"ssl": {"domains": "a.example"}},
            "unknown key": {"ssl": {"warn_days": 3, "domains": ["a.example"]}},
            "unknown item key": {"disk": {"mounts": [{"path": "/", "warn": 1}]}},
            "url": {"ssl": {"domains": ["https://a.example"]}},
            "blank host": {"ssl": {"domains": [" "]}},
            "bad port text": {"ssl": {"domains": ["a.example:https"]}},
            "bad port": {"ssl": {"domains": [{"host": "a.example", "port": 70000}]}},
            "bool port": {"ssl": {"domains": [{"host": "a.example", "port": True}]}},
            "string number": {"ssl": {"warning_days": "14", "domains": ["a.example"]}},
            "bool number": {"ssl": {"warning_days": True, "domains": ["a.example"]}},
            "nan": {"ssl": {"warning_days": float("nan"), "domains": ["a.example"]}},
            "negative": {"backups": {"max_age_hours": -1, "directories": ["/b"]}},
            "zero timeout": {"ssl": {"timeout_seconds": 0, "domains": ["a.example"]}},
            "ssl order": {"ssl": {"warning_days": 1, "domains": ["a.example"]}},
            "disk order": {"disk": {"warning_percent": 95, "mounts": ["/"]}},
            "inode order": {"disk": {"inode_warning_percent": 95, "mounts": ["/"]}},
            "percent range": {"disk": {"critical_percent": 101, "mounts": ["/"]}},
            "relative path": {"backups": {"directories": ["backups"]}},
            "patterns": {"backups": {"patterns": "*.gz", "directories": ["/b"]}},
            "bool type": {"backups": {"recursive": "yes", "directories": ["/b"]}},
        }
        for name, raw in cases.items():
            with self.subTest(name), self.assertRaises(ConfigError):
                parse_config(raw)

    def test_unreadable_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with self.assertRaisesRegex(ConfigError, "cannot read"):
                load_config(str(path))
            path.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "invalid JSON"):
                load_config(str(path))
            path.write_text(json.dumps({"disk": {"mounts": ["/"]}}), encoding="utf-8")
            self.assertEqual(load_config(str(path)).disk[0].path, "/")
