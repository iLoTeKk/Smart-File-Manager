"""Configuration loading and strict multi-error schema validation."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from smart_file_manager.categories import SUPPORTED_CATEGORIES
from smart_file_manager.matchers import parse_non_negative_float, parse_size_in_mb
from smart_file_manager.models import (
    CONFLICT_POLICIES,
    DEFAULT_IGNORE_EXTENSIONS,
    AppConfig,
    Rule,
)

ACTIONS: tuple[str, ...] = ("move", "copy", "archive", "rename", "trash", "remove", "symlink")
FILTERS: tuple[str, ...] = (
    "url",
    "extension",
    "category",
    "mime_type",
    "size_mb",
    "age_days",
    "created_days",
    "name",
    "regex",
    "contains_text",
    "is_empty",
    "is_hidden",
    "duplicate",
    "not",
    "any",
)
ARCHIVE_FORMATS: tuple[str, ...] = ("zip", "tar", "tar.gz")
REQUIRED_RULE_KEYS: tuple[str, ...] = ("when", "action")
ALLOWED_TOP_LEVEL_KEYS: frozenset[str] = frozenset({"rules", "ignore_extensions", "defaults"})
ALLOWED_DEFAULTS_KEYS: frozenset[str] = frozenset({"on_conflict", "dest_base"})
ALLOWED_RULE_KEYS: frozenset[str] = frozenset(
    {
        "when",
        "action",
        "dest",
        "format",
        "name",
        "description",
        "enabled",
        "on_conflict",
        "continue",
    }
)
ALLOWED_RANGE_KEYS: frozenset[str] = frozenset({"greater_than", "less_than"})


class ConfigError(Exception):
    """Raised when configuration loading or validation fails."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        message = "Configuration validation failed:\n" + "\n".join(
            f"  - {err}" for err in errors
        )
        super().__init__(message)


def _is_non_empty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_str_or_str_list(val: Any) -> bool:
    if _is_non_empty_str(val):
        return True
    if isinstance(val, list) and len(val) > 0:
        return all(_is_non_empty_str(item) for item in val)
    return False


def _validate_range(
    rule_label: str,
    field: str,
    value: Any,
    parser: Any,
    errors: list[str],
) -> None:
    if isinstance(value, dict):
        if not value:
            errors.append(f'{rule_label}: "{field}" range object cannot be empty')
            return
        unknown = sorted(set(value.keys()) - ALLOWED_RANGE_KEYS)
        if unknown:
            errors.append(
                f'{rule_label}: unknown key(s) {unknown} in "{field}"; '
                f"allowed keys: {sorted(ALLOWED_RANGE_KEYS)}"
            )
        if not (set(value.keys()) & ALLOWED_RANGE_KEYS):
            errors.append(
                f'{rule_label}: "{field}" must contain "greater_than" and/or "less_than"'
            )
            return

        gt_val = None
        lt_val = None
        if "greater_than" in value:
            gt_val = parser(value["greater_than"])
            if gt_val is None:
                errors.append(
                    f'{rule_label}: invalid "greater_than" value '
                    f'{value["greater_than"]!r} in "{field}"'
                )
        if "less_than" in value:
            lt_val = parser(value["less_than"])
            if lt_val is None:
                errors.append(
                    f'{rule_label}: invalid "less_than" value '
                    f'{value["less_than"]!r} in "{field}"'
                )
        if gt_val is not None and lt_val is not None and gt_val >= lt_val:
            errors.append(
                f'{rule_label}: "{field}" has greater_than ({gt_val}) >= less_than ({lt_val})'
            )
    else:
        if parser(value) is None:
            errors.append(f'{rule_label}: invalid value {value!r} for "{field}"')


