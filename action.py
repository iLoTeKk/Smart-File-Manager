"""Backwards-compatible shim forwarding to smart_file_manager.actions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from smart_file_manager.actions import (
    archive_action as _archive_action,
    copy_action as _copy_action,
    move_action as _move_action,
    remove_action as _remove_action,
    rename_action as _rename_action,
    run_action as _run_action,
)
from smart_file_manager.models import ActionStatus


def archive_action(source: str | Path, destination: str | Path, format: str = "zip") -> bool:
    result = _archive_action(source, destination, format)
    return result.status in (ActionStatus.SUCCEEDED, ActionStatus.SKIPPED)


def move_action(path: str | Path, destination: str | Path) -> bool:
    result = _move_action(path, destination)
    return result.status in (ActionStatus.SUCCEEDED, ActionStatus.SKIPPED)


def copy_action(path: str | Path, destination: str | Path) -> bool:
    result = _copy_action(path, destination)
    return result.status in (ActionStatus.SUCCEEDED, ActionStatus.SKIPPED)


def remove_action(path: str | Path) -> bool:
    result = _remove_action(path)
    return result.status is ActionStatus.SUCCEEDED


def rename_action(path: str | Path, format: str) -> bool:
    result = _rename_action(path, format)
    return result.status in (ActionStatus.SUCCEEDED, ActionStatus.SKIPPED)


def run_action(path: str | Path, rules: dict[str, Any], dry_run: bool = False) -> bool:
    result = _run_action(path, rules, dry_run=dry_run)
    return result.status is not ActionStatus.FAILED


__all__ = [
    "archive_action",
    "copy_action",
    "move_action",
    "remove_action",
    "rename_action",
    "run_action",
]
