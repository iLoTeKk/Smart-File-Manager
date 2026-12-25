# Smart File Manager

A production-ready, zero-dependency, rule-based CLI file organization and automation tool built with Python — complete with **safe OS Trash**, **automatic undo journaling**, **SHA-256 duplicate detection**, **dynamic path templates**, **continuous watch mode**, and a **built-in interactive HTML Config Builder**.

---

## Highlights

- **Zero External Runtime Dependencies:** Runs on Python 3.10+ using only the standard library.
- **Visual HTML Config Builder (`--config-builder`):** Build, import, validate, and export `rules.json` visually in any browser—no GUI toolkit required.
- **Undo & Transaction Journaling (`--undo`):** Every real run records reversible operations (`move`, `rename`, `copy`, `trash`, `symlink`) in an XDG history journal and can be reversed cleanly in LIFO order.
- **Safe OS Trash (`trash`):** Sends files to the system Trash (FreeDesktop.org XDG Trash with `.trashinfo` on Linux, `~/.Trash` on macOS) instead of irreversible deletion.
- **Rich Matchers & Boolean Logic:** Match by `extension`, `category`, `mime_type`, `name`, `regex`, `size_mb`, `age_days`, `created_days`, `url`, `contains_text`, `is_empty`, `is_hidden`, `duplicate` (size pre-filtered SHA-256), plus `not` and `any` combinators.
- **Dynamic Path & Rename Templates:** Organize files using `{category}`, `{mtime_year}`, `{mtime_month}`, `{extension_upper}`, `{date}`, `{datetime}`, `{parent}`, `{sha256_8}`, and more.
- **Conflict Policies & Rule Chaining:** Configure `on_conflict` (`rename`, `skip`, `overwrite`, `keep_newer`, `keep_larger`), disable rules with `"enabled": false`, and chain rules with `"continue": true`.
- **Production Safety:** Strict multi-error schema validation, streaming chunked text search (50 MiB & binary file guard), path traversal protection, case-insensitive filesystem rename handling, corrupted archive detection, atomic `.tar.gz` updates, and automatic destination-directory pruning.

---

## Installation

```bash
# Install CLI entry points (`smart-file-manager` and `sfm`)
pip install -e .

# Or run directly without installing
python3 -m smart_file_manager --help
python3 cli.py --help
```

---

## Quick Start

### 1. Generate a Config Visually (HTML Config Builder)
Launch the bundled interactive Config Builder in your browser:
```bash
sfm --config-builder
```
Or open [`smart_file_manager/assets/config_builder.html`](smart_file_manager/assets/config_builder.html) directly in any browser. You can pick from presets, import an existing `rules.json`, validate in real time, download your config, and copy the ready-to-run CLI command.

### 2. Or Generate a Starter Config via CLI
```bash
sfm --init rules.json
```

### 3. Preview with Dry-Run, Execute, and Undo if Needed
```bash
# Validate schema (great for CI/CD)
sfm --config rules.json --validate-only

# Preview exact planned operations without touching disk
sfm --base-dir ~/Downloads --config rules.json --dry-run

# Execute and save a JSON audit report
sfm --base-dir ~/Downloads --config rules.json --recursive --report run-report.json

# Undo the last run (supports --dry-run!)
sfm --undo --dry-run
sfm --undo

# Watch a folder continuously (polls every 10s with 2s settle time)
sfm --base-dir ~/Downloads --config rules.json --watch 10
```

---

## Configuration Schema

Top-level keys:
- `rules` (**required**): Ordered list of rule objects.
- `defaults` (optional): `{"on_conflict": "rename", "dest_base": "~/Organized"}`.
- `ignore_extensions` (optional): List of in-progress extensions to skip (default: `[".crdownload", ".part", ".tmp"]`).

### Supported Matchers (`when`)

| Filter | Accepted Values | Description |
| :--- | :--- | :--- |
| `extension` | String or list | Case-insensitive extension match (leading dot optional). |
| `category` | String or list | High-level category: `images`, `documents`, `spreadsheets`, `presentations`, `videos`, `audio`, `archives`, `code`, `installers`, `ebooks`, `fonts`, `other`. |
| `mime_type` | String or list | Wildcard MIME match (e.g., `"image/*"`, `"application/pdf"`). |
| `name` | String or list | Filename wildcard glob via `fnmatch` (e.g., `"Screenshot*"`). |
| `regex` | String or list | Regular expression matched against filename. |
| `size_mb` | Number, size string, or range | e.g., `500`, `"500KB"`, `"1.5GB"`, `{"greater_than": 10, "less_than": 500}`. |
| `age_days` | Number or range | Days since last modification (`mtime`). |
| `created_days` | Number or range | Days since creation (`birthtime`, falling back to `ctime`). |
| `url` | String or list | Case-insensitive substring match on OS download origin URL. |
| `contains_text` | String or list | Case-insensitive streamed text search (skips binary & >50 MiB files). |
| `is_empty` | Boolean | Match 0-byte files (`true`/`false`). |
| `is_hidden` | Boolean | Match dotfiles (`true`/`false`). |
| `duplicate` | Boolean | Match exact SHA-256 content duplicates of earlier non-empty files. |
| `not` | Condition object | Negates a nested `when` object. |
| `any` | List of condition objects | Matches if any branch matches (logical OR). |

### Supported Actions (`action`)

| Action | Description | Options |
| :--- | :--- | :--- |
| `move` | Move file to `dest`. | `dest` (required), `on_conflict` |
| `copy` | Copy file to `dest` (preserving metadata). | `dest` (required), `on_conflict` |
| `archive` | Append to `Archive_<DD-Mon-YYYY>.<format>` in `dest` and remove original. | `dest` (required), `format`: `zip` (default), `tar`, `tar.gz` |
| `rename` | Rename file in-place using dynamic format tokens. | `format` (required), `on_conflict` |
| `trash` | Safely move file to OS Trash (reversible via `--undo`). | None |
| `remove` | Permanently delete the file. | None |
| `symlink` | Create a symbolic link in `dest` pointing to the file. | `dest` (required), `on_conflict` |

#### Rule Options
- `name` / `description`: Optional metadata for logs and JSON reports.
- `enabled`: `true` (default) or `false` to disable a rule temporarily.
- `on_conflict`: `rename` (default), `skip`, `overwrite`, `keep_newer`, or `keep_larger`.
- `continue`: `false` (default) or `true` to keep evaluating subsequent rules after this rule executes.

#### Dynamic Template Tokens (`dest` and `rename.format`)
`{name}`, `{extension}`, `{extension_upper}`, `{category}`, `{parent}`, `{date}`, `{datetime}`, `{year}`, `{month}`, `{day}`, `{mtime_date}`, `{mtime_year}`, `{mtime_month}`, `{mtime_day}`, `{sha256_8}`.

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