def _validate_when(
    rule_label: str,
    when: Any,
    errors: list[str],
    prefix: str = "when",
) -> None:
    if not isinstance(when, dict) or not when:
        errors.append(f'{rule_label}: "{prefix}" must be a non-empty object')
        return

    for key, val in when.items():
        field_path = f"{prefix}.{key}"
        if key not in FILTERS:
            errors.append(
                f'{rule_label}: invalid filter "{key}" inside "{prefix}"; '
                f"supported filters: {list(FILTERS)}"
            )
            continue

        if key == "size_mb":
            _validate_range(rule_label, field_path, val, parse_size_in_mb, errors)
        elif key in ("age_days", "created_days"):
            _validate_range(rule_label, field_path, val, parse_non_negative_float, errors)
        elif key in ("is_empty", "is_hidden", "duplicate"):
            if not isinstance(val, bool):
                errors.append(f'{rule_label}: "{field_path}" must be a boolean (true or false)')
        elif key == "category":
            if not _is_str_or_str_list(val):
                errors.append(
                    f'{rule_label}: "{field_path}" must be a non-empty string or list of categories'
                )
            else:
                cats = [val] if isinstance(val, str) else val
                invalid_cats = [c for c in cats if c.strip().lower() not in SUPPORTED_CATEGORIES]
                if invalid_cats:
                    errors.append(
                        f'{rule_label}: invalid category {invalid_cats} in "{field_path}"; '
                        f"supported categories: {list(SUPPORTED_CATEGORIES)}"
                    )
        elif key == "regex":
            if not _is_str_or_str_list(val):
                errors.append(
                    f'{rule_label}: "{field_path}" must be a non-empty regex string or list'
                )
            else:
                pats = [val] if isinstance(val, str) else val
                for pat in pats:
                    try:
                        re.compile(pat)
                    except re.error as exc:
                        errors.append(
                            f'{rule_label}: invalid regular expression {pat!r} in "{field_path}": {exc}'
                        )
        elif key in ("extension", "name", "url", "contains_text", "mime_type"):
            if not _is_str_or_str_list(val):
                errors.append(
                    f'{rule_label}: "{field_path}" must be a non-empty string or list of non-empty strings'
                )
        elif key == "not":
            _validate_when(rule_label, val, errors, prefix=field_path)
        elif key == "any":
            if not isinstance(val, list) or len(val) == 0:
                errors.append(
                    f'{rule_label}: "{field_path}" must be a non-empty list of condition objects'
                )
            else:
                for i, branch in enumerate(val):
                    _validate_when(rule_label, branch, errors, prefix=f"{field_path}[{i}]")


def _validate_rename_format(rule_label: str, fmt: Any, errors: list[str]) -> None:
    if not _is_non_empty_str(fmt):
        errors.append(f'{rule_label}: "format" must be a non-empty string for "rename" action')
        return
    if "/" in fmt or "\\" in fmt or ".." in fmt:
        errors.append(
            f'{rule_label}: "format" ({fmt!r}) must not contain path separators or ".."'
        )
    if fmt.strip() in (".", ".."):
        errors.append(f'{rule_label}: "format" ({fmt!r}) is not a valid filename')


