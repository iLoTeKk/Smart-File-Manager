# Smart File Manager

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-brightgreen.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Typed: PEP 561](https://img.shields.io/badge/typing-strict%20PEP%20561-indigo.svg)](smart_file_manager/py.typed)

A production-ready, zero-dependency, rule-based CLI file organization and automation tool built with Python — featuring a **live local Config Studio Web UI (`sfm ui`)**, **safe OS Trash**, **LIFO undo journaling**, **SHA-256 deduplication**, **magic-byte MIME & pure-Python EXIF date detection**, and **OS background scheduler generation**.

---

## Highlights

- **Zero External Runtime Dependencies:** Built 100% on the Python 3.10+ standard library.
- **Live Config Studio Web UI (`sfm ui`):**
  - Launches a zero-dependency local server (`127.0.0.1`, session-token protected) serving a modern Linear-inspired Config Studio.
  - Visually build/import/validate rules, preview real local folder dry-runs, execute, save `rules.json`, and undo past runs directly from the browser.
  - Also works completely offline as a standalone static HTML file (and auto-deploys to GitHub Pages).
- **Modern Subcommand CLI + Backwards Compatibility:** Clean subcommands (`sfm run`, `sfm watch`, `sfm ui`, `sfm undo`, `sfm history`, `sfm validate`, `sfm init`, `sfm service`) while keeping legacy flat flags (`python3 cli.py --base-dir ... --config ...`) working seamlessly.
- **Deep File Inspection:**
  - **Magic-byte MIME sniffing** for PDF, PNG, JPEG, GIF, WebP, ZIP, GZIP, TAR, 7z, RAR, MP4/MOV, MKV, MP3, FLAC, WAV, OGG, SQLite, ELF, PE/EXE, WOFF/WOFF2.
  - **Pure-Python EXIF capture-date parser** (`{exif_year}`, `{exif_month}`, `{exif_date}`) for JPEG/TIFF photos.
  - **SHA-256 duplicate detection** with size pre-filtering (skips 0-byte sentinel files).
- **Safety First:** Safe OS Trash (`trash`), automatic LIFO undo journaling (`sfm undo`), conflict policies (`rename`, `skip`, `overwrite`, `keep_newer`, `keep_larger`), `--prune-empty-dirs`, streaming 64 KiB text search with binary & 50 MiB guards, path traversal protection, and corrupted archive detection.
- **Background Automation (`sfm service`):** Generates/installs `systemd` user timers (Linux), `launchd` agents (macOS), or Task Scheduler scripts (Windows).

---

## Installation

```bash
# Install CLI entry points (`smart-file-manager` and `sfm`)
pip install -e .

# Or run directly without installing
python3 -m smart_file_manager --help
```

---

## Quick Start

```bash
# 1. Launch the interactive Local Config Studio Web UI
sfm ui --base-dir ~/Downloads

# 2. Or generate a starter config via CLI
sfm init rules.json

# 3. Validate rules (ideal for CI/CD)
sfm validate rules.json

# 4. Preview planned actions safely (no files touched)
sfm run --base-dir ~/Downloads --config rules.json --recursive --dry-run

# 5. Execute and prune empty directories left behind
sfm run --base-dir ~/Downloads --config rules.json --recursive --prune-empty-dirs --report run.json

# 6. Inspect run history and undo the last run if needed
sfm history
sfm undo --dry-run
sfm undo

# 7. Run continuously in watch mode or install as an OS background service
sfm watch --base-dir ~/Downloads --config rules.json --interval 10
sfm service --base-dir ~/Downloads --config rules.json --interval 15 --install
```

---

## Configuration Schema

Top-level keys:
- `rules` (**required**): Ordered list of rule objects.
- `defaults` (optional): `{"on_conflict": "rename", "dest_base": "~/Organized"}`.
- `ignore_extensions` (optional): In-progress extensions to skip (default: `[".crdownload", ".part", ".tmp"]`).

### Supported Matchers (`when`)

| Filter | Accepted Values | Description |
| :--- | :--- | :--- |
| `extension` | String or list | Case-insensitive extension match (leading dot optional). |
| `category` | String or list | `images`, `documents`, `spreadsheets`, `presentations`, `videos`, `audio`, `archives`, `code`, `installers`, `ebooks`, `fonts`, `other` (with magic-byte fallback). |
| `mime_type` | String or list | Wildcard MIME match using magic-byte inspection + extension fallback (e.g., `"image/*"`, `"application/pdf"`). |
| `name` | String or list | Filename wildcard glob via `fnmatch` (e.g., `"Screenshot*"`). |
| `regex` | String or list | Regular expression matched against filename (validated at load time). |
| `size_mb` | Number, size string, or range | e.g., `500`, `"500KB"`, `"1.5GB"`, `{"greater_than": 10, "less_than": 500}`. |
| `age_days` | Number or range | Days since last modification (`mtime`). |
| `created_days` | Number or range | Days since creation (`birthtime`, falling back to `ctime`). |
| `url` | String or list | Case-insensitive substring match on OS download origin URL. |
| `contains_text` | String or list | Case-insensitive streamed text search (skips binary & >50 MiB files). |
| `is_empty` | Boolean | Match 0-byte files. |
| `is_hidden` | Boolean | Match dotfiles. |
| `duplicate` | Boolean | Match exact SHA-256 content duplicates of earlier non-empty files. |
| `not` | Condition object | Negates a nested `when` object. |
| `any` | List of condition objects | Matches if any branch matches (logical OR). |

### Supported Actions (`action`)

| Action | Description | Options |
| :--- | :--- | :--- |
| `move` | Move file to `dest`. | `dest` (required), `on_conflict` |
| `copy` | Copy file to `dest` (preserving metadata). | `dest` (required), `on_conflict` |
| `archive` | Append to `Archive_<DD-Mon-YYYY>.<format>` in `dest` and remove original. | `dest` (required), `format`: `zip`, `tar`, `tar.gz` |
| `rename` | Rename file in-place using dynamic format tokens. | `format` (required), `on_conflict` |
| `trash` | Safely move file to OS Trash (reversible via `sfm undo`). | None |
| `remove` | Permanently delete the file. | None |
| `symlink` | Create a symbolic link in `dest` pointing to the file. | `dest` (required), `on_conflict` |

#### Dynamic Template Tokens (`dest` & `rename.format`)
`{name}`, `{extension}`, `{extension_upper}`, `{category}`, `{parent}`, `{date}`, `{datetime}`, `{year}`, `{month}`, `{day}`, `{mtime_date}`, `{mtime_year}`, `{mtime_month}`, `{mtime_day}`, `{exif_date}`, `{exif_year}`, `{exif_month}`, `{exif_day}`, `{sha256_8}`.

---

## Exit Codes

| Code | Meaning |
| :---: | :--- |
| `0` | Success (all actions succeeded, skipped, or simulated in dry-run). |
| `1` | Runtime error (missing directory, failed action, or undo/IO failure). |
| `2` | Configuration schema validation error or invalid CLI arguments. |

---

## Testing

```bash
python3 -m unittest discover -s tests -v
```
