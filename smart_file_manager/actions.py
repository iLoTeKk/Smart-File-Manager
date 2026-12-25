"""Filesystem action execution with conflict policies, OS Trash, dynamic destinations, and atomic archiving."""

from __future__ import annotations

import logging
import os
import platform
import shutil
import tarfile
import tempfile
import urllib.parse
import uuid
import zipfile
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from smart_file_manager.categories import render_template
from smart_file_manager.models import ActionResult, ActionStatus, Rule

logger = logging.getLogger(__name__)


def resolve_destination(
    dest: str,
    dest_base: Path | None = None,
    *,
    src: Path | None = None,
    now: datetime | None = None,
    sha256_hex: str | None = None,
) -> Path:
    """Resolve a destination directory path, rendering dynamic tokens if `src` is provided.

    Absolute paths and `~`-prefixed paths are resolved directly.
    Relative paths are resolved against `dest_base` (defaults to `Path.home()`).
    """
    rendered = (
        render_template(dest, src, now=now, sha256_hex=sha256_hex, for_filename=False)
        if src is not None and "{" in dest
        else dest
    )
    expanded = Path(rendered).expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    base = dest_base if dest_base is not None else Path.home()
    return (base / expanded).resolve()


def _is_exact_same_path(src: Path, target: Path) -> bool:
    """Return True if src and target refer to the exact same directory and filename."""
    try:
        return src.parent.resolve() == target.parent.resolve() and src.name == target.name
    except OSError:
        return False


def _is_same_file_different_case(src: Path, target: Path) -> bool:
    """Detect case-only renames on case-insensitive filesystems (macOS/Windows)."""
    if src.name == target.name or not target.exists():
        return False
    try:
        return os.path.samefile(src, target)
    except OSError:
        return False


def _unique_target(dest_dir: Path, filename: str) -> Path:
    """Compute a non-colliding path inside `dest_dir`, appending `_1`, `_2`, ... if needed."""
    candidate = dest_dir / filename
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    p = Path(filename)
    stem, suffix = p.stem, p.suffix
    counter = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = dest_dir / f"{stem}_{counter}{suffix}"
        counter += 1
    return candidate


def _resolve_conflict(
    src: Path,
    dest_dir: Path,
    filename: str,
    on_conflict: str,
) -> tuple[Path | None, str | None, bool]:
    """Resolve destination path according to `on_conflict` policy.

    Returns `(target_path, skip_or_error_reason, is_error)`.
    If `target_path` is None, caller should SKIP (if not `is_error`) or FAIL (if `is_error`).
    """
    candidate = dest_dir / filename

    if _is_exact_same_path(src, candidate):
        return None, f"File already at destination: '{candidate}'", False

    if _is_same_file_different_case(src, candidate):
        return candidate, None, False

    exists = candidate.exists() or candidate.is_symlink()
    if not exists:
        return candidate, None, False

    if candidate.is_dir() and not candidate.is_symlink():
        return None, f"Target path is an existing directory: '{candidate}'", True

    if on_conflict == "skip":
        return None, f"Skipped due to conflict (target exists): '{candidate}'", False

    if on_conflict == "overwrite":
        return candidate, None, False

    if on_conflict == "keep_newer":
        try:
            if src.stat().st_mtime <= candidate.stat().st_mtime:
                return None, f"Skipped (existing target is newer or equal): '{candidate}'", False
            return candidate, None, False
        except OSError as exc:
            return None, f"Failed to compare modification times: {exc}", True

    if on_conflict == "keep_larger":
        try:
            if src.stat().st_size <= candidate.stat().st_size:
                return None, f"Skipped (existing target is larger or equal): '{candidate}'", False
            return candidate, None, False
        except OSError as exc:
            return None, f"Failed to compare file sizes: {exc}", True

    # Default: "rename"
    return _unique_target(dest_dir, filename), None, False


def _unique_archive_member(existing_names: set[str], src: Path) -> str:
    """Compute a non-colliding member name inside an archive."""
    arch_name = src.name
    counter = 1
    while arch_name in existing_names:
        arch_name = f"{src.stem}_{counter}{src.suffix}"
        counter += 1
    return arch_name


