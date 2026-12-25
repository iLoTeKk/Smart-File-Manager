"""Backwards-compatible shim forwarding to smart_file_manager.matchers."""

from __future__ import annotations

from smart_file_manager.matchers import (
    MATCHERS,
    FileContext,
    age_days_filter,
    contains_text_filter,
    extension_filter,
    first_matching_rule,
    get_origin_url,
    matches,
    name_filter,
    parse_size_in_mb as _parse_size_in_mb,
    size_filter,
    url_filter,
)

__all__ = [
    "MATCHERS",
    "FileContext",
    "age_days_filter",
    "contains_text_filter",
    "extension_filter",
    "first_matching_rule",
    "get_origin_url",
    "matches",
    "name_filter",
    "size_filter",
    "url_filter",
    "_parse_size_in_mb",
]
