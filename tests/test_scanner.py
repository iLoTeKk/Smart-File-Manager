"""Unit tests for the directory scanner."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smart_file_manager.scanner import scan_directory


class TestScanner(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "a.txt").write_text("a", encoding="utf-8")
        (self.root / "downloading.crdownload").write_text("partial", encoding="utf-8")
        (self.root / "sub").mkdir()
        (self.root / "sub" / "b.pdf").write_text("b", encoding="utf-8")
        (self.root / "dest").mkdir()
        (self.root / "dest" / "already_moved.pdf").write_text("c", encoding="utf-8")
        (self.root / "link.txt").symlink_to(self.root / "a.txt")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_non_recursive_skips_symlinks_and_temp_files(self) -> None:
        files = scan_directory(self.root, recursive=False)
        names = [p.name for p in files]
        self.assertEqual(names, ["a.txt"])

    def test_recursive_prunes_skip_dirs_and_respects_excludes(self) -> None:
        files = scan_directory(
            self.root,
            recursive=True,
            skip_dirs=[self.root / "dest"],
        )
        names = [p.name for p in files]
        self.assertEqual(names, ["a.txt", "b.pdf"])

        excluded = scan_directory(
            self.root,
            recursive=True,
            skip_dirs=[self.root / "dest"],
            exclude_patterns=["*.pdf"],
        )
        self.assertEqual([p.name for p in excluded], ["a.txt"])

    def test_include_temp_extensions(self) -> None:
        files = scan_directory(self.root, recursive=False, ignore_extensions=())
        names = [p.name for p in files]
        self.assertEqual(names, ["a.txt", "downloading.crdownload"])


if __name__ == "__main__":
    unittest.main()
