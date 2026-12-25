"""Unit tests for filesystem actions, collision handling, archiving, and safety guards."""

from __future__ import annotations

import tarfile
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

from smart_file_manager.actions import (
    archive_action,
    copy_action,
    move_action,
    remove_action,
    rename_action,
    run_action,
)
from smart_file_manager.models import ActionStatus, Rule


class TestActions(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.fixed_now = datetime(2026, 12, 22, 10, 30, 0)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_move_action_collision_and_noop(self) -> None:
        dest = self.root / "dest"
        dest.mkdir()
        (dest / "doc.txt").write_text("existing", encoding="utf-8")

        src = self.root / "doc.txt"
        src.write_text("new", encoding="utf-8")

        res = move_action(src, dest)
        self.assertEqual(res.status, ActionStatus.SUCCEEDED)
        self.assertEqual(res.target, dest / "doc_1.txt")
        self.assertFalse(src.exists())
        self.assertEqual((dest / "doc_1.txt").read_text(encoding="utf-8"), "new")

        # Moving a file already in dest should be SKIPPED (not renamed to doc_1_1.txt)
        noop = move_action(dest / "doc_1.txt", dest)
        self.assertEqual(noop.status, ActionStatus.SKIPPED)
        self.assertTrue((dest / "doc_1.txt").exists())

    def test_copy_action_preserves_source(self) -> None:
        dest = self.root / "backup"
        src = self.root / "notes.md"
        src.write_text("hello", encoding="utf-8")

        res = copy_action(src, dest)
        self.assertEqual(res.status, ActionStatus.SUCCEEDED)
        self.assertTrue(src.exists())
        self.assertEqual((dest / "notes.md").read_text(encoding="utf-8"), "hello")

    def test_rename_action_tokens_no_ext_collision_and_traversal_guard(self) -> None:
        src = self.root / "IMG_001.jpg"
        src.write_bytes(b"jpg")

        res = rename_action(src, "{date}_{name}.{extension}", now=self.fixed_now)
        self.assertEqual(res.status, ActionStatus.SUCCEEDED)
        self.assertEqual(res.target, self.root / "2026-12-22_IMG_001.jpg")
        self.assertTrue((self.root / "2026-12-22_IMG_001.jpg").exists())

        # File without extension should not get a dangling dot
        no_ext = self.root / "README"
        no_ext.write_text("docs", encoding="utf-8")
        res2 = rename_action(no_ext, "{date}_{name}.{extension}", now=self.fixed_now)
        self.assertEqual(res2.status, ActionStatus.SUCCEEDED)
        self.assertEqual(res2.target, self.root / "2026-12-22_README")

        # Path traversal attempt must fail safely
        evil_src = self.root / "safe.txt"
        evil_src.write_text("x", encoding="utf-8")
        res3 = rename_action(evil_src, "../escaped_{name}.{extension}", now=self.fixed_now)
        self.assertEqual(res3.status, ActionStatus.FAILED)
        self.assertTrue(evil_src.exists())

    def test_archive_zip_tar_and_targz_with_collision(self) -> None:
        for fmt in ("zip", "tar", "tar.gz"):
            dest = self.root / f"arch_{fmt.replace('.', '_')}"
            f1 = self.root / f"a_{fmt}.txt"
            f2 = self.root / "sub" / f"a_{fmt}.txt"
            f2.parent.mkdir(exist_ok=True)
            f1.write_text("first", encoding="utf-8")
            f2.write_text("second", encoding="utf-8")

            r1 = archive_action(f1, dest, fmt, now=self.fixed_now)
            r2 = archive_action(f2, dest, fmt, now=self.fixed_now)
            self.assertEqual(r1.status, ActionStatus.SUCCEEDED, msg=r1.message)
            self.assertEqual(r2.status, ActionStatus.SUCCEEDED, msg=r2.message)
            self.assertFalse(f1.exists())
            self.assertFalse(f2.exists())
            assert r1.target is not None and r1.target.exists()

            if fmt == "zip":
                with zipfile.ZipFile(r1.target, "r") as zf:
                    names = set(zf.namelist())
            else:
                mode = "r:gz" if fmt == "tar.gz" else "r"
                with tarfile.open(r1.target, mode) as tf:
                    names = set(tf.getnames())
            self.assertEqual(len(names), 2)

    def test_archive_prevents_self_archiving_and_handles_corrupt_zip(self) -> None:
        dest = self.root / "archives"
        dest.mkdir()
        corrupt = dest / "Archive_22-Dec-2026.zip"
        corrupt.write_bytes(b"not a valid zip file")

        # Self-archive attempt is skipped
        self_res = archive_action(corrupt, dest, "zip", now=self.fixed_now)
        self.assertEqual(self_res.status, ActionStatus.SKIPPED)
        self.assertTrue(corrupt.exists())

        # Appending another file into a corrupted zip fails cleanly without deleting source
        src = self.root / "keep_me.txt"
        src.write_text("important", encoding="utf-8")
        bad_res = archive_action(src, dest, "zip", now=self.fixed_now)
        self.assertEqual(bad_res.status, ActionStatus.FAILED)
        self.assertTrue(src.exists())

    def test_remove_action_and_dry_run(self) -> None:
        src = self.root / "temp.log"
        src.write_text("bye", encoding="utf-8")

        dry = remove_action(src, dry_run=True)
        self.assertEqual(dry.status, ActionStatus.DRY_RUN)
        self.assertTrue(src.exists())

        real = remove_action(src, dry_run=False)
        self.assertEqual(real.status, ActionStatus.SUCCEEDED)
        self.assertFalse(src.exists())

    def test_run_action_dry_run_computes_exact_target(self) -> None:
        src = self.root / "IMG_10.png"
        src.write_bytes(b"png")
        rule = Rule(index=1, when={"name": "IMG_*"}, action="rename", format="renamed_{name}.{extension}")
        res = run_action(src, rule, dry_run=True)
        self.assertEqual(res.status, ActionStatus.DRY_RUN)
        self.assertEqual(res.target, self.root / "renamed_IMG_10.png")
        self.assertTrue(src.exists())


if __name__ == "__main__":
    unittest.main()
