"""Backwards-compatible CLI entrypoint forwarding to smart_file_manager.cli."""

from __future__ import annotations

import sys
from pathlib import Path

from smart_file_manager.cli import main, resolve_path
from smart_file_manager.scanner import scan_directory


def scan(base_dir: Path | str, recursive: bool, skip_dir: Path | str | None = None) -> list[str]:
    """Backwards-compatible scan helper returning string file paths."""
    skip_dirs = [skip_dir] if skip_dir is not None else None
    return [str(p) for p in scan_directory(base_dir, recursive=recursive, skip_dirs=skip_dirs)]


__all__ = ["main", "resolve_path", "scan"]

if __name__ == "__main__":
    sys.exit(main())
