"""Orchestration engine for one-shot and watch-mode file processing."""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from smart_file_manager.actions import run_action
from smart_file_manager.journal import save_journal
from smart_file_manager.matchers import DuplicateTracker, FileContext, matches
from smart_file_manager.models import ActionStatus, AppConfig, Rule, RunSummary
from smart_file_manager.scanner import collect_destination_dirs, prune_empty_dirs, scan_directory

logger = logging.getLogger(__name__)


def _uses_duplicate_filter(when: dict[str, Any]) -> bool:
    if "duplicate" in when:
        return True
    if "not" in when and isinstance(when["not"], dict):
        if _uses_duplicate_filter(when["not"]):
            return True
    if "any" in when and isinstance(when["any"], list):
        for branch in when["any"]:
            if isinstance(branch, dict) and _uses_duplicate_filter(branch):
                return True
    return False


def _effective_dest_base(app_config: AppConfig, dest_base: Path | None) -> Path | None:
    if dest_base is not None:
        return dest_base.expanduser().resolve()
    if app_config.dest_base:
        return Path(app_config.dest_base).expanduser().resolve()
    return None


def run_once(
    base_dir: Path,
    app_config: AppConfig,
    *,
    recursive: bool = False,
    dry_run: bool = False,
    include_temp: bool = False,
    exclude_patterns: Sequence[str] = (),
    dest_base: Path | None = None,
    min_age_seconds: float = 0.0,
    record_journal: bool = True,
    journal_path: Path | None = None,
    journal_dir: Path | None = None,
    trash_root: Path | None = None,
    prune_empty: bool = False,
) -> RunSummary:
    """Execute a single scan-match-act pass over `base_dir`."""
    resolved_base = Path(base_dir).expanduser().resolve()
    effective_dest = _effective_dest_base(app_config, dest_base)
    summary = RunSummary(base_dir=resolved_base, dry_run=dry_run)

    skip_dirs = collect_destination_dirs(app_config.rules, dest_base=effective_dest)
    skip_dirs.discard(resolved_base)

    ignore_exts: tuple[str, ...] = () if include_temp else app_config.ignore_extensions

    files = scan_directory(
        resolved_base,
        recursive=recursive,
        skip_dirs=skip_dirs,
        ignore_extensions=ignore_exts,
        exclude_patterns=exclude_patterns,
        min_age_seconds=min_age_seconds,
    )
    summary.scanned = len(files)
    logger.info("Scanned %s: %d file(s) found", resolved_base, summary.scanned)

    enabled_rules = [r for r in app_config.rules if r.enabled]
    needs_dups = any(_uses_duplicate_filter(r.when) for r in enabled_rules)
    dup_tracker = DuplicateTracker(files) if needs_dups else None

    for file_path in files:
        current_path = file_path
        ctx = FileContext(current_path, duplicate_tracker=dup_tracker)
        matched_any = False

        for rule in enabled_rules:
            if not matches(ctx, rule.when):
                continue

            matched_any = True
            sha = ctx.sha256 if (rule.dest and "{sha256_8}" in rule.dest) or (rule.format and "{sha256_8}" in rule.format) else None
            result = run_action(
                current_path,
                rule,
                dry_run=dry_run,
                dest_base=effective_dest,
                default_on_conflict=app_config.default_on_conflict,
                sha256_hex=sha,
                trash_root=trash_root,
            )
            summary.record(result)

            if result.status is ActionStatus.DRY_RUN:
                logger.info("[DRY-RUN] %s | %s", rule.label, result.message)
            elif result.status is ActionStatus.SUCCEEDED:
                logger.info("[%s] %s | %s", result.action.upper(), rule.label, result.message)
            elif result.status is ActionStatus.SKIPPED:
                logger.info("[SKIPPED] %s | %s", rule.label, result.message)
            else:
                logger.error("[FAILED] %s | %s", rule.label, result.message)

            if not rule.continue_processing:
                break

            # If chaining continues, stop if the file was removed/archived/trashed
            if rule.action in ("remove", "trash", "archive") and not dry_run:
                break
            # Update current_path if a real move/rename relocated the file
            if (
                not dry_run
                and result.status is ActionStatus.SUCCEEDED
                and rule.action in ("move", "rename")
                and result.target is not None
            ):
                current_path = result.target
                ctx = FileContext(current_path, duplicate_tracker=dup_tracker)

        if not matched_any:
            logger.debug("No matching rule for %s", file_path)

    if prune_empty and recursive:
        pruned = prune_empty_dirs(resolved_base, skip_dirs=skip_dirs, dry_run=dry_run)
        summary.pruned_dirs.extend(pruned)
        if pruned:
            verb = "Would prune" if dry_run else "Pruned"
            logger.info("%s %d empty director(ies)", verb, len(pruned))

    if not dry_run and record_journal:
        try:
            saved = save_journal(summary, journal_path=journal_path, journal_dir=journal_dir)
            if saved is not None:
                logger.info("Undo journal saved: %s", saved)
        except OSError as exc:
            logger.warning("Failed to save undo journal: %s", exc)

    return summary


def run_watch(
    base_dir: Path,
    app_config: AppConfig,
    *,
    interval_seconds: float = 5.0,
    recursive: bool = False,
    dry_run: bool = False,
    include_temp: bool = False,
    exclude_patterns: Sequence[str] = (),
    dest_base: Path | None = None,
    min_age_seconds: float = 2.0,
    record_journal: bool = True,
    stop_event: threading.Event | None = None,
    max_cycles: int | None = None,
) -> int:
    """Continuously poll `base_dir` every `interval_seconds` until interrupted."""
    stop = stop_event if stop_event is not None else threading.Event()
    had_failures = False

    def _handle_signal(signum: int, _frame: Any) -> None:
        logger.info("Received signal %d; shutting down watch loop...", signum)
        stop.set()

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    in_main_thread = threading.current_thread() is threading.main_thread()
    if in_main_thread:
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

    logger.info(
        "Watching %s every %.1fs (settle time: %.1fs, press Ctrl+C to stop)...",
        Path(base_dir).expanduser().resolve(),
        interval_seconds,
        min_age_seconds,
    )

    cycles = 0
    try:
        while not stop.is_set():
            summary = run_once(
                base_dir,
                app_config,
                recursive=recursive,
                dry_run=dry_run,
                include_temp=include_temp,
                exclude_patterns=exclude_patterns,
                dest_base=dest_base,
                min_age_seconds=min_age_seconds,
                record_journal=record_journal,
            )
            if summary.failed > 0:
                had_failures = True
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            stop.wait(timeout=interval_seconds)
    finally:
        if in_main_thread:
            signal.signal(signal.SIGINT, prev_sigint)
            signal.signal(signal.SIGTERM, prev_sigterm)

    logger.info("Watch mode stopped cleanly after %d cycle(s).", cycles)
    return 1 if had_failures else 0
