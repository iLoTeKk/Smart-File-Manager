"""Transaction journaling, run history inspection, and safe LIFO undo support."""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from smart_file_manager.models import ActionResult, ActionStatus, RunSummary

logger = logging.getLogger(__name__)

REVERSIBLE_ACTIONS: frozenset[str] = frozenset({"move", "rename", "copy", "trash", "symlink"})


def default_journal_dir() -> Path:
    """Return the XDG-compliant history directory for transaction journals."""
    xdg_state = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg_state) if xdg_state else (Path.home() / ".local" / "state")
    return base / "smart-file-manager" / "history"


def save_journal(
    summary: RunSummary,
    *,
    journal_path: Path | None = None,
    journal_dir: Path | None = None,
) -> Path | None:
    """Persist reversible succeeded actions from `summary` into a JSON journal file."""
    entries: list[dict[str, Any]] = []
    for res in summary.results:
        if res.status is ActionStatus.SUCCEEDED and res.action in REVERSIBLE_ACTIONS:
            entry: dict[str, Any] = {
                "action": res.action,
                "source": str(res.source),
                "target": str(res.target) if res.target is not None else None,
                "rule_index": res.rule_index,
                "rule_name": res.rule_name,
            }
            if res.trash_info is not None:
                entry["trash_info"] = str(res.trash_info)
            entries.append(entry)

    if not entries:
        return None

    now = datetime.now(timezone.utc)
    if journal_path is None:
        target_dir = journal_dir if journal_dir is not None else default_journal_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%dT%H%M%S_%fZ")
        journal_path = target_dir / f"run_{stamp}.json"
    else:
        journal_path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "version": 1,
        "timestamp": now.isoformat(),
        "base_dir": str(summary.base_dir),
        "entries": entries,
    }
    with open(journal_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")

    summary.journal_path = journal_path
    return journal_path


def find_latest_journal(journal_dir: Path | None = None) -> Path | None:
    """Return the most recently written journal file, or None if history is empty."""
    directory = journal_dir if journal_dir is not None else default_journal_dir()
    if not directory.is_dir():
        return None
    journals = sorted(directory.glob("run_*.json"))
    return journals[-1] if journals else None


def list_journals(
    journal_dir: Path | None = None,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return metadata summaries of recent transaction journals (newest first)."""
    directory = journal_dir if journal_dir is not None else default_journal_dir()
    if not directory.is_dir():
        return []

    files = sorted(directory.glob("run_*.json"), reverse=True)[: max(0, limit)]
    records: list[dict[str, Any]] = []
    for jf in files:
        try:
            with open(jf, "r", encoding="utf-8") as f:
                data = json.load(f)
            entries = data.get("entries", [])
            counts = Counter(e.get("action", "unknown") for e in entries if isinstance(e, dict))
            records.append(
                {
                    "id": jf.stem,
                    "path": str(jf),
                    "timestamp": data.get("timestamp", ""),
                    "base_dir": data.get("base_dir", ""),
                    "entry_count": len(entries),
                    "actions": dict(counts),
                }
            )
        except (OSError, json.JSONDecodeError):
            continue
    return records


def undo_journal(journal_path: str | Path, *, dry_run: bool = False) -> RunSummary:
    """Reverse all reversible operations recorded in `journal_path` in LIFO order."""
    path = Path(journal_path).expanduser().resolve()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    base_dir = Path(data.get("base_dir", "."))
    entries = data.get("entries", [])
    summary = RunSummary(base_dir=base_dir, dry_run=dry_run, scanned=len(entries))

    for entry in reversed(entries):
        act = entry.get("action", "")
        source = Path(entry["source"])
        target = Path(entry["target"]) if entry.get("target") else None
        trash_info = Path(entry["trash_info"]) if entry.get("trash_info") else None
        rule_index = int(entry.get("rule_index", 0))
        rule_name = entry.get("rule_name")

        if target is None:
            summary.record(
                ActionResult(
                    source=source,
                    target=None,
                    action=f"undo:{act}",
                    rule_index=rule_index,
                    rule_name=rule_name,
                    status=ActionStatus.SKIPPED,
                    message=f"Cannot undo '{act}' without target path",
                )
            )
            continue

        if act in ("move", "rename", "trash"):
            if not target.exists():
                summary.record(
                    ActionResult(
                        source=target,
                        target=source,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.FAILED,
                        message=f"Cannot restore: '{target}' no longer exists",
                    )
                )
                continue
            if source.exists():
                summary.record(
                    ActionResult(
                        source=target,
                        target=source,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.SKIPPED,
                        message=f"Skipped restore: original path already exists '{source}'",
                    )
                )
                continue
            if dry_run:
                summary.record(
                    ActionResult(
                        source=target,
                        target=source,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.DRY_RUN,
                        message=f"Would restore '{target}' -> '{source}'",
                    )
                )
                continue
            try:
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(target), str(source))
                if trash_info is not None:
                    trash_info.unlink(missing_ok=True)
                summary.record(
                    ActionResult(
                        source=target,
                        target=source,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.SUCCEEDED,
                        message=f"Restored '{target}' -> '{source}'",
                    )
                )
            except OSError as exc:
                summary.record(
                    ActionResult(
                        source=target,
                        target=source,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.FAILED,
                        message=f"Restore failed: {exc}",
                    )
                )

        elif act in ("copy", "symlink"):
            exists = target.is_symlink() if act == "symlink" else target.exists()
            if not exists:
                summary.record(
                    ActionResult(
                        source=target,
                        target=None,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.SKIPPED,
                        message=f"Already absent: '{target}'",
                    )
                )
                continue
            if dry_run:
                summary.record(
                    ActionResult(
                        source=target,
                        target=None,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.DRY_RUN,
                        message=f"Would remove {act} '{target}'",
                    )
                )
                continue
            try:
                target.unlink()
                summary.record(
                    ActionResult(
                        source=target,
                        target=None,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.SUCCEEDED,
                        message=f"Removed {act} '{target}'",
                    )
                )
            except OSError as exc:
                summary.record(
                    ActionResult(
                        source=target,
                        target=None,
                        action=f"undo:{act}",
                        rule_index=rule_index,
                        rule_name=rule_name,
                        status=ActionStatus.FAILED,
                        message=f"Failed to remove {act}: {exc}",
                    )
                )

    return summary
