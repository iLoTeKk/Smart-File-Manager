"""File matching engine with metadata caching, duplicate detection, and boolean combinators."""

from __future__ import annotations

import fnmatch
import logging
import os
import platform
import plistlib
import re
import subprocess
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from smart_file_manager.categories import classify_category, compute_sha256, guess_mime_type
from smart_file_manager.models import Rule

logger = logging.getLogger(__name__)

# Streaming limits for contains_text_filter
DEFAULT_TEXT_CHUNK_SIZE = 65_536  # 64 KiB
DEFAULT_MAX_TEXT_SCAN_BYTES = 50 * 1024 * 1024  # 50 MiB

# Evaluate cheap in-memory/stat filters before expensive I/O filters
_FILTER_PRIORITY: dict[str, int] = {
    "is_hidden": 0,
    "extension": 1,
    "category": 2,
    "mime_type": 3,
    "name": 4,
    "regex": 5,
    "is_empty": 6,
    "size_mb": 7,
    "age_days": 8,
    "created_days": 9,
    "url": 10,
    "duplicate": 11,
    "contains_text": 12,
    "not": 13,
    "any": 14,
}

_SIZE_MULTIPLIERS: tuple[tuple[str, float], ...] = (
    ("TB", 1024.0 * 1024.0),
    ("GB", 1024.0),
    ("MB", 1.0),
    ("KB", 1.0 / 1024.0),
    ("B", 1.0 / (1024.0 * 1024.0)),
)

_UNSET = object()


def parse_size_in_mb(val: Any) -> float | None:
    """Parse a non-negative numeric value or size string ('500KB', '2MB', '1GB', '1TB') into MB."""
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if val >= 0 else None
    if isinstance(val, str):
        cleaned = val.strip().upper()
        if not cleaned:
            return None
        for unit, mult in _SIZE_MULTIPLIERS:
            if cleaned.endswith(unit):
                num_str = cleaned[: -len(unit)].strip()
                if not num_str:
                    return None
                try:
                    num = float(num_str)
                    return num * mult if num >= 0 else None
                except ValueError:
                    return None
        try:
            num = float(cleaned)
            return num if num >= 0 else None
        except ValueError:
            return None
    return None


def parse_non_negative_float(val: Any) -> float | None:
    """Parse a non-negative float, explicitly rejecting booleans."""
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if val >= 0 else None
    if isinstance(val, str):
        try:
            num = float(val.strip())
            return num if num >= 0 else None
        except ValueError:
            return None
    return None


