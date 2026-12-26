"""Safe, deterministic filesystem scanner with destination pruning, settle-time, and exclusions."""

from __future__ import annotations

import fnmatch
import logging
import os
import time
from collections.abc import Iterable, Sequence
from pathlib import Path

from smart_file_manager.actions import resolve_destination
from smart_file_manager.models import DEFAULT_IGNORE_EXTENSIONS, Rule

logger = logging.getLogger(__name__)


def collect_destination_dirs(
    rules: Sequence[Rule],
    *,
    dest_base: Path | None = None,
) -> set[Path]:
    """Collect static destination directories (or static prefixes of template destinations)."""
    dirs: set[Path] = set()
    for rule in rules:
        if not rule.enabled:
            continue
        if rule.action in ("move", "copy", "archive", "symlink") and rule.dest:
            dest_str = rule.dest
            if "{" in dest_str:
                # Extract the static prefix before the first dynamic placeholder segment
                parts = Path(dest_str).parts
                static_parts: list[str] = []
                for part in parts:
                    if "{" in part:
                        break
                    static_parts.append(part)
                if not static_parts:
                    continue
                dest_str = str(Path(*static_parts))
            dirs.add(resolve_destination(dest_str, dest_base=dest_base))
    return dirs


def _is_under_any(path: Path, roots: set[Path]) -> bool:
    if not roots:
        return False
    return path in roots or any(parent in roots for parent in path.parents)


def _matches_exclude(rel_posix: str, filename: str, patterns: Sequence[str]) -> bool:
    return any(
        fnmatch.fnmatch(filename, pat) or fnmatch.fnmatch(rel_posix, pat)
        for pat in patterns
    )


def _passes_min_age(path: Path, min_age_seconds: float, now: float) -> bool:
    if min_age_seconds <= 0:
        return True
    try:
        return (now - path.stat().st_mtime) >= min_age_seconds
    except OSError:
        return False


def scan_directory(
    base_dir: str | Path,
    *,
    recursive: bool = False,
    skip_dirs: Iterable[str | Path] | None = None,
    ignore_extensions: Iterable[str] = DEFAULT_IGNORE_EXTENSIONS,
    exclude_patterns: Sequence[str] = (),
    min_age_seconds: float = 0.0,
) -> list[Path]:
    """Scan `base_dir` for regular non-symlink files.

    - Prunes `skip_dirs` during recursive traversal so destination folders are never re-scanned.
    - Skips in-progress download extensions in `ignore_extensions`.
    - Skips files modified more recently than `min_age_seconds` (prevents grabbing partial writes).
    - Skips paths matching any glob in `exclude_patterns`.
    - Logs and continues on unreadable directories instead of crashing.
    - Returns a deterministically sorted list of resolved file paths.
    """
    base = Path(base_dir).expanduser().resolve()
    if not base.is_dir():
        return []

    resolved_skips: set[Path] = set()
    if skip_dirs:
        for d in skip_dirs:
            if d is not None:
                resolved_skips.add(Path(d).expanduser().resolve())

    ignored_exts: set[str] = {
        ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        for ext in ignore_extensions
        if ext
    }

    now = time.time()
    files: list[Path] = []

    if not recursive:
        try:
            with os.scandir(base) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError as exc:
                        logger.warning("Skipping inaccessible entry %s: %s", entry.path, exc)
                        continue

                    file_path = Path(entry.path).resolve()
                    if _is_under_any(file_path, resolved_skips):
                        continue
                    if file_path.suffix.lower() in ignored_exts:
                        continue
                    if exclude_patterns and _matches_exclude(
                        file_path.name, file_path.name, exclude_patterns
                    ):
                        continue
                    if not _passes_min_age(file_path, min_age_seconds, now):
                        continue
                    files.append(file_path)
        except OSError as exc:
            logger.error("Failed to scan directory %s: %s", base, exc)
            return []
        files.sort()
        return files

    def _on_walk_error(exc: OSError) -> None:
        logger.warning("Skipping unreadable directory during scan: %s", exc)

    for root, dirnames, filenames in os.walk(base, followlinks=False, onerror=_on_walk_error):
        root_path = Path(root).resolve()

        kept_dirs: list[str] = []
        for dname in dirnames:
            child = root_path / dname
            if child.is_symlink():
                continue
            child_resolved = child.resolve()
            if _is_under_any(child_resolved, resolved_skips):
                continue
            if exclude_patterns:
                rel_dir = child_resolved.relative_to(base).as_posix()
                if _matches_exclude(rel_dir, dname, exclude_patterns):
                    continue
            kept_dirs.append(dname)
        dirnames[:] = sorted(kept_dirs)

        for fname in filenames:
            fpath = root_path / fname
            try:
                if fpath.is_symlink() or not fpath.is_file():
                    continue
            except OSError as exc:
                logger.warning("Skipping inaccessible file %s: %s", fpath, exc)
                continue

            resolved = fpath.resolve()
            if _is_under_any(resolved, resolved_skips):
                continue
            if resolved.suffix.lower() in ignored_exts:
                continue
            if exclude_patterns:
                rel_file = resolved.relative_to(base).as_posix()
                if _matches_exclude(rel_file, fname, exclude_patterns):
                    continue
            if not _passes_min_age(resolved, min_age_seconds, now):
                continue
            files.append(resolved)

    files.sort()
    return files


def prune_empty_dirs(
    base_dir: str | Path,
    *,
    skip_dirs: Iterable[str | Path] | None = None,
    dry_run: bool = False,
) -> list[Path]:
    """Remove empty subdirectories inside `base_dir` (bottom-up), never deleting `base_dir` itself."""
    base = Path(base_dir).expanduser().resolve()
    if not base.is_dir():
        return []

    resolved_skips: set[Path] = set()
    if skip_dirs:
        for d in skip_dirs:
            if d is not None:
                resolved_skips.add(Path(d).expanduser().resolve())

    pruned: list[Path] = []
    # Walk bottom-up so nested empty directories collapse cleanly
    for root, _dirnames, _filenames in os.walk(base, topdown=False, followlinks=False):
        current = Path(root).resolve()
        if current == base:
            continue
        if _is_under_any(current, resolved_skips):
            continue
        try:
            if not any(current.iterdir()):
                if not dry_run:
                    current.rmdir()
                pruned.append(current)
        except OSError as exc:
            logger.debug("Could not prune directory %s: %s", current, exc)

    pruned.sort()
    return pruned

