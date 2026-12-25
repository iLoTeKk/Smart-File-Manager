"""End-to-end integration tests for the CLI and backwards-compatible shims."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from smart_file_manager.cli import EXIT_CONFIG_ERROR, EXIT_OK, EXIT_RUNTIME_ERROR, main


class TestCLI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.base_dir = self.root / "downloads"
        self.base_dir.mkdir()
        self.dest_dir = self.root / "organized"
        self.config_path = self.root / "rules.json"

        rules = {
            "rules": [
                {
                    "name": "Move PDFs",
                    "when": {"extension": ["pdf"]},
                    "action": "move",
                    "dest": str(self.dest_dir / "pdfs"),
                },
                {
                    "name": "Remove temp files",
                    "when": {"extension": ["tmp"]},
                    "action": "remove",
                },
                {
                    "name": "Rename images",
                    "when": {"name": "IMG_*"},
                    "action": "rename",
                    "format": "photo_{name}.{extension}",
                },
            ]
        }
        self.config_path.write_text(json.dumps(rules), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_validate_only_success_and_failure(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--config", str(self.config_path), "--validate-only", "--json"])
        self.assertEqual(code, EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["rules"], 3)

        bad_cfg = self.root / "bad.json"
        bad_cfg.write_text(json.dumps({"rules": [{"action": "bogus"}]}), encoding="utf-8")
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            code2 = main(["--config", str(bad_cfg), "--validate-only", "--json"])
        self.assertEqual(code2, EXIT_CONFIG_ERROR)
        payload2 = json.loads(buf2.getvalue())
        self.assertFalse(payload2["valid"])
        self.assertGreaterEqual(len(payload2["errors"]), 1)

    def test_dry_run_json_and_report_then_real_run(self) -> None:
        (self.base_dir / "paper.pdf").write_bytes(b"%PDF")
        (self.base_dir / "IMG_42.jpg").write_bytes(b"jpg")
        (self.base_dir / "junk.tmp").write_text("tmp", encoding="utf-8")
        report_path = self.root / "reports" / "run.json"

        # Dry run with --include-temp and --json
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(
                [
                    "--base-dir",
                    str(self.base_dir),
                    "--config",
                    str(self.config_path),
                    "--dry-run",
                    "--include-temp",
                    "--json",
                    "--report",
                    str(report_path),
                ]
            )
        self.assertEqual(code, EXIT_OK)
        summary = json.loads(buf.getvalue())
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["scanned"], 3)
        self.assertEqual(summary["dry_run_count"], 3)
        self.assertTrue(report_path.exists())
        # Files untouched in dry-run
        self.assertTrue((self.base_dir / "paper.pdf").exists())
        self.assertTrue((self.base_dir / "IMG_42.jpg").exists())
        self.assertTrue((self.base_dir / "junk.tmp").exists())

        # Real execution with explicit journal path + CLI --undo verification
        journal_path = self.root / "run_journal.json"
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            code2 = main(
                [
                    "--base-dir",
                    str(self.base_dir),
                    "--config",
                    str(self.config_path),
                    "--include-temp",
                    "--journal",
                    str(journal_path),
                    "--json",
                ]
            )
        self.assertEqual(code2, EXIT_OK)
        summary2 = json.loads(buf2.getvalue())
        self.assertEqual(summary2["succeeded"], 3)
        self.assertTrue((self.dest_dir / "pdfs" / "paper.pdf").exists())
        self.assertTrue((self.base_dir / "photo_IMG_42.jpg").exists())
        self.assertFalse((self.base_dir / "junk.tmp").exists())
        self.assertTrue(journal_path.exists())

        # Undo via CLI
        buf3 = io.StringIO()
        with redirect_stdout(buf3):
            code3 = main(["--undo", str(journal_path), "--json"])
        self.assertEqual(code3, EXIT_OK)
        self.assertTrue((self.base_dir / "paper.pdf").exists())
        self.assertTrue((self.base_dir / "IMG_42.jpg").exists())

    def test_missing_base_dir_returns_runtime_error(self) -> None:
        code = main(
            [
                "--base-dir",
                str(self.root / "does_not_exist"),
                "--config",
                str(self.config_path),
                "--quiet",
            ]
        )
        self.assertEqual(code, EXIT_RUNTIME_ERROR)

    def test_backwards_compatible_cli_py_subprocess(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        proc = subprocess.run(
            [
                sys.executable,
                str(repo_root / "cli.py"),
                "--config",
                str(self.config_path),
                "--validate-only",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)


if __name__ == "__main__":
    unittest.main()