def get_origin_url(path: str | Path) -> str | None:
    """Extract the browser download origin URL from OS-specific file metadata."""
    path_str = str(path)
    os_type = platform.system()

    if os_type == "Windows":
        try:
            with open(path_str + ":Zone.Identifier", "r", encoding="utf-8", errors="ignore") as f:
                lines = f.read().splitlines()
            for key in ("HostUrl=", "ReferrerUrl="):
                for line in lines:
                    if line.startswith(key):
                        url = line.strip().removeprefix(key)
                        if url:
                            return url
        except OSError:
            pass
        return None

    if os_type == "Darwin":
        try:
            result = subprocess.run(
                ["xattr", "-px", "com.apple.metadata:kMDItemWhereFroms", path_str],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            hex_text = "".join(result.stdout.split())
            if not hex_text:
                return None
            parsed = plistlib.loads(bytes.fromhex(hex_text))
            if isinstance(parsed, list) and parsed:
                return str(parsed[0])
        except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
            return None
        return None

    # Linux / POSIX xattr
    getxattr = getattr(os, "getxattr", None)
    if getxattr is None:
        return None
    try:
        raw = getxattr(path_str, "user.xdg.origin.url")
        return raw.decode("utf-8", errors="ignore")
    except OSError:
        return None


class DuplicateTracker:
    """Tracks content duplicates across a scan using size pre-filtering + SHA-256."""

    def __init__(self, paths: Iterable[Path] = ()) -> None:
        self._size_counts: Counter[int] = Counter()
        self._has_preindex = False
        for p in paths:
            try:
                sz = p.stat().st_size
                if sz > 0:
                    self._size_counts[sz] += 1
                    self._has_preindex = True
            except OSError:
                continue
        self._seen_hashes: dict[str, Path] = {}

    def is_duplicate(self, ctx: FileContext) -> bool:
        """Return True if `ctx` has identical content to an earlier non-empty file."""
        st = ctx.stat
        if st is None or st.st_size == 0:
            return False
        if self._has_preindex and self._size_counts.get(st.st_size, 0) < 2:
            return False

        digest = ctx.sha256
        if not digest:
            return False

        resolved = ctx.path.resolve()
        first_seen = self._seen_hashes.get(digest)
        if first_seen is None:
            self._seen_hashes[digest] = resolved
            return False
        return first_seen != resolved


class FileContext:
    """Per-file cached metadata context to avoid repeated syscalls across rules."""

    def __init__(
        self,
        path: str | Path,
        *,
        now: float | None = None,
        duplicate_tracker: DuplicateTracker | None = None,
    ) -> None:
        self.path = Path(path)
        self._now = now if now is not None else time.time()
        self.duplicate_tracker = duplicate_tracker
        self._stat: os.stat_result | None | object = _UNSET
        self._origin_url: str | None | object = _UNSET
        self._category: str | object = _UNSET
        self._mime_type: str | object = _UNSET
        self._sha256: str | None | object = _UNSET
        self._is_dup: bool | object = _UNSET

    @property
    def filename(self) -> str:
        return self.path.name

    @property
    def extension(self) -> str:
        return self.path.suffix.lstrip(".").lower()

    @property
    def stat(self) -> os.stat_result | None:
        if self._stat is _UNSET:
            try:
                self._stat = self.path.stat()
            except OSError:
                self._stat = None
        return self._stat  # type: ignore[return-value]

    @property
    def size_mb(self) -> float | None:
        st = self.stat
        if st is None:
            return None
        return st.st_size / (1024.0 * 1024.0)

    @property
    def age_days(self) -> float | None:
        st = self.stat
        if st is None:
            return None
        return (self._now - st.st_mtime) / 86400.0

    @property
    def created_days(self) -> float | None:
        st = self.stat
        if st is None:
            return None
        ctime = getattr(st, "st_birthtime", None)
        if ctime is None:
            ctime = st.st_ctime
        return (self._now - ctime) / 86400.0

    @property
    def origin_url(self) -> str | None:
        if self._origin_url is _UNSET:
            self._origin_url = get_origin_url(self.path)
        return self._origin_url  # type: ignore[return-value]

    @property
    def category(self) -> str:
        if self._category is _UNSET:
            self._category = classify_category(self.path)
        return self._category  # type: ignore[return-value]

    @property
    def mime_type(self) -> str:
        if self._mime_type is _UNSET:
            self._mime_type = guess_mime_type(self.path)
        return self._mime_type  # type: ignore[return-value]

    @property
    def sha256(self) -> str | None:
        if self._sha256 is _UNSET:
            self._sha256 = compute_sha256(self.path)
        return self._sha256  # type: ignore[return-value]

    @property
    def is_duplicate(self) -> bool:
        if self._is_dup is _UNSET:
            if self.duplicate_tracker is None:
                self._is_dup = False
            else:
                self._is_dup = self.duplicate_tracker.is_duplicate(self)
        return self._is_dup  # type: ignore[return-value]


def _ensure_context(path_or_ctx: str | Path | FileContext) -> FileContext:
    if isinstance(path_or_ctx, FileContext):
        return path_or_ctx
    return FileContext(path_or_ctx)


def extension_filter(path: str | Path | FileContext, extensions: str | Sequence[str]) -> bool:
    """Return True if the file's extension matches (case-insensitive, leading dot ignored)."""
    ctx = _ensure_context(path)
    if isinstance(extensions, str):
        ext_list: Sequence[str] = [extensions]
    elif isinstance(extensions, Sequence):
        ext_list = extensions
    else:
        return False

    file_ext = ctx.extension
    return any(
        isinstance(ext, str) and file_ext == ext.lstrip(".").lower()
        for ext in ext_list
    )


def category_filter(path: str | Path | FileContext, categories: str | Sequence[str]) -> bool:
    """Return True if the file's high-level category matches."""
    ctx = _ensure_context(path)
    if isinstance(categories, str):
        cat_list: Sequence[str] = [categories]
    elif isinstance(categories, Sequence):
        cat_list = categories
    else:
        return False

    file_cat = ctx.category
    return any(isinstance(c, str) and file_cat == c.strip().lower() for c in cat_list)


def mime_type_filter(path: str | Path | FileContext, patterns: str | Sequence[str]) -> bool:
    """Return True if the file's guessed MIME type matches wildcard pattern(s) (e.g. 'image/*')."""
    ctx = _ensure_context(path)
    mime = ctx.mime_type
    if isinstance(patterns, str):
        pat_list: Sequence[str] = [patterns]
    elif isinstance(patterns, Sequence):
        pat_list = patterns
    else:
        return False

    return any(isinstance(p, str) and p and fnmatch.fnmatch(mime, p.strip().lower()) for p in pat_list)


def url_filter(path: str | Path | FileContext, url: str | Sequence[str]) -> bool:
    """Return True if the file's origin URL contains the given substring(s) (case-insensitive)."""
    ctx = _ensure_context(path)
    file_url = ctx.origin_url
    if not file_url:
        return False
    file_url_lower = file_url.lower()
    if isinstance(url, str):
        return bool(url) and url.lower() in file_url_lower
    if isinstance(url, Sequence):
        return any(isinstance(u, str) and u and u.lower() in file_url_lower for u in url)
    return False


def _eval_numeric_range(actual: float | None, spec: Any, parser: Any) -> bool:
    if actual is None:
        return False
    if isinstance(spec, Mapping):
        if not spec:
            return False
        if "greater_than" in spec:
            gt = parser(spec["greater_than"])
            if gt is None or not (actual > gt):
                return False
        if "less_than" in spec:
            lt = parser(spec["less_than"])
            if lt is None or not (actual < lt):
                return False
        return True
    target = parser(spec)
    return actual >= target if target is not None else False


def size_filter(path: str | Path | FileContext, size: Any) -> bool:
    """Filter by file size in MB (number, size string like '10MB', or range dict)."""
    ctx = _ensure_context(path)
    return _eval_numeric_range(ctx.size_mb, size, parse_size_in_mb)


def age_days_filter(path: str | Path | FileContext, age: Any) -> bool:
    """Filter by file age in days since last modification."""
    ctx = _ensure_context(path)
    return _eval_numeric_range(ctx.age_days, age, parse_non_negative_float)


def created_days_filter(path: str | Path | FileContext, age: Any) -> bool:
    """Filter by file age in days since creation (birthtime, falling back to ctime)."""
    ctx = _ensure_context(path)
    return _eval_numeric_range(ctx.created_days, age, parse_non_negative_float)


def name_filter(path: str | Path | FileContext, name: str | Sequence[str]) -> bool:
    """Filter by filename matching wildcard pattern(s) (e.g. 'Screenshot*', '*2026*')."""
    ctx = _ensure_context(path)
    filename = ctx.filename
    if isinstance(name, str):
        return bool(name) and fnmatch.fnmatch(filename, name)
    if isinstance(name, Sequence):
        return any(isinstance(pat, str) and pat and fnmatch.fnmatch(filename, pat) for pat in name)
    return False


def regex_filter(path: str | Path | FileContext, pattern: str | Sequence[str]) -> bool:
    """Filter by filename matching regular expression(s)."""
    ctx = _ensure_context(path)
    filename = ctx.filename
    patterns: Sequence[str]
    if isinstance(pattern, str):
        patterns = [pattern]
    elif isinstance(pattern, Sequence):
        patterns = pattern
    else:
        return False

    for pat in patterns:
        if not isinstance(pat, str) or not pat:
            continue
        try:
            if re.search(pat, filename) is not None:
                return True
        except re.error:
            return False
    return False


def is_empty_filter(path: str | Path | FileContext, expected: Any) -> bool:
    """Filter by whether a file is 0 bytes."""
    if not isinstance(expected, bool):
        return False
    ctx = _ensure_context(path)
    st = ctx.stat
    if st is None:
        return False
    return (st.st_size == 0) is expected


def is_hidden_filter(path: str | Path | FileContext, expected: Any) -> bool:
    """Filter by whether a filename starts with a dot (hidden file)."""
    if not isinstance(expected, bool):
        return False
    ctx = _ensure_context(path)
    return ctx.filename.startswith(".") is expected


def duplicate_filter(path: str | Path | FileContext, expected: Any) -> bool:
    """Filter by whether a file is an exact SHA-256 duplicate of an earlier file in the scan."""
    if not isinstance(expected, bool):
        return False
    ctx = _ensure_context(path)
    return ctx.is_duplicate is expected


def contains_text_filter(
    path: str | Path | FileContext,
    text: str | Sequence[str],
    *,
    max_bytes: int = DEFAULT_MAX_TEXT_SCAN_BYTES,
    chunk_size: int = DEFAULT_TEXT_CHUNK_SIZE,
) -> bool:
    """Stream-search a text file for case-insensitive substring(s)."""
    ctx = _ensure_context(path)
    if isinstance(text, str):
        needles = [text.lower()] if text else []
    elif isinstance(text, Sequence):
        needles = [t.lower() for t in text if isinstance(t, str) and t]
    else:
        return False

    if not needles:
        return False

    st = ctx.stat
    if st is None or st.st_size == 0:
        return False
    if st.st_size > max_bytes:
        logger.debug(
            "Skipping contains_text scan for %s (%d bytes > %d max_bytes)",
            ctx.path,
            st.st_size,
            max_bytes,
        )
        return False

    try:
        with open(ctx.path, "rb") as bf:
            sample = bf.read(8192)
            if b"\x00" in sample:
                return False
    except OSError:
        return False

    overlap = max(len(n) for n in needles) - 1
    try:
        with open(ctx.path, "r", encoding="utf-8", errors="ignore") as f:
            tail = ""
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    return False
                haystack = tail + chunk.lower()
                if any(needle in haystack for needle in needles):
                    return True
                tail = haystack[-overlap:] if overlap > 0 else ""
    except OSError:
        return False


def _not_filter(ctx: FileContext, sub_when: Any) -> bool:
    if not isinstance(sub_when, Mapping) or not sub_when:
        return False
    return not matches(ctx, sub_when)


def _any_filter(ctx: FileContext, branches: Any) -> bool:
    if not isinstance(branches, Sequence) or isinstance(branches, (str, bytes)) or not branches:
        return False
    return any(isinstance(b, Mapping) and matches(ctx, b) for b in branches)


MATCHERS = {
    "extension": extension_filter,
    "category": category_filter,
    "mime_type": mime_type_filter,
    "size_mb": size_filter,
    "age_days": age_days_filter,
    "created_days": created_days_filter,
    "name": name_filter,
    "regex": regex_filter,
    "url": url_filter,
    "contains_text": contains_text_filter,
    "is_empty": is_empty_filter,
    "is_hidden": is_hidden_filter,
    "duplicate": duplicate_filter,
    "not": _not_filter,
    "any": _any_filter,
}


def matches(path: str | Path | FileContext, when: Mapping[str, Any]) -> bool:
    """Return True if all predicates in `when` match the file (logical AND)."""
    if not when:
        return False
    ctx = _ensure_context(path)
    ordered_items = sorted(when.items(), key=lambda kv: _FILTER_PRIORITY.get(kv[0], 99))
    for key, value in ordered_items:
        check = MATCHERS.get(key)
        if check is None or not check(ctx, value):
            return False
    return True


def first_matching_rule(
    path: str | Path | FileContext,
    rules: Sequence[Rule | Mapping[str, Any]],
) -> Rule | Mapping[str, Any] | None:
    """Return the first enabled rule whose `when` conditions match the file, or None."""
    ctx = _ensure_context(path)
    for rule in rules:
        if isinstance(rule, Rule):
            if not rule.enabled:
                continue
            when = rule.when
        else:
            if not rule.get("enabled", True):
                continue
            when = rule["when"]
        if matches(ctx, when):
            return rule
    return None
