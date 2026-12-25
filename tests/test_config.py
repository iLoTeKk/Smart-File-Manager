"""Unit tests for configuration loading and schema validation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from smart_file_manager.config import ConfigError, load_config, validate_config_data, validate_json


class TestConfigValidation(unittest.TestCase):
    def test_valid_example_json(self) -> None:
        example = Path(__file__).resolve().parent.parent / "example.json"
        cfg = load_config(example)
        self.assertEqual(len(cfg.rules), 5)
        ok, err = validate_json(example)
        self.assertTrue(ok)
        self.assertEqual(err, "")

    def test_missing_file_raises_config_error(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            load_config("/nonexistent/path/rules.json")
        self.assertIn("not found", str(ctx.exception))

    def test_invalid_json_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{ invalid json", encoding="utf-8")
            with self.assertRaises(ConfigError) as ctx:
                load_config(bad)
            self.assertIn("Invalid JSON syntax", str(ctx.exception))

    def test_non_dict_root(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config_data(["not", "a", "dict"])
        self.assertIn("Root JSON value", str(ctx.exception))

    def test_collects_multiple_errors_across_rules(self) -> None:
        data = {
            "unknown_top": True,
            "rules": [
                {"when": {}, "action": "invalid_act"},
                {"when": {"size_mb": {"greater_than": 100, "less_than": 50}}, "action": "move"},
                {"when": {"age_days": True}, "action": "rename", "format": "../escape.txt"},
            ],
        }
        with self.assertRaises(ConfigError) as ctx:
            validate_config_data(data)
        errors_joined = "\n".join(ctx.exception.errors)
        self.assertIn("unknown_top", errors_joined)
        self.assertIn("Rule #1", errors_joined)
        self.assertIn("Rule #2", errors_joined)
        self.assertIn("greater_than", errors_joined)
        self.assertIn("requires a non-empty \"dest\"", errors_joined)
        self.assertIn("Rule #3", errors_joined)
        self.assertIn("path separators", errors_joined)
        self.assertGreaterEqual(len(ctx.exception.errors), 6)

    def test_unknown_rule_key_rejected(self) -> None:
        data = {
            "rules": [
                {
                    "when": {"extension": "pdf"},
                    "action": "move",
                    "destination": "Docs",  # typo for dest
                }
            ]
        }
        with self.assertRaises(ConfigError) as ctx:
            validate_config_data(data)
        self.assertIn("unknown key(s) ['destination']", str(ctx.exception))

    def test_archive_formats_and_default(self) -> None:
        data = {
            "rules": [
                {"when": {"extension": "log"}, "action": "archive", "dest": "Logs"},
                {
                    "when": {"extension": "txt"},
                    "action": "archive",
                    "dest": "Texts",
                    "format": "tar.gz",
                },
            ]
        }
        cfg = validate_config_data(data)
        self.assertEqual(cfg.rules[0].format, "zip")
        self.assertEqual(cfg.rules[1].format, "tar.gz")

    def test_invalid_archive_format_rejected(self) -> None:
        data = {
            "rules": [
                {
                    "when": {"extension": "log"},
                    "action": "archive",
                    "dest": "Logs",
                    "format": "rar",
                }
            ]
        }
        with self.assertRaises(ConfigError) as ctx:
            validate_config_data(data)
        self.assertIn("invalid archive \"format\"", str(ctx.exception))

    def test_ignore_extensions_normalization(self) -> None:
        data = {
            "ignore_extensions": ["tmp", ".PART"],
            "rules": [{"when": {"extension": "pdf"}, "action": "remove"}],
        }
        cfg = validate_config_data(data)
        self.assertEqual(cfg.ignore_extensions, (".tmp", ".part"))

    def test_optional_rule_name_and_copy_action(self) -> None:
        data = {
            "rules": [
                {
                    "name": "Backup invoices",
                    "description": "Copies PDF invoices",
                    "when": {"extension": ["pdf"], "contains_text": "invoice"},
                    "action": "copy",
                    "dest": "Backups/Invoices",
                }
            ]
        }
        cfg = validate_config_data(data)
        self.assertEqual(cfg.rules[0].name, "Backup invoices")
        self.assertEqual(cfg.rules[0].action, "copy")
        self.assertEqual(cfg.rules[0].label, "Rule #1 (Backup invoices)")


if __name__ == "__main__":
    unittest.main()
