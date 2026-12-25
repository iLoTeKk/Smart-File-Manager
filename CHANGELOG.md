# Changelog

All notable changes to **Smart File Manager** are documented in this file.

## [2.0.0] - 2026-12-22

### Added
- **Interactive HTML Config Builder** (`smart_file_manager/assets/config_builder.html`, launchable via `--config-builder`) with visual rule editing, presets, JSON import/export, live schema validation, template token chips, and CLI command generator.
- **Undo & Transaction Journaling:** Automatic recording of reversible actions (`move`, `rename`, `copy`, `trash`, `symlink`) and LIFO restoration via `--undo [JOURNAL_PATH]` (with `--dry-run` support).
- **Safe OS Trash Action (`trash`):** Moves files to the platform Trash (FreeDesktop.org XDG Trash with `.trashinfo` on Linux, `~/.Trash` on macOS) instead of permanent deletion.
- **Symlink Action (`symlink`)** and **Copy Action (`copy`)**.
- **Dynamic Destination Templates:** Placeholders like `{category}`, `{year}`, `{month}`, `{mtime_year}`, `{mtime_month}`, `{extension_upper}`, `{parent}`, and `{sha256_8}` supported in both `dest` and `rename.format`.
- **Conflict Resolution Policies (`on_conflict`):** `rename`, `skip`, `overwrite`, `keep_newer`, `keep_larger` (global default or per-rule override).
- **Rule Control:** `enabled` toggle and `continue` rule chaining.
- **New Matchers:** `category`, `mime_type`, `regex`, `created_days`, `is_empty`, `is_hidden`, `duplicate` (size pre-filtered SHA-256 deduplication), plus `not` and `any` boolean combinators.
- **CLI Utilities:** `--init`, `--config-builder`, `--undo`, `--dest-base`, `--min-age`, `--watch`, `--validate-only`, `--json`, `--report`, `--log-file`, `--exclude`, `--include-temp`.
- **Packaging & CI:** PEP 621 `pyproject.toml`, MIT `LICENSE`, GitHub Actions CI matrix across Linux/macOS/Windows on Python 3.10–3.13, and comprehensive `unittest` suite.

### Fixed
- Prevented OOM in `contains_text` by streaming in 64 KiB chunks with overlap, binary detection, and a 50 MiB cap.
- Fixed silent match-all behavior on invalid numeric/range config values.
- Prevented same-file infinite `_1`/`_1_1` renaming when a file is already at its destination.
- Added two-step rename handling for case-only renames on case-insensitive filesystems.
- Guarded against path traversal in `rename.format` and corrupted `.zip`/`.tar` archives.
- Pruned rule destination directories automatically during `--recursive` scans.
