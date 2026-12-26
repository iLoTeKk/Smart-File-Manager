"""Core data models for Smart File Manager."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

DEFAULT_IGNORE_EXTENSIONS: tuple[str, ...] = (".crdownload", ".part", ".tmp")
CONFLICT_POLICIES: tuple[str, ...] = ("rename", "skip", "overwrite", "keep_newer", "keep_larger")


class ActionStatus(str, Enum):
    """Outcome status for a single file action."""

    SUCCEEDED = "succeeded"
    SKIPPED = "skipped"
    DRY_RUN = "dry_run"
    FAILED = "failed"


@dataclass(frozen=True)
class Rule:
    """Validated rule defining match conditions and an action to execute."""

    index: int
    when: dict[str, Any]
    action: str
    dest: str | None = None
    format: str | None = None
    name: str | None = None
    description: str | None = None
    enabled: bool = True
    on_conflict: str | None = None
    continue_processing: bool = False

    @property
    def label(self) -> str:
        """Human-readable identifier for logging and reports."""
        if self.name:
            return f"Rule #{self.index} ({self.name})"
        return f"Rule #{self.index}"

    def to_dict(self) -> dict[str, Any]:
        """Serialize back to a plain dictionary."""
        data: dict[str, Any] = {
            "when": self.when,
            "action": self.action,
        }
        if self.name is not None:
            data["name"] = self.name
        if self.description is not None:
            data["description"] = self.description
        if not self.enabled:
            data["enabled"] = False
        if self.dest is not None:
            data["dest"] = self.dest
        if self.format is not None:
            data["format"] = self.format
        if self.on_conflict is not None:
            data["on_conflict"] = self.on_conflict
        if self.continue_processing:
            data["continue"] = True
        return data


@dataclass(frozen=True)
class AppConfig:
    """Validated application configuration loaded from JSON."""

    rules: tuple[Rule, ...]
    ignore_extensions: tuple[str, ...] = DEFAULT_IGNORE_EXTENSIONS
    default_on_conflict: str = "rename"
    dest_base: str | None = None


@dataclass(frozen=True)
class ActionResult:
    """Structured result of executing (or simulating) a rule action on a file."""

    source: Path
    action: str
    rule_index: int
    status: ActionStatus
    message: str
    target: Path | None = None
    rule_name: str | None = None
    trash_info: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-serializable dictionary."""
        data: dict[str, Any] = {
            "source": str(self.source),
            "target": str(self.target) if self.target is not None else None,
            "action": self.action,
            "rule_index": self.rule_index,
            "rule_name": self.rule_name,
            "status": self.status.value,
            "message": self.message,
        }
        if self.trash_info is not None:
            data["trash_info"] = str(self.trash_info)
        return data


@dataclass
class RunSummary:
    """Aggregated statistics and results from a single scan-and-process run."""

    base_dir: Path
    dry_run: bool
    scanned: int = 0
    matched: int = 0
    succeeded: int = 0
    skipped: int = 0
    failed: int = 0
    dry_run_count: int = 0
    journal_path: Path | None = None
    pruned_dirs: list[Path] = field(default_factory=list)
    results: list[ActionResult] = field(default_factory=list)

    def record(self, result: ActionResult) -> None:
        """Record an ActionResult and update counters."""
        self.matched += 1
        self.results.append(result)
        if result.status is ActionStatus.SUCCEEDED:
            self.succeeded += 1
        elif result.status is ActionStatus.SKIPPED:
            self.skipped += 1
        elif result.status is ActionStatus.DRY_RUN:
            self.dry_run_count += 1
        elif result.status is ActionStatus.FAILED:
            self.failed += 1

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-serializable dictionary."""
        data: dict[str, Any] = {
            "base_dir": str(self.base_dir),
            "dry_run": self.dry_run,
            "scanned": self.scanned,
            "matched": self.matched,
            "succeeded": self.succeeded,
            "skipped": self.skipped,
            "failed": self.failed,
            "dry_run_count": self.dry_run_count,
            "results": [r.to_dict() for r in self.results],
        }
        if self.journal_path is not None:
            data["journal_path"] = str(self.journal_path)
        if self.pruned_dirs:
            data["pruned_dirs"] = [str(d) for d in self.pruned_dirs]
        return data