def validate_config_data(data: Any) -> AppConfig:
    """Validate parsed JSON data and return an immutable AppConfig.

    Collects all validation errors and raises ConfigError if any are found.
    """
    errors: list[str] = []

    if not isinstance(data, dict):
        raise ConfigError(["Root JSON value must be an object containing a 'rules' list"])

    unknown_top = sorted(set(data.keys()) - ALLOWED_TOP_LEVEL_KEYS)
    if unknown_top:
        errors.append(
            f"Unknown top-level key(s): {unknown_top}; allowed keys: {sorted(ALLOWED_TOP_LEVEL_KEYS)}"
        )

    # Validate optional ignore_extensions
    ignore_extensions = DEFAULT_IGNORE_EXTENSIONS
    if "ignore_extensions" in data:
        raw_ignore = data["ignore_extensions"]
        if not isinstance(raw_ignore, list) or not all(
            isinstance(ext, str) and ext.strip() for ext in raw_ignore
        ):
            errors.append('"ignore_extensions" must be a list of non-empty strings')
        else:
            ignore_extensions = tuple(
                ext if ext.startswith(".") else f".{ext}"
                for ext in (e.strip().lower() for e in raw_ignore)
            )

    # Validate optional defaults
    default_on_conflict = "rename"
    dest_base: str | None = None
    if "defaults" in data:
        defaults = data["defaults"]
        if not isinstance(defaults, dict):
            errors.append('"defaults" must be a JSON object')
        else:
            unknown_def = sorted(set(defaults.keys()) - ALLOWED_DEFAULTS_KEYS)
            if unknown_def:
                errors.append(
                    f'Unknown key(s) in "defaults": {unknown_def}; '
                    f"allowed keys: {sorted(ALLOWED_DEFAULTS_KEYS)}"
                )
            if "on_conflict" in defaults:
                oc = defaults["on_conflict"]
                if not isinstance(oc, str) or oc not in CONFLICT_POLICIES:
                    errors.append(
                        f'Invalid "defaults.on_conflict" {oc!r}; '
                        f"supported policies: {list(CONFLICT_POLICIES)}"
                    )
                else:
                    default_on_conflict = oc
            if "dest_base" in defaults:
                db = defaults["dest_base"]
                if db is not None and not _is_non_empty_str(db):
                    errors.append('"defaults.dest_base" must be a non-empty string path')
                else:
                    dest_base = db

    if "rules" not in data:
        errors.append('"rules" key is missing from configuration')
        raise ConfigError(errors)

    raw_rules = data["rules"]
    if not isinstance(raw_rules, list):
        errors.append('"rules" must be a list of rule objects')
        raise ConfigError(errors)

    parsed_rules: list[Rule] = []
    for idx, row in enumerate(raw_rules, start=1):
        rule_label = f"Rule #{idx}"
        if not isinstance(row, dict):
            errors.append(f"{rule_label}: each rule must be a JSON object")
            continue

        unknown_keys = sorted(set(row.keys()) - ALLOWED_RULE_KEYS)
        if unknown_keys:
            errors.append(
                f"{rule_label}: unknown key(s) {unknown_keys}; "
                f"allowed keys: {sorted(ALLOWED_RULE_KEYS)}"
            )

        for req in REQUIRED_RULE_KEYS:
            if req not in row:
                errors.append(f'{rule_label}: required key "{req}" is missing')

        if "name" in row and not _is_non_empty_str(row["name"]):
            errors.append(f'{rule_label}: optional "name" must be a non-empty string')

        if "description" in row and not isinstance(row["description"], str):
            errors.append(f'{rule_label}: optional "description" must be a string')

        if "enabled" in row and not isinstance(row["enabled"], bool):
            errors.append(f'{rule_label}: optional "enabled" must be a boolean')

        if "continue" in row and not isinstance(row["continue"], bool):
            errors.append(f'{rule_label}: optional "continue" must be a boolean')

        if "on_conflict" in row:
            oc = row["on_conflict"]
            if not isinstance(oc, str) or oc not in CONFLICT_POLICIES:
                errors.append(
                    f'{rule_label}: invalid "on_conflict" {oc!r}; '
                    f"supported policies: {list(CONFLICT_POLICIES)}"
                )

        if "when" in row:
            _validate_when(rule_label, row["when"], errors)

        action = row.get("action")
        if "action" in row:
            if not _is_non_empty_str(action):
                errors.append(f'{rule_label}: "action" must be a non-empty string')
            elif action not in ACTIONS:
                errors.append(
                    f'{rule_label}: invalid action "{action}"; supported actions: {list(ACTIONS)}'
                )
            else:
                if action in ("move", "copy", "archive", "symlink"):
                    if not _is_non_empty_str(row.get("dest")):
                        errors.append(
                            f'{rule_label}: action "{action}" requires a non-empty "dest" string'
                        )
                if action == "rename":
                    _validate_rename_format(rule_label, row.get("format"), errors)
                elif action == "archive":
                    fmt = row.get("format", "zip")
                    if not _is_non_empty_str(fmt) or fmt not in ARCHIVE_FORMATS:
                        errors.append(
                            f'{rule_label}: invalid archive "format" {fmt!r}; '
                            f"supported formats: {list(ARCHIVE_FORMATS)}"
                        )

        if not errors:
            parsed_rules.append(
                Rule(
                    index=idx,
                    when=dict(row["when"]),
                    action=row["action"],
                    dest=row.get("dest"),
                    format=row.get("format") or ("zip" if row["action"] == "archive" else None),
                    name=row.get("name"),
                    description=row.get("description"),
                    enabled=row.get("enabled", True),
                    on_conflict=row.get("on_conflict"),
                    continue_processing=row.get("continue", False),
                )
            )

    if errors:
        raise ConfigError(errors)

    return AppConfig(
        rules=tuple(parsed_rules),
        ignore_extensions=ignore_extensions,
        default_on_conflict=default_on_conflict,
        dest_base=dest_base,
    )


def load_config(json_path: str | Path) -> AppConfig:
    """Read, parse, and validate a JSON rules file."""
    path = Path(json_path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise ConfigError([f"Configuration file not found: {path}"]) from None
    except json.JSONDecodeError as exc:
        raise ConfigError(
            [f"Invalid JSON syntax in {path} (line {exc.lineno}, col {exc.colno}): {exc.msg}"]
        ) from None
    except OSError as exc:
        raise ConfigError([f"Failed to read configuration file {path}: {exc}"]) from None

    return validate_config_data(data)


def validate_json(json_path: str | Path) -> tuple[bool, str]:
    """Backwards-compatible validation helper returning (ok, error_message)."""
    try:
        load_config(json_path)
        return True, ""
    except ConfigError as exc:
        return False, str(exc)
