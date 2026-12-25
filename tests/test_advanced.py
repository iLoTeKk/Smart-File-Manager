"""Tests for v2.0 advanced features: categories, combinators, duplicates, trash, conflicts, chaining, undo, and CLI tools."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from smart_file_manager.actions import (
    move_action,
    rename_action,
    symlink_action,
    trash_action,
)
from smart_file_manager.categories import classify_category, render_template
from smart_file_manager.cli import EXIT_OK, main
from smart_file_manager.config import ConfigError, validate_config_data
from smart_file_manager.engine import run_once
from smart_file_manager.journal import undo_journal
from smart_file_manager.matchers import (
    DuplicateTracker,
    FileContext,
    category_filter,
    is_empty_filter,
    is_hidden_filter,
    matches,
    mime_type_filter,
    regex_filter,
)
from smart_file_manager.models import ActionStatus


class TestAdvancedFeatures(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_categories_mime_regex_empty_hidden_and_combinators(self) -> None:
        img = self.root / "IMG_2026.jpg"
        img.write_bytes(b"\xff\xd8\xffdata")
        empty = self.root / ".hidden_empty"
        empty.write_bytes(b"")

        self.assertEqual(classify_category(img), "images")
        self.assertTrue(category_filter(img, "images"))
        self.assertTrue(mime_type_filter(img, "image/*"))
        self.assertTrue(regex_filter(img, r"^IMG_\d{4}\.jpg$"))
        self.assertTrue(is_empty_filter(empty, True))
        self.assertTrue(is_hidden_filter(empty, True))
        self.assertFalse(is_hidden_filter(img, True))

        # Combinators: `not` and `any`
        self.assertTrue(
            matches(img, {"category": "images", "not": {"name": "Screenshot*"}})
        )
        self.assertFalse(
            matches(img, {"category": "images", "not": {"name": "IMG_*"}})
        )
        self.assertTrue(
            matches(
                empty,
                {"any": [{"extension": "pdf"}, {"is_empty": True, "is_hidden": True}]},
            )
        )

    def test_invalid_regex_and_category_rejected_by_validator(self) -> None:
        data = {
            "rules": [
                {
                    "when": {"regex": "[unclosed", "category": "not_a_category"},
                    "action": "trash",
                }
            ]
        }
        with self.assertRaises(ConfigError) as ctx:
            validate_config_data(data)
        msg = str(ctx.exception)
        self.assertIn("invalid regular expression", msg)
        self.assertIn("invalid category", msg)

    def test_duplicate_detection_keeps_first_and_flags_copies(self) -> None:
        f1 = self.root / "a.txt"
        f2 = self.root / "b.txt"
        f3 = self.root / "unique.txt"
        e1 = self.root / "empty1.txt"
        e2 = self.root / "empty2.txt"
        f1.write_text("identical payload", encoding="utf-8")
        f2.write_text("identical payload", encoding="utf-8")
        f3.write_text("different content!", encoding="utf-8")
        e1.write_bytes(b"")
        e2.write_bytes(b"")

        tracker = DuplicateTracker([f1, f2, f3, e1, e2])
        self.assertFalse(FileContext(f1, duplicate_tracker=tracker).is_duplicate)
        self.assertTrue(FileContext(f2, duplicate_tracker=tracker).is_duplicate)
        self.assertFalse(FileContext(f3, duplicate_tracker=tracker).is_duplicate)
        # Empty 0-byte files are never flagged as duplicates
        self.assertFalse(FileContext(e1, duplicate_tracker=tracker).is_duplicate)
        self.assertFalse(FileContext(e2, duplicate_tracker=tracker).is_duplicate)

    def test_dynamic_destination_template_and_sha256_token(self) -> None:
        src = self.root / "photo.png"
        src.write_bytes(b"png-bytes")
        fixed_ts = datetime(2025, 4, 15, 12, 0, 0)
        os.utime(src, (fixed_ts.timestamp(), fixed_ts.timestamp()))

        rendered = render_template(
            "Media/{category}/{mtime_year}/{mtime_month}/{extension_upper}",
            src,
            now=fixed_ts,
        )
        self.assertEqual(rendered, "Media/images/2025/04/PNG")

        renamed = render_template("{name}_{sha256_8}.{extension}", src, for_filename=True)
        self.assertTrue(renamed.startswith("photo_"))
        self.assertTrue(renamed.endswith(".png"))
        self.assertEqual(len(renamed), len("photo_") + 8 + len(".png"))

    def test_conflict_policies_skip_overwrite_keep_newer_keep_larger(self) -> None:
        dest = self.root / "dest"
        dest.mkdir()
        existing = dest / "note.txt"
        existing.write_text("medium content", encoding="utf-8")
        old_time = time.time() - 3600
        os.utime(existing, (old_time, old_time))

        # skip
        s1 = self.root / "note.txt"
        s1.write_text("small", encoding="utf-8")
        r_skip = move_action(s1, dest, on_conflict="skip")
        self.assertEqual(r_skip.status, ActionStatus.SKIPPED)
        self.assertTrue(s1.exists())

        # keep_larger: smaller source should skip
        r_larger_skip = move_action(s1, dest, on_conflict="keep_larger")
        self.assertEqual(r_larger_skip.status, ActionStatus.SKIPPED)

        # keep_newer: newer source should overwrite
        r_newer = move_action(s1, dest, on_conflict="keep_newer")
        self.assertEqual(r_newer.status, ActionStatus.SUCCEEDED)
        self.assertEqual(existing.read_text(encoding="utf-8"), "small")

        # overwrite
        s2 = self.root / "note.txt"
        s2.write_text("overwritten!", encoding="utf-8")
        r_over = move_action(s2, dest, on_conflict="overwrite")
        self.assertEqual(r_over.status, ActionStatus.SUCCEEDED)
        self.assertEqual(existing.read_text(encoding="utf-8"), "overwritten!")

    def test_trash_symlink_rule_chaining_and_full_undo_lifo(self) -> None:
        src_dir = self.root / "inbox"
        src_dir.mkdir()
        trash_root = self.root / "trash_sim"
        journal_file = self.root / "history.json"

        photo = src_dir / "IMG_100.jpg"
        photo.write_bytes(b"photo-data")
        dup = src_dir / "IMG_100_copy.jpg"
        dup.write_bytes(b"photo-data")
        note = src_dir / "readme.txt"
        note.write_text("hello", encoding="utf-8")

        cfg = validate_config_data(
            {
                "defaults": {"dest_base": str(self.root / "out")},
                "rules": [
                    {
                        "name": "Disabled rule should be ignored",
                        "enabled": False,
                        "when": {"extension": "jpg"},
                        "action": "remove",
                    },
                    {
                        "name": "Trash duplicates",
                        "when": {"duplicate": True},
                        "action": "trash",
                    },
                    {
                        "name": "Prefix photos then continue",
                        "when": {"name": "IMG_*"},
                        "action": "rename",
                        "format": "vac_{name}.{extension}",
                        "continue": True,
                    },
                    {
                        "name": "Move images into category folder",
                        "when": {"category": "images"},
                        "action": "move",
                        "dest": "{category}",
                    },
                    {
                        "name": "Symlink text files",
                        "when": {"extension": "txt"},
                        "action": "symlink",
                        "dest": "links",
                    },
                ],
            }
        )

        summary = run_once(
            src_dir,
            cfg,
            journal_path=journal_file,
            trash_root=trash_root,
        )
        self.assertEqual(summary.failed, 0)
        self.assertTrue(journal_file.exists())

        # Photo was renamed to vac_IMG_100.jpg AND moved to out/images/vac_IMG_100.jpg
        moved_photo = self.root / "out" / "images" / "vac_IMG_100.jpg"
        self.assertTrue(moved_photo.exists())
        self.assertFalse(photo.exists())

        # Duplicate was trashed with .trashinfo
        self.assertFalse(dup.exists())
        self.assertTrue((trash_root / "files" / "IMG_100_copy.jpg").exists())
        self.assertTrue((trash_root / "info" / "IMG_100_copy.jpg.trashinfo").exists())

        # Symlink created
        link_path = self.root / "out" / "links" / "readme.txt"
        self.assertTrue(link_path.is_symlink())

        # Undo everything in LIFO order!
        undo_summary = undo_journal(journal_file)
        self.assertEqual(undo_summary.failed, 0)
        self.assertTrue(photo.exists())
        self.assertFalse(moved_photo.exists())
        self.assertTrue(dup.exists())
        self.assertFalse((trash_root / "info" / "IMG_100_copy.jpg.trashinfo").exists())
        self.assertFalse(link_path.is_symlink())

    def test_cli_init_config_builder_and_undo(self) -> None:
        starter = self.root / "starter.json"
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--init", str(starter), "--json"])
        self.assertEqual(code, EXIT_OK)
        self.assertTrue(starter.exists())
        self.assertTrue(json.loads(buf.getvalue())["created"])

        # Validate generated starter config
        buf_val = io.StringIO()
        with redirect_stdout(buf_val):
            vcode = main(["--config", str(starter), "--validate-only", "--json"])
        self.assertEqual(vcode, EXIT_OK)
        self.assertTrue(json.loads(buf_val.getvalue())["valid"])

        # Test --config-builder (mock webbrowser.open so CI/headless doesn't spawn a browser)
        buf_cb = io.StringIO()
        with mock.patch("smart_file_manager.cli.webbrowser.open", return_value=True):
            with redirect_stdout(buf_cb):
                cb_code = main(["--config-builder", "--json"])
        self.assertEqual(cb_code, EXIT_OK)
        cb_data = json.loads(buf_cb.getvalue())
        self.assertTrue(Path(cb_data["path"]).is_file())


if __name__ == "__main__":
    unittest.main()
