"""Command-line interface for Smart File Manager (subcommands + backwards-compatible flat flags)."""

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
from smart_file_manager.journal import find_latest_journal, list_journals, undo_journal
from smart_file_manager.models import RunSummary
from smart_file_manager.server import run_studio_server
from smart_file_manager.service import generate_service_files, install_service_files

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_CONFIG_ERROR = 2

SUBCOMMANDS: frozenset[str] = frozenset(
    {"run", "watch", "undo", "history", "validate", "ui", "studio", "init", "service"}
)

logger = logging.getLogger("smart_file_manager")

STARTER_CONFIG = {
    "defaults": {
        "on_conflict": "rename",
    },
    "ignore_extensions": [".crdownload", ".part", ".tmp"],
    "rules": [
        {
            "name": "Organize photos by capture/modification date",
            "when": {"category": "images", "not": {"name": "Screenshot*"}},
            "action": "move",
            "dest": "Pictures/Organized/{exif_year}/{exif_month}",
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
    """Return the path to the bundled interactive HTML Config Studio."""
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


def _add_logging_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Set logging verbosity (default: INFO).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable DEBUG logging.")
    parser.add_argument("-q", "--quiet", action="store_true", help="Show only ERROR logs.")
    parser.add_argument("--log-file", help="Write timestamped logs to a file.")
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit machine-readable JSON output to stdout.",
    )


def _add_scan_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-dir", required=True, help="Target directory to scan.")
    parser.add_argument("--config", required=True, help="Path to the JSON rules configuration file.")
    parser.add_argument(
        "--dest-base",
        help="Base directory for relative destination paths (overrides config defaults / ~/).",
    )
    parser.add_argument("--recursive", action="store_true", help="Scan subdirectories recursively.")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without modifying files.")
    parser.add_argument(
        "--prune-empty-dirs",
        action="store_true",
        help="Remove empty subdirectories left behind after recursive runs.",
    )
    parser.add_argument(
        "--include-temp",
        action="store_true",
        help="Include temporary download files (.crdownload, .part, .tmp).",
    )
    parser.add_argument(
        "--min-age",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="Skip files modified less than SECONDS ago.",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Glob pattern to exclude files or directories (repeatable).",
    )
    parser.add_argument("--journal", help="Write the undo transaction journal to a specific path.")
    parser.add_argument("--no-journal", action="store_true", help="Disable saving an undo journal.")
    parser.add_argument("--report", help="Write a JSON execution report to a file.")


def build_subcommand_parser() -> argparse.ArgumentParser:
    """Build the modern subcommand CLI parser (`sfm run`, `sfm ui`, `sfm undo`, ...)."""
    parser = argparse.ArgumentParser(
        prog="smart-file-manager",
        description="Smart File Manager — automated, rule-based file organization with undo & Web Studio.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # run
    p_run = sub.add_parser("run", help="Scan and organize files once using a JSON rules file.")
    _add_scan_args(p_run)
    _add_logging_args(p_run)

    # watch
    p_watch = sub.add_parser("watch", help="Continuously watch a directory and apply rules.")
    _add_scan_args(p_watch)
    p_watch.add_argument(
        "--interval",
        type=float,
        default=5.0,
        metavar="SECONDS",
        help="Polling interval in seconds (default: 5.0).",
    )
    _add_logging_args(p_watch)

    # validate
    p_val = sub.add_parser("validate", help="Validate a JSON rules file and exit.")
    p_val.add_argument("config_pos", nargs="?", help="Path to JSON rules file.")
    p_val.add_argument("--config", dest="config_opt", help="Path to JSON rules file.")
    _add_logging_args(p_val)

    # undo
    p_undo = sub.add_parser("undo", help="Undo the last run or a specific journal file.")
    p_undo.add_argument("journal_path", nargs="?", default="__LATEST__", help="Journal file path.")
    p_undo.add_argument("--dry-run", action="store_true", help="Preview undo without modifying files.")
    _add_logging_args(p_undo)

    # history
    p_hist = sub.add_parser("history", help="List recent reversible runs from the undo journal.")
    p_hist.add_argument("--limit", type=int, default=20, help="Max runs to display (default: 20).")
    _add_logging_args(p_hist)

    # ui / studio
    for name in ("ui", "studio"):
        p_ui = sub.add_parser(name, help="Launch the live local Config Studio Web UI server.")
        p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
        p_ui.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765).")
        p_ui.add_argument("--no-browser", action="store_true", help="Do not auto-open browser.")
        p_ui.add_argument("--base-dir", help="Pre-fill target directory in the Web UI.")
        p_ui.add_argument("--config", help="Pre-fill config path in the Web UI.")
        _add_logging_args(p_ui)

    # init
    p_init = sub.add_parser("init", help="Generate a starter rules.json file.")
    p_init.add_argument("path", nargs="?", default="rules.json", help="Output path (default: rules.json).")
    _add_logging_args(p_init)

    # service
    p_svc = sub.add_parser("service", help="Generate or install OS background scheduler config.")
    p_svc.add_argument("--base-dir", required=True, help="Directory to organize on schedule.")
    p_svc.add_argument("--config", required=True, help="Path to rules JSON file.")
    p_svc.add_argument("--interval", type=int, default=15, help="Run interval in minutes (default: 15).")
    p_svc.add_argument("--recursive", action="store_true", help="Include --recursive in scheduled job.")
    p_svc.add_argument(
        "--platform",
        choices=("linux", "macos", "windows"),
        help="Target OS (defaults to current OS).",
    )
    p_svc.add_argument("--install", action="store_true", help="Write unit files to OS user service dir.")
    p_svc.add_argument("--output-dir", help="Custom directory to write generated service files.")
    _add_logging_args(p_svc)

    return parser


def build_parser() -> argparse.ArgumentParser:
    """Build the backwards-compatible flat-flag CLI parser."""
    parser = argparse.ArgumentParser(
        prog="smart-file-manager",
        description="Organize and manage files automatically using a JSON rules configuration.",
    )
    parser.add_argument("--base-dir", help="Target directory to scan.")
    parser.add_argument("--config", help="Path to the JSON rules configuration file.")
    parser.add_argument("--dest-base", help="Base directory for relative destination paths.")
    parser.add_argument("--recursive", action="store_true", help="Scan subdirectories recursively.")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without modifying files.")
    parser.add_argument("--prune-empty-dirs", action="store_true", help="Prune empty subdirectories.")
    parser.add_argument("--validate-only", action="store_true", help="Validate config and exit.")
    parser.add_argument("--include-temp", action="store_true", help="Include temporary download files.")
    parser.add_argument("--min-age", type=float, default=0.0, metavar="SECONDS")
    parser.add_argument("--exclude", action="append", default=[], metavar="PATTERN")
    parser.add_argument("--watch", nargs="?", const=5.0, type=float, metavar="SECONDS")
    parser.add_argument("--undo", nargs="?", const="__LATEST__", metavar="JOURNAL_PATH")
    parser.add_argument("--journal", help="Write the undo transaction journal to a specific path.")
    parser.add_argument("--no-journal", action="store_true", help="Disable undo journaling.")
    parser.add_argument("--init", nargs="?", const="rules.json", metavar="PATH")
    parser.add_argument("--config-builder", action="store_true", help="Open static HTML Config Studio.")
    parser.add_argument("--ui", action="store_true", help="Launch live local Web UI server.")
    parser.add_argument("--report", help="Write a JSON execution report to a file.")
    _add_logging_args(parser)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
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
        msg = f"Config Studio HTML asset not found: {builder_path}"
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
        logger.info("Config Studio path: %s", builder_path)
        logger.info("Open in browser: %s", url)
    return EXIT_OK


def _handle_history(limit: int, json_output: bool) -> int:
    records = list_journals(limit=limit)
    if json_output:
        print(json.dumps({"history": records}, indent=2))
        return EXIT_OK
    if not records:
        logger.info("No undo journals found in history.")
        return EXIT_OK
    for rec in records:
        acts = ", ".join(f"{k}:{v}" for k, v in rec["actions"].items())
        print(f"{rec['id']}  |  {rec['timestamp'][:19]}Z  |  {rec['entry_count']} op(s) ({acts})  |  {rec['base_dir']}")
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


def _execute_run(
    *,
    base_dir_raw: str,
    config_raw: str,
    dest_base_raw: str | None,
    recursive: bool,
    dry_run: bool,
    prune_empty: bool,
    include_temp: bool,
    min_age: float,
    exclude: Sequence[str],
    journal_raw: str | None,
    no_journal: bool,
    report_raw: str | None,
    json_output: bool,
    watch_interval: float | None = None,
) -> int:
    config_path = resolve_path(config_raw)
    assert config_path is not None
    try:
        app_config = load_config(config_path)
    except ConfigError as exc:
        if json_output:
            print(json.dumps({"valid": False, "errors": exc.errors}, indent=2))
        else:
            print(str(exc), file=sys.stderr)
        return EXIT_CONFIG_ERROR

    logger.info("Schema validated: %d rule(s) loaded from %s", len(app_config.rules), config_path)

    base_dir = resolve_path(base_dir_raw)
    assert base_dir is not None
    if not base_dir.exists() or not base_dir.is_dir():
        msg = f"Base directory does not exist or is not a directory: {base_dir}"
        if json_output:
            print(json.dumps({"error": msg}, indent=2))
        else:
            logger.error("%s", msg)
        return EXIT_RUNTIME_ERROR

    dest_base = resolve_path(dest_base_raw)
    journal_path = resolve_path(journal_raw)

    if watch_interval is not None:
        settle = min_age if min_age > 0 else 2.0
        return run_watch(
            base_dir,
            app_config,
            interval_seconds=watch_interval,
            recursive=recursive,
            dry_run=dry_run,
            include_temp=include_temp,
            exclude_patterns=exclude,
            dest_base=dest_base,
            min_age_seconds=settle,
            record_journal=not no_journal,
        )

    summary = run_once(
        base_dir,
        app_config,
        recursive=recursive,
        dry_run=dry_run,
        include_temp=include_temp,
        exclude_patterns=exclude,
        dest_base=dest_base,
        min_age_seconds=max(0.0, min_age),
        record_journal=not no_journal,
        journal_path=journal_path,
        prune_empty=prune_empty,
    )

    if report_raw:
        report_path = resolve_path(report_raw)
        assert report_path is not None
        try:
            _write_report(report_path, summary)
            logger.info("Report written to %s", report_path)
        except OSError as exc:
            logger.error("Failed to write report to %s: %s", report_path, exc)
            return EXIT_RUNTIME_ERROR

    if json_output:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        if dry_run:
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


def _setup_logging_from_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int | None:
    if getattr(args, "verbose", False) and getattr(args, "quiet", False):
        parser.error("--verbose and --quiet cannot be used together")
    level_name = getattr(args, "log_level", "INFO")
    if getattr(args, "verbose", False):
        level_name = "DEBUG"
    elif getattr(args, "quiet", False):
        level_name = "ERROR"

    log_file = resolve_path(getattr(args, "log_file", None))
    try:
        _configure_logging(
            level_name=level_name,
            log_file=log_file,
            json_output=getattr(args, "json_output", False),
        )
    except OSError as exc:
        print(f"[ERROR] Failed to initialize log file {log_file}: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR
    return None


def _dispatch_subcommand(argv: Sequence[str]) -> int:
    parser = build_subcommand_parser()
    args = parser.parse_args(argv)
    err = _setup_logging_from_args(parser, args)
    if err is not None:
        return err

    cmd = args.command
    if cmd == "init":
        return _handle_init(args.path, args.json_output)

    if cmd == "history":
        return _handle_history(args.limit, args.json_output)

    if cmd == "undo":
        return _handle_undo(args.journal_path, dry_run=args.dry_run, json_output=args.json_output)

    if cmd in ("ui", "studio"):
        return run_studio_server(
            host=args.host,
            port=args.port,
            open_browser=not args.no_browser,
            default_base_dir=args.base_dir,
            default_config_path=args.config,
        )

    if cmd == "validate":
        cfg_arg = args.config_opt or args.config_pos
        if not cfg_arg:
            parser.error("validate requires a config path (positional or --config)")
        config_path = resolve_path(cfg_arg)
        assert config_path is not None
        try:
            app_config = load_config(config_path)
        except ConfigError as exc:
            if args.json_output:
                print(json.dumps({"valid": False, "errors": exc.errors}, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return EXIT_CONFIG_ERROR
        if args.json_output:
            print(json.dumps({"valid": True, "rules": len(app_config.rules)}, indent=2))
        else:
            logger.info("Schema validated: %d rule(s) loaded from %s", len(app_config.rules), config_path)
        return EXIT_OK

    if cmd == "service":
        files = generate_service_files(
            base_dir=Path(args.base_dir),
            config_path=Path(args.config),
            interval_minutes=max(1, args.interval),
            recursive=args.recursive,
            target_platform=args.platform,
        )
        if args.install or args.output_dir:
            out_dir = Path(args.output_dir) if args.output_dir else None
            written = install_service_files(files, output_dir=out_dir, target_platform=args.platform)
            if args.json_output:
                print(json.dumps({"installed": [str(p) for p in written]}, indent=2))
            else:
                for p in written:
                    logger.info("Service file written: %s", p)
            return EXIT_OK
        if args.json_output:
            print(json.dumps({"files": files}, indent=2))
        else:
            for fname, content in files.items():
                print(f"# === {fname} ===\n{content}")
        return EXIT_OK

    if cmd == "watch":
        if args.interval <= 0:
            parser.error("--interval must be greater than 0")
        return _execute_run(
            base_dir_raw=args.base_dir,
            config_raw=args.config,
            dest_base_raw=args.dest_base,
            recursive=args.recursive,
            dry_run=args.dry_run,
            prune_empty=args.prune_empty_dirs,
            include_temp=args.include_temp,
            min_age=args.min_age,
            exclude=args.exclude,
            journal_raw=args.journal,
            no_journal=args.no_journal,
            report_raw=args.report,
            json_output=args.json_output,
            watch_interval=args.interval,
        )

    # cmd == "run"
    return _execute_run(
        base_dir_raw=args.base_dir,
        config_raw=args.config,
        dest_base_raw=args.dest_base,
        recursive=args.recursive,
        dry_run=args.dry_run,
        prune_empty=args.prune_empty_dirs,
        include_temp=args.include_temp,
        min_age=args.min_age,
        exclude=args.exclude,
        journal_raw=args.journal,
        no_journal=args.no_journal,
        report_raw=args.report,
        json_output=args.json_output,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point supporting both subcommands and backwards-compatible flat flags."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] in SUBCOMMANDS:
        return _dispatch_subcommand(raw_args)

    parser = build_parser()
    args = parser.parse_args(raw_args)
    err = _setup_logging_from_args(parser, args)
    if err is not None:
        return err

    if args.init is not None:
        return _handle_init(args.init, args.json_output)

    if args.ui:
        return run_studio_server(
            default_base_dir=args.base_dir,
            default_config_path=args.config,
        )

    if args.config_builder:
        return _handle_config_builder(args.json_output)

    if args.undo is not None:
        return _handle_undo(args.undo, dry_run=args.dry_run, json_output=args.json_output)

    if not args.config:
        parser.error("--config is required (or use a subcommand like `run`, `ui`, `init`, `undo`)")

    if args.validate_only:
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
        if args.json_output:
            print(json.dumps({"valid": True, "rules": len(app_config.rules)}, indent=2))
        else:
            logger.info("Schema validated: %d rule(s) loaded from %s", len(app_config.rules), config_path)
        return EXIT_OK

    if not args.base_dir:
        parser.error("--base-dir is required unless --validate-only is specified")

    if args.watch is not None and args.watch <= 0:
        parser.error("--watch interval must be greater than 0")

    return _execute_run(
        base_dir_raw=args.base_dir,
        config_raw=args.config,
        dest_base_raw=args.dest_base,
        recursive=args.recursive,
        dry_run=args.dry_run,
        prune_empty=args.prune_empty_dirs,
        include_temp=args.include_temp,
        min_age=args.min_age,
        exclude=args.exclude,
        journal_raw=args.journal,
        no_journal=args.no_journal,
        report_raw=args.report,
        json_output=args.json_output,
        watch_interval=args.watch,
    )


if __name__ == "__main__":
    sys.exit(main())