def _compute_rename_target(
    src: Path,
    fmt: str,
    *,
    now: datetime | None = None,
    sha256_hex: str | None = None,
) -> tuple[Path | None, str | None]:
    """Compute the destination path for a rename action, validating against path traversal."""
    if not fmt or not fmt.strip():
        return None, "Empty rename format"
    if "/" in fmt or "\\" in fmt or ".." in fmt:
        return None, f"Unsafe rename format (contains path traversal): {fmt!r}"

    new_name = render_template(fmt, src, now=now, sha256_hex=sha256_hex, for_filename=True)

    if not new_name or new_name in (".", "..") or "/" in new_name or "\\" in new_name:
        return None, f"Rendered rename target is invalid: {new_name!r}"

    target = src.parent / new_name
    try:
        if target.parent.resolve() != src.parent.resolve():
            return None, f"Rename target escapes source directory: {target}"
    except OSError as exc:
        return None, f"Failed to resolve rename target: {exc}"

    return target, None


def _archive_tar_gz(archive_path: Path, src: Path) -> str:
    """Atomically append `src` to a `.tar.gz` archive (creating it if needed)."""
    existing_names: set[str] = set()
    fd, tmp_name = tempfile.mkstemp(
        prefix=".sfm_archive_",
        suffix=".tar.gz",
        dir=str(archive_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with tarfile.open(tmp_path, "w:gz") as out_tf:
            if archive_path.exists():
                with tarfile.open(archive_path, "r:gz") as in_tf:
                    for member in in_tf.getmembers():
                        existing_names.add(member.name)
                        extracted = in_tf.extractfile(member) if member.isfile() else None
                        out_tf.addfile(member, extracted)
            arch_name = _unique_archive_member(existing_names, src)
            out_tf.add(src, arcname=arch_name)
        os.replace(tmp_path, archive_path)
        return arch_name
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def archive_action(
    source: str | Path,
    destination: str | Path,
    fmt: str = "zip",
    *,
    dry_run: bool = False,
    rule_index: int = 0,
    rule_name: str | None = None,
    now: datetime | None = None,
) -> ActionResult:
    """Append `source` to a date-stamped archive in `destination` and remove the original."""
    src = Path(source)
    dest_dir = Path(destination)
    ts = now if now is not None else datetime.now()
    archive_name = f"Archive_{ts.strftime('%d-%b-%Y')}.{fmt}"
    archive_path = dest_dir / archive_name

    if not src.exists() or not src.is_file():
        return ActionResult(
            source=src,
            target=archive_path,
            action="archive",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Source file does not exist: {src}",
        )

    try:
        if archive_path.exists() and src.resolve() == archive_path.resolve():
            return ActionResult(
                source=src,
                target=archive_path,
                action="archive",
                rule_index=rule_index,
                rule_name=rule_name,
                status=ActionStatus.SKIPPED,
                message="Skipped archiving an archive into itself",
            )
    except OSError:
        pass

    if fmt not in ("zip", "tar", "tar.gz"):
        return ActionResult(
            source=src,
            target=archive_path,
            action="archive",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Unsupported archive format: {fmt!r}",
        )

    if dry_run:
        return ActionResult(
            source=src,
            target=archive_path,
            action="archive",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.DRY_RUN,
            message=f"Would archive '{src}' into '{archive_path}' ({fmt})",
        )

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        if fmt == "zip":
            if archive_path.exists() and not zipfile.is_zipfile(archive_path):
                raise zipfile.BadZipFile(
                    f"Existing file is not a valid zip archive: {archive_path}"
                )
            with zipfile.ZipFile(archive_path, "a", zipfile.ZIP_DEFLATED) as zf:
                arch_name = _unique_archive_member(set(zf.namelist()), src)
                zf.write(src, arcname=arch_name)
        elif fmt == "tar":
            mode = "a" if archive_path.exists() else "w"
            with tarfile.open(archive_path, mode) as tf:
                arch_name = _unique_archive_member(set(tf.getnames()), src)
                tf.add(src, arcname=arch_name)
        else:
            arch_name = _archive_tar_gz(archive_path, src)

        src.unlink()
        return ActionResult(
            source=src,
            target=archive_path,
            action="archive",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.SUCCEEDED,
            message=f"Archived '{src}' -> '{archive_path}' (member: '{arch_name}')",
        )
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        logger.error("Archive failed for %s -> %s: %s", src, archive_path, exc)
        return ActionResult(
            source=src,
            target=archive_path,
            action="archive",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Archive failed: {exc}",
        )


def move_action(
    path: str | Path,
    destination: str | Path,
    *,
    dry_run: bool = False,
    on_conflict: str = "rename",
    rule_index: int = 0,
    rule_name: str | None = None,
) -> ActionResult:
    """Move a file to `destination` respecting `on_conflict`."""
    src = Path(path)
    dest_dir = Path(destination)

    if not src.exists() or not src.is_file():
        return ActionResult(
            source=src,
            target=dest_dir / src.name,
            action="move",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Source file does not exist: {src}",
        )

    target, reason, is_error = _resolve_conflict(src, dest_dir, src.name, on_conflict)
    if target is None:
        return ActionResult(
            source=src,
            target=dest_dir / src.name,
            action="move",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED if is_error else ActionStatus.SKIPPED,
            message=reason or "Skipped",
        )

    if dry_run:
        return ActionResult(
            source=src,
            target=target,
            action="move",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.DRY_RUN,
            message=f"Would move '{src}' -> '{target}'",
        )

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        if target.exists() and not _is_same_file_different_case(src, target):
            target.unlink()
        shutil.move(str(src), str(target))
        return ActionResult(
            source=src,
            target=target,
            action="move",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.SUCCEEDED,
            message=f"Moved '{src}' -> '{target}'",
        )
    except OSError as exc:
        logger.error("Move failed for %s -> %s: %s", src, target, exc)
        return ActionResult(
            source=src,
            target=target,
            action="move",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Move failed: {exc}",
        )


def copy_action(
    path: str | Path,
    destination: str | Path,
    *,
    dry_run: bool = False,
    on_conflict: str = "rename",
    rule_index: int = 0,
    rule_name: str | None = None,
) -> ActionResult:
    """Copy a file to `destination` (preserving metadata) respecting `on_conflict`."""
    src = Path(path)
    dest_dir = Path(destination)

    if not src.exists() or not src.is_file():
        return ActionResult(
            source=src,
            target=dest_dir / src.name,
            action="copy",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Source file does not exist: {src}",
        )

    target, reason, is_error = _resolve_conflict(src, dest_dir, src.name, on_conflict)
    if target is None:
        return ActionResult(
            source=src,
            target=dest_dir / src.name,
            action="copy",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED if is_error else ActionStatus.SKIPPED,
            message=reason or "Skipped",
        )

    if dry_run:
        return ActionResult(
            source=src,
            target=target,
            action="copy",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.DRY_RUN,
            message=f"Would copy '{src}' -> '{target}'",
        )

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(target))
        return ActionResult(
            source=src,
            target=target,
            action="copy",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.SUCCEEDED,
            message=f"Copied '{src}' -> '{target}'",
        )
    except OSError as exc:
        logger.error("Copy failed for %s -> %s: %s", src, target, exc)
        return ActionResult(
            source=src,
            target=target,
            action="copy",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Copy failed: {exc}",
        )


def symlink_action(
    path: str | Path,
    destination: str | Path,
    *,
    dry_run: bool = False,
    on_conflict: str = "rename",
    rule_index: int = 0,
    rule_name: str | None = None,
) -> ActionResult:
    """Create a symbolic link in `destination` pointing to `path`."""
    src = Path(path)
    dest_dir = Path(destination)

    if not src.exists() or not src.is_file():
        return ActionResult(
            source=src,
            target=dest_dir / src.name,
            action="symlink",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Source file does not exist: {src}",
        )

    target, reason, is_error = _resolve_conflict(src, dest_dir, src.name, on_conflict)
    if target is None:
        return ActionResult(
            source=src,
            target=dest_dir / src.name,
            action="symlink",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED if is_error else ActionStatus.SKIPPED,
            message=reason or "Skipped",
        )

    if dry_run:
        return ActionResult(
            source=src,
            target=target,
            action="symlink",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.DRY_RUN,
            message=f"Would symlink '{target}' -> '{src.resolve()}'",
        )

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            target.unlink()
        target.symlink_to(src.resolve())
        return ActionResult(
            source=src,
            target=target,
            action="symlink",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.SUCCEEDED,
            message=f"Created symlink '{target}' -> '{src.resolve()}'",
        )
    except OSError as exc:
        logger.error("Symlink failed for %s -> %s: %s", src, target, exc)
        return ActionResult(
            source=src,
            target=target,
            action="symlink",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Symlink failed: {exc}",
        )


def _get_trash_dirs(trash_root: Path | None = None) -> tuple[Path, Path | None]:
    """Return `(files_dir, info_dir)` for the platform's Trash location."""
    if trash_root is not None:
        return trash_root / "files", trash_root / "info"

    os_type = platform.system()
    if os_type == "Darwin":
        return Path.home() / ".Trash", None
    if os_type == "Windows":
        return Path.home() / ".smart_file_manager_trash" / "files", None

    # Linux / POSIX FreeDesktop.org XDG Trash spec
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    trash_base = base / "Trash"
    return trash_base / "files", trash_base / "info"


def trash_action(
    path: str | Path,
    *,
    dry_run: bool = False,
    rule_index: int = 0,
    rule_name: str | None = None,
    trash_root: Path | None = None,
    now: datetime | None = None,
) -> ActionResult:
    """Safely move a file to the OS Trash (reversible via `--undo`)."""
    src = Path(path)
    if not src.exists() or not src.is_file():
        return ActionResult(
            source=src,
            target=None,
            action="trash",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Source file does not exist: {src}",
        )

    files_dir, info_dir = _get_trash_dirs(trash_root=trash_root)
    target = _unique_target(files_dir, src.name)
    trash_info_path = (info_dir / f"{target.name}.trashinfo") if info_dir is not None else None

    if dry_run:
        return ActionResult(
            source=src,
            target=target,
            action="trash",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.DRY_RUN,
            message=f"Would move '{src}' to Trash ('{target}')",
            trash_info=trash_info_path,
        )

    try:
        files_dir.mkdir(parents=True, exist_ok=True)
        if info_dir is not None and trash_info_path is not None:
            info_dir.mkdir(parents=True, exist_ok=True)
            ts = now if now is not None else datetime.now()
            encoded_orig = urllib.parse.quote(str(src.resolve()), safe="/")
            info_content = (
                "[Trash Info]\n"
                f"Path={encoded_orig}\n"
                f"DeletionDate={ts.strftime('%Y-%m-%dT%H:%M:%S')}\n"
            )
            trash_info_path.write_text(info_content, encoding="utf-8")

        shutil.move(str(src), str(target))
        return ActionResult(
            source=src,
            target=target,
            action="trash",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.SUCCEEDED,
            message=f"Moved '{src}' to Trash ('{target}')",
            trash_info=trash_info_path,
        )
    except OSError as exc:
        if trash_info_path is not None:
            try:
                trash_info_path.unlink(missing_ok=True)
            except OSError:
                pass
        logger.error("Trash failed for %s: %s", src, exc)
        return ActionResult(
            source=src,
            target=target,
            action="trash",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Trash failed: {exc}",
        )


def remove_action(
    path: str | Path,
    *,
    dry_run: bool = False,
    rule_index: int = 0,
    rule_name: str | None = None,
) -> ActionResult:
    """Permanently delete a file."""
    src = Path(path)

    if not src.exists() or not src.is_file():
        return ActionResult(
            source=src,
            target=None,
            action="remove",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Source file does not exist: {src}",
        )

    if dry_run:
        return ActionResult(
            source=src,
            target=None,
            action="remove",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.DRY_RUN,
            message=f"Would remove '{src}'",
        )

    try:
        src.unlink()
        return ActionResult(
            source=src,
            target=None,
            action="remove",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.SUCCEEDED,
            message=f"Removed '{src}'",
        )
    except OSError as exc:
        logger.error("Remove failed for %s: %s", src, exc)
        return ActionResult(
            source=src,
            target=None,
            action="remove",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Remove failed: {exc}",
        )


def rename_action(
    path: str | Path,
    fmt: str,
    *,
    dry_run: bool = False,
    on_conflict: str = "rename",
    rule_index: int = 0,
    rule_name: str | None = None,
    now: datetime | None = None,
    sha256_hex: str | None = None,
) -> ActionResult:
    """Rename a file in-place using dynamic format tokens."""
    src = Path(path)
    if not src.exists() or not src.is_file():
        return ActionResult(
            source=src,
            target=None,
            action="rename",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Source file does not exist: {src}",
        )

    rendered, error = _compute_rename_target(src, fmt, now=now, sha256_hex=sha256_hex)
    if error or rendered is None:
        return ActionResult(
            source=src,
            target=None,
            action="rename",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=error or "Invalid rename format",
        )

    target, reason, is_error = _resolve_conflict(src, src.parent, rendered.name, on_conflict)
    if target is None:
        return ActionResult(
            source=src,
            target=rendered,
            action="rename",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED if is_error else ActionStatus.SKIPPED,
            message=reason or f"Filename already matches target: '{rendered.name}'",
        )

    if dry_run:
        return ActionResult(
            source=src,
            target=target,
            action="rename",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.DRY_RUN,
            message=f"Would rename '{src}' -> '{target}'",
        )

    try:
        if _is_same_file_different_case(src, target):
            # Two-step rename for case-insensitive filesystems (macOS APFS / Windows NTFS)
            tmp_path = src.parent / f".sfm_case_{uuid.uuid4().hex}_{src.name}"
            src.rename(tmp_path)
            tmp_path.rename(target)
        else:
            if target.exists():
                target.unlink()
            src.rename(target)
        return ActionResult(
            source=src,
            target=target,
            action="rename",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.SUCCEEDED,
            message=f"Renamed '{src}' -> '{target}'",
        )
    except OSError as exc:
        logger.error("Rename failed for %s -> %s: %s", src, target, exc)
        return ActionResult(
            source=src,
            target=target,
            action="rename",
            rule_index=rule_index,
            rule_name=rule_name,
            status=ActionStatus.FAILED,
            message=f"Rename failed: {exc}",
        )


def run_action(
    path: str | Path,
    rule: Rule | Mapping[str, Any],
    dry_run: bool = False,
    *,
    dest_base: Path | None = None,
    default_on_conflict: str = "rename",
    sha256_hex: str | None = None,
    trash_root: Path | None = None,
) -> ActionResult:
    """Dispatch and execute (or dry-run) a rule's action on `path`."""
    src = Path(path)
    if isinstance(rule, Rule):
        action_name = rule.action
        dest_raw = rule.dest
        fmt = rule.format
        rule_index = rule.index
        rule_name = rule.name
        on_conflict = rule.on_conflict or default_on_conflict
    else:
        action_name = str(rule.get("action", ""))
        dest_raw = rule.get("dest")
        fmt = rule.get("format")
        rule_index = int(rule.get("index", 0))
        rule_name = rule.get("name")
        on_conflict = str(rule.get("on_conflict") or default_on_conflict)

    if action_name in ("move", "copy", "archive", "symlink"):
        if not dest_raw:
            return ActionResult(
                source=src,
                target=None,
                action=action_name,
                rule_index=rule_index,
                rule_name=rule_name,
                status=ActionStatus.FAILED,
                message=f"Missing 'dest' for action '{action_name}'",
            )
        destination = resolve_destination(
            dest_raw,
            dest_base=dest_base,
            src=src,
            sha256_hex=sha256_hex,
        )
        if action_name == "move":
            return move_action(
                src,
                destination,
                dry_run=dry_run,
                on_conflict=on_conflict,
                rule_index=rule_index,
                rule_name=rule_name,
            )
        if action_name == "copy":
            return copy_action(
                src,
                destination,
                dry_run=dry_run,
                on_conflict=on_conflict,
                rule_index=rule_index,
                rule_name=rule_name,
            )
        if action_name == "symlink":
            return symlink_action(
                src,
                destination,
                dry_run=dry_run,
                on_conflict=on_conflict,
                rule_index=rule_index,
                rule_name=rule_name,
            )
        return archive_action(
            src,
            destination,
            fmt or "zip",
            dry_run=dry_run,
            rule_index=rule_index,
            rule_name=rule_name,
        )

    if action_name == "rename":
        return rename_action(
            src,
            fmt or "",
            dry_run=dry_run,
            on_conflict=on_conflict,
            rule_index=rule_index,
            rule_name=rule_name,
            sha256_hex=sha256_hex,
        )

    if action_name == "trash":
        return trash_action(
            src,
            dry_run=dry_run,
            rule_index=rule_index,
            rule_name=rule_name,
            trash_root=trash_root,
        )

    if action_name == "remove":
        return remove_action(
            src, dry_run=dry_run, rule_index=rule_index, rule_name=rule_name
        )

    return ActionResult(
        source=src,
        target=None,
        action=action_name,
        rule_index=rule_index,
        rule_name=rule_name,
        status=ActionStatus.FAILED,
        message=f"Unsupported action: {action_name!r}",
    )
