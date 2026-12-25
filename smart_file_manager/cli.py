"""Command-line interface for Smart File Manager."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import webbrowser
from collections.abc import Sequence
from pathlib import Path

from smart_file_manager import __version__
from smart_file_manager.config import ConfigError, load_config
from smart_file_manager.engine import run_once, run_watch
from smart_file_manager.journal import find_latest_journal, undo_journal
from smart_file_manager.models import RunSummary

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_CONFIG_ERROR = 2

logger = logging.getLogger("smart_file_manager")

STARTER_CONFIG = {
    "defaults": {
        "on_conflict": "rename",
    },
    "ignore_extensions": [".crdownload", ".part", ".tmp"],
    "rules": [
        {
            "name": "Organize photos by modification date",
            "when": {"category": "images", "not": {"name": "Screenshot*"}},
            "action": "move",
            "dest": "Pictures/Organized/{mtime_year}/{mtime_month}",
        },
        {
            "name": "Archive old screenshots",
            "when": {"name": "Screenshot*", "age_days": {"greater_than": 30}},
            "action": "archive",
            "dest": "Archive/Screenshots",
            "format": "zip",
        },
        {
            "name": "Sort documents by extension",
            "when": {"category": ["documents", "spreadsheets", "presentations"]},
            "action": "move",
            "dest": "Documents/{extension_upper}",
        },
        {
            "name": "Trash duplicate downloads",
            "when": {"duplicate": True},
            "action": "trash",
        },
        {
            "name": "Trash empty files",
            "when": {"is_empty": True},
            "action": "trash",
        },
    ],
}


def resolve_path(path: str | Path | None) -> Path | None:
    """Expand user home and resolve a filesystem path."""
    if path is None:
        return None
    return Path(path).expanduser().resolve()


def get_config_builder_path() -> Path:
    """Return the path to the bundled interactive HTML Config Builder."""
    return Path(__file__).resolve().parent / "assets" / "config_builder.html"


def _configure_logging(
    *,
    level_name: str,
    log_file: Path | None,
    json_output: bool,
) -> None:
    root_logger = logging.getLogger("smart_file_manager")
    root_logger.setLevel(getattr(logging, level_name.upper(), logging.INFO))
    root_logger.handlers.clear()
    root_logger.propagate = False

    console_stream = sys.stderr if json_output else sys.stdout
    console_handler = logging.StreamHandler(console_stream)
    console_handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    if json_output and level_name.upper() == "INFO":
        console_handler.setLevel(logging.WARNING)
    root_logger.addHandler(console_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        root_logger.addHandler(file_handler)


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="smart-file-manager",
        description="Organize and manage files automatically using a JSON rules configuration.",
    )
    parser.add_argument(
        "--base-dir",
        help="Target directory to scan.",
    )
    parser.add_argument(
        "--config",
        help="Path to the JSON rules configuration file.",
    )
    parser.add_argument(
        "--dest-base",
        help="Base directory for relative destination paths (overrides config defaults / Path.home()).",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Recursively scan subdirectories inside --base-dir.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned actions without modifying any files.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate the JSON rules file and exit without scanning.",
    )
    parser.add_argument(
        "--include-temp",
        action="store_true",
        help="Include temporary download files (e.g., .crdownload, .part, .tmp).",
    )
    parser.add_argument(
        "--min-age",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="Skip files modified less than SECONDS ago (default: 0; watch mode defaults to 2).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Glob pattern to exclude files or directories (repeatable).",
    )
    parser.add_argument(
        "--watch",
        nargs="?",
        const=5.0,
        type=float,
        metavar="SECONDS",
        help="Continuously poll --base-dir every SECONDS (default: 5.0).",
    )
    parser.add_argument(
        "--undo",
        nargs="?",
        const="__LATEST__",
        metavar="JOURNAL_PATH",
        help="Undo the most recent run (or the specified journal file). Supports --dry-run.",
    )
    parser.add_argument(
        "--journal",
        help="Write the undo transaction journal to a specific file path.",
    )
    parser.add_argument(
        "--no-journal",
        action="store_true",
        help="Disable saving an undo transaction journal for this run.",
    )
    parser.add_argument(
        "--init",
        nargs="?",
        const="rules.json",
        metavar="PATH",
        help="Generate a starter JSON rules file (default: rules.json) and exit.",
    )
    parser.add_argument(
        "--config-builder",
        action="store_true",
        help="Open the interactive HTML Config Builder in your browser.",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Set logging verbosity (default: INFO).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging (shortcut for --log-level DEBUG).",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Show only errors (shortcut for --log-level ERROR).",
    )
    parser.add_argument(
        "--log-file",
        help="Write timestamped logs to the specified file path.",
    )
    parser.add_argument(
        "--report",
        help="Write a structured JSON execution report to the specified file path.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Print the run summary as JSON to stdout.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _write_report(report_path: Path, summary: RunSummary) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(summary.to_dict(), f, indent=2)
        f.write("\n")


def _handle_init(target_str: str, json_output: bool) -> int:
    target = resolve_path(target_str)
    assert target is not None
    if target.exists():
        msg = f"Refusing to overwrite existing file: {target}"
        if json_output:
            print(json.dumps({"created": False, "error": msg}, indent=2))
        else:
            logger.error("%s", msg)
        return EXIT_RUNTIME_ERROR
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(STARTER_CONFIG, f, indent=2)
            f.write("\n")
    except OSError as exc:
        logger.error("Failed to create starter config at %s: %s", target, exc)
        return EXIT_RUNTIME_ERROR
    if json_output:
        print(json.dumps({"created": True, "path": str(target)}, indent=2))
    else:
        logger.info("Starter configuration created at %s", target)
    return EXIT_OK


def _handle_config_builder(json_output: bool) -> int:
    builder_path = get_config_builder_path()
    if not builder_path.exists():
        msg = f"Config Builder HTML asset not found: {builder_path}"
        if json_output:
            print(json.dumps({"error": msg}, indent=2))
        else:
            logger.error("%s", msg)
        return EXIT_RUNTIME_ERROR

    url = builder_path.as_uri()
    opened = False
    try:
        opened = webbrowser.open(url)
    except Exception:
        opened = False

    if json_output:
        print(json.dumps({"path": str(builder_path), "url": url, "opened": opened}, indent=2))
    else:
        logger.info("Config Builder path: %s", builder_path)
        logger.info("Open in browser: %s", url)
    return EXIT_OK


def _handle_undo(undo_arg: str, *, dry_run: bool, json_output: bool) -> int:
    if undo_arg == "__LATEST__":
        journal_path = find_latest_journal()
        if journal_path is None:
            msg = "No undo journal found in history."
            if json_output:
                print(json.dumps({"error": msg}, indent=2))
            else:
                logger.error("%s", msg)
            return EXIT_RUNTIME_ERROR
    else:
        journal_path = resolve_path(undo_arg)
        assert journal_path is not None
        if not journal_path.is_file():
            msg = f"Journal file not found: {journal_path}"
            if json_output:
                print(json.dumps({"error": msg}, indent=2))
            else:
                logger.error("%s", msg)
            return EXIT_RUNTIME_ERROR

    try:
        summary = undo_journal(journal_path, dry_run=dry_run)
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        msg = f"Failed to read journal {journal_path}: {exc}"
        if json_output:
            print(json.dumps({"error": msg}, indent=2))
        else:
            logger.error("%s", msg)
        return EXIT_RUNTIME_ERROR

    if json_output:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        for res in summary.results:
            logger.info("[%s] %s", res.status.value.upper(), res.message)
        logger.info(
            "Undo %scomplete (%s): restored=%d skipped=%d failed=%d",
            "(dry-run) " if dry_run else "",
            journal_path.name,
            summary.dry_run_count if dry_run else summary.succeeded,
            summary.skipped,
            summary.failed,
        )
    return EXIT_RUNTIME_ERROR if summary.failed > 0 else EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point. Returns a POSIX exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.verbose and args.quiet:
        parser.error("--verbose and --quiet cannot be used together")

    level_name = args.log_level
    if args.verbose:
        level_name = "DEBUG"
    elif args.quiet:
        level_name = "ERROR"

    log_file = resolve_path(args.log_file)
    try:
        _configure_logging(
            level_name=level_name,
            log_file=log_file,
            json_output=args.json_output,
        )
    except OSError as exc:
        print(f"[ERROR] Failed to initialize log file {log_file}: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR

    # Standalone utility modes
    if args.init is not None:
        return _handle_init(args.init, args.json_output)

    if args.config_builder:
        return _handle_config_builder(args.json_output)

    if args.undo is not None:
        return _handle_undo(args.undo, dry_run=args.dry_run, json_output=args.json_output)

    if not args.config:
        parser.error("--config is required (or use --init, --config-builder, or --undo)")

    config_path = resolve_path(args.config)
    assert config_path is not None

    try:
        app_config = load_config(config_path)
    except ConfigError as exc:
        if args.json_output:
            print(json.dumps({"valid": False, "errors": exc.errors}, indent=2))
        else:
            print(str(exc), file=sys.stderr)
        return EXIT_CONFIG_ERROR

    logger.info("Schema validated: %d rule(s) loaded from %s", len(app_config.rules), config_path)

    if args.validate_only:
        if args.json_output:
            print(json.dumps({"valid": True, "rules": len(app_config.rules)}, indent=2))
        return EXIT_OK

    if not args.base_dir:
        parser.error("--base-dir is required unless --validate-only is specified")

    base_dir = resolve_path(args.base_dir)
    assert base_dir is not None
    if not base_dir.exists() or not base_dir.is_dir():
        msg = f"Base directory does not exist or is not a directory: {base_dir}"
        if args.json_output:
            print(json.dumps({"error": msg}, indent=2))
        else:
            logger.error("%s", msg)
        return EXIT_RUNTIME_ERROR

    dest_base = resolve_path(args.dest_base)
    journal_path = resolve_path(args.journal)

    if args.watch is not None:
        if args.watch <= 0:
            parser.error("--watch interval must be greater than 0")
        settle = args.min_age if args.min_age > 0 else 2.0
        return run_watch(
            base_dir,
            app_config,
            interval_seconds=args.watch,
            recursive=args.recursive,
            dry_run=args.dry_run,
            include_temp=args.include_temp,
            exclude_patterns=args.exclude,
            dest_base=dest_base,
            min_age_seconds=settle,
            record_journal=not args.no_journal,
        )

    summary = run_once(
        base_dir,
        app_config,
        recursive=args.recursive,
        dry_run=args.dry_run,
        include_temp=args.include_temp,
        exclude_patterns=args.exclude,
        dest_base=dest_base,
        min_age_seconds=max(0.0, args.min_age),
        record_journal=not args.no_journal,
        journal_path=journal_path,
    )

    if args.report:
        report_path = resolve_path(args.report)
        assert report_path is not None
        try:
            _write_report(report_path, summary)
            logger.info("Report written to %s", report_path)
        except OSError as exc:
            logger.error("Failed to write report to %s: %s", report_path, exc)
            return EXIT_RUNTIME_ERROR

    if args.json_output:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        if args.dry_run:
            logger.info(
                "Dry-run complete: scanned=%d matched=%d planned=%d skipped=%d failed=%d "
                "(no files were modified)",
                summary.scanned,
                summary.matched,
                summary.dry_run_count,
                summary.skipped,
                summary.failed,
            )
        else:
            logger.info(
                "Run complete: scanned=%d matched=%d succeeded=%d skipped=%d failed=%d",
                summary.scanned,
                summary.matched,
                summary.succeeded,
                summary.skipped,
                summary.failed,
            )

    return EXIT_RUNTIME_ERROR if summary.failed > 0 else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
