"""Unit tests for file matchers, FileContext caching, and streaming text search."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from smart_file_manager.matchers import (
    FileContext,
    age_days_filter,
    contains_text_filter,
    extension_filter,
    first_matching_rule,
    matches,
    name_filter,
    parse_size_in_mb,
    size_filter,
    url_filter,
)
from smart_file_manager.models import Rule


class TestMatchers(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_size_in_mb(self) -> None:
        self.assertAlmostEqual(parse_size_in_mb(5), 5.0)
        self.assertAlmostEqual(parse_size_in_mb("512KB"), 0.5)
        self.assertAlmostEqual(parse_size_in_mb("2GB"), 2048.0)
        self.assertAlmostEqual(parse_size_in_mb("1TB"), 1024.0 * 1024.0)
        self.assertIsNone(parse_size_in_mb(True))
        self.assertIsNone(parse_size_in_mb(-1))
        self.assertIsNone(parse_size_in_mb("invalid"))

    def test_extension_filter(self) -> None:
        f = self.root / "Report.PDF"
        f.write_text("hi", encoding="utf-8")
        self.assertTrue(extension_filter(f, "pdf"))
        self.assertTrue(extension_filter(f, [".doc", ".pdf"]))
        self.assertFalse(extension_filter(f, ["txt"]))

    def test_name_filter_single_and_list(self) -> None:
        f = self.root / "Screenshot_2026.png"
        f.write_bytes(b"png")
        self.assertTrue(name_filter(f, "Screenshot*"))
        self.assertTrue(name_filter(f, ["IMG_*", "*2026*"]))
        self.assertFalse(name_filter(f, "Invoice*"))

    def test_size_filter_ranges_and_invalid_values(self) -> None:
        f = self.root / "two_mb.bin"
        f.write_bytes(b"a" * (2 * 1024 * 1024))
        self.assertTrue(size_filter(f, 1))
        self.assertTrue(size_filter(f, "2MB"))
        self.assertTrue(size_filter(f, {"greater_than": 1, "less_than": 3}))
        self.assertFalse(size_filter(f, {"greater_than": 3}))
        # Invalid config values must fail closed (False), never match all files
        self.assertFalse(size_filter(f, {"greater_than": "not-a-size"}))
        self.assertFalse(size_filter(f, True))

    def test_age_days_filter(self) -> None:
        f = self.root / "old.txt"
        f.write_text("old", encoding="utf-8")
        ten_days_ago = time.time() - (10 * 86400)
        os.utime(f, (ten_days_ago, ten_days_ago))

        self.assertTrue(age_days_filter(f, 5))
        self.assertTrue(age_days_filter(f, {"greater_than": 9, "less_than": 11}))
        self.assertFalse(age_days_filter(f, {"greater_than": 15}))
        self.assertFalse(age_days_filter(f, {"greater_than": "invalid"}))
        self.assertFalse(age_days_filter(f, True))

    def test_url_filter_case_insensitive_and_cached(self) -> None:
        f = self.root / "downloaded.pdf"
        f.write_bytes(b"%PDF")
        with mock.patch(
            "smart_file_manager.matchers.get_origin_url",
            return_value="https://Docs.Example.COM/files/report.pdf",
        ) as mocked:
            ctx = FileContext(f)
            self.assertTrue(url_filter(ctx, "example.com"))
            self.assertTrue(url_filter(ctx, ["other.org", "docs.example.com"]))
            self.assertFalse(url_filter(ctx, "github.com"))
            # get_origin_url should only be called once due to FileContext caching
            self.assertEqual(mocked.call_count, 1)

    def test_contains_text_streaming_across_chunk_boundary(self) -> None:
        f = self.root / "chunked.txt"
        # Place keyword right across a 32-byte chunk boundary
        f.write_text(("a" * 28) + "CONFIDENTIAL" + ("b" * 40), encoding="utf-8")
        self.assertTrue(contains_text_filter(f, "confidential", chunk_size=32))
        self.assertFalse(contains_text_filter(f, "secret", chunk_size=32))

    def test_contains_text_skips_binary_and_oversized_files(self) -> None:
        bin_file = self.root / "binary.dat"
        bin_file.write_bytes(b"\x00\x01\x02secret\x00\x03")
        self.assertFalse(contains_text_filter(bin_file, "secret"))

        big_text = self.root / "big.txt"
        big_text.write_text("secret " * 200, encoding="utf-8")
        self.assertFalse(contains_text_filter(big_text, "secret", max_bytes=100))

    def test_first_matching_rule_priority(self) -> None:
        f = self.root / "invoice.pdf"
        f.write_text("invoice total", encoding="utf-8")
        rules = [
            Rule(index=1, when={"extension": "txt"}, action="remove"),
            Rule(index=2, when={"extension": "pdf"}, action="move", dest="PDFs"),
            Rule(index=3, when={"name": "invoice*"}, action="remove"),
        ]
        matched = first_matching_rule(f, rules)
        self.assertIsNotNone(matched)
        assert isinstance(matched, Rule)
        self.assertEqual(matched.index, 2)

    def test_empty_when_never_matches(self) -> None:
        f = self.root / "a.txt"
        f.write_text("x", encoding="utf-8")
        self.assertFalse(matches(f, {}))


if __name__ == "__main__":
    unittest.main()
