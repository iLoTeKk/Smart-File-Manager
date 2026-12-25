"""File category classification, MIME detection, hashing, and template token rendering."""

from __future__ import annotations

import hashlib
import mimetypes
from datetime import datetime
from pathlib import Path

# Curated high-level categories for real-world file organization
CATEGORY_EXTENSIONS: dict[str, frozenset[str]] = {
    "images": frozenset(
        {
            "jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "ico",
            "tif", "tiff", "heic", "heif", "avif", "raw", "cr2", "nef", "arw", "psd",
        }
    ),
    "documents": frozenset(
        {
            "pdf", "doc", "docx", "odt", "rtf", "txt", "md", "markdown",
            "tex", "pages", "rst", "org",
        }
    ),
    "spreadsheets": frozenset({"xls", "xlsx", "ods", "csv", "tsv", "numbers"}),
    "presentations": frozenset({"ppt", "pptx", "odp", "key"}),
    "videos": frozenset(
        {"mp4", "mkv", "mov", "avi", "wmv", "flv", "webm", "m4v", "mpeg", "mpg", "3gp"}
    ),
    "audio": frozenset(
        {"mp3", "wav", "flac", "aac", "ogg", "opus", "m4a", "wma", "aiff", "mid", "midi"}
    ),
    "archives": frozenset(
        {"zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar", "zst", "lz4", "cab"}
    ),
    "code": frozenset(
        {
            "py", "js", "ts", "tsx", "jsx", "java", "c", "cpp", "cc", "h", "hpp",
            "cs", "go", "rs", "rb", "php", "swift", "kt", "scala", "sh", "bash",
            "zsh", "ps1", "html", "htm", "css", "scss", "sass", "less", "sql",
            "json", "yaml", "yml", "toml", "xml", "ini", "cfg", "env", "dockerfile",
        }
    ),
    "installers": frozenset(
        {"exe", "msi", "dmg", "pkg", "deb", "rpm", "appimage", "apk", "iso", "img", "flatpak"}
    ),
    "ebooks": frozenset({"epub", "mobi", "azw", "azw3", "fb2", "cbz", "cbr"}),
    "fonts": frozenset({"ttf", "otf", "woff", "woff2", "eot"}),
}

SUPPORTED_CATEGORIES: tuple[str, ...] = tuple(sorted(CATEGORY_EXTENSIONS.keys()) + ["other"])

_EXT_TO_CATEGORY: dict[str, str] = {
    ext: cat for cat, exts in CATEGORY_EXTENSIONS.items() for ext in exts
}

_HASH_CHUNK_SIZE = 65_536


def classify_category(path: str | Path) -> str:
    """Return the high-level category name for a file path (or 'other')."""
    ext = Path(path).suffix.lstrip(".").lower()
    if not ext:
        return "other"
    return _EXT_TO_CATEGORY.get(ext, "other")


def guess_mime_type(path: str | Path) -> str:
    """Return the guessed MIME type for a file path (or 'application/octet-stream')."""
    mime, _ = mimetypes.guess_type(str(path))
    return (mime or "application/octet-stream").lower()


def compute_sha256(path: str | Path) -> str | None:
    """Compute the SHA-256 hex digest of a file using streaming 64 KiB chunks."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(_HASH_CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _sanitize_token(value: str) -> str:
    """Strip path separators and traversal markers from a substituted token value."""
    return value.replace("/", "_").replace("\\", "_").replace("..", "_")


def render_template(
    template: str,
    src: Path,
    *,
    now: datetime | None = None,
    sha256_hex: str | None = None,
    for_filename: bool = False,
) -> str:
    """Render dynamic placeholders in a destination path or filename format.

    Supported tokens:
      {name}            - filename stem (without extension)
      {extension}       - lowercase extension without leading dot
      {extension_upper} - uppercase extension without leading dot
      {category}        - file category (images, documents, code, other, ...)
      {parent}          - immediate parent folder name
      {date}            - current date (YYYY-MM-DD)
      {datetime}        - current timestamp (YYYY-MM-DD_HHMMSS)
      {year}            - current 4-digit year
      {month}           - current 2-digit month
      {day}             - current 2-digit day
      {mtime_date}      - file modification date (YYYY-MM-DD)
      {mtime_year}      - file modification 4-digit year
      {mtime_month}     - file modification 2-digit month
      {mtime_day}       - file modification 2-digit day
      {sha256_8}        - first 8 hex characters of file SHA-256 (computed lazily)
    """
    ts = now if now is not None else datetime.now()
    try:
        mtime_dt = datetime.fromtimestamp(src.stat().st_mtime)
    except OSError:
        mtime_dt = ts

    ext = src.suffix.lstrip(".")
    tokens: dict[str, str] = {
        "{name}": _sanitize_token(src.stem),
        "{extension}": _sanitize_token(ext),
        "{extension_upper}": _sanitize_token(ext.upper() or "NOEXT"),
        "{category}": classify_category(src),
        "{parent}": _sanitize_token(src.parent.name or "root"),
        "{datetime}": ts.strftime("%Y-%m-%d_%H%M%S"),
        "{date}": ts.strftime("%Y-%m-%d"),
        "{year}": ts.strftime("%Y"),
        "{month}": ts.strftime("%m"),
        "{day}": ts.strftime("%d"),
        "{mtime_date}": mtime_dt.strftime("%Y-%m-%d"),
        "{mtime_year}": mtime_dt.strftime("%Y"),
        "{mtime_month}": mtime_dt.strftime("%m"),
        "{mtime_day}": mtime_dt.strftime("%d"),
    }

    if "{sha256_8}" in template:
        digest = sha256_hex if sha256_hex is not None else (compute_sha256(src) or "00000000")
        tokens["{sha256_8}"] = digest[:8]

    rendered = template
    for placeholder, replacement in tokens.items():
        if placeholder in rendered:
            rendered = rendered.replace(placeholder, replacement)

    if for_filename and not ext and rendered.endswith("."):
        rendered = rendered.rstrip(".")

    return rendered
