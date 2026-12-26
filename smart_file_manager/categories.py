"""File category classification, magic-byte MIME detection, EXIF date parsing, hashing, and templates."""

from __future__ import annotations

import hashlib
import mimetypes
import struct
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

# Ordered magic-byte signatures: (offset, signature_bytes, mime_type)
_MAGIC_SIGNATURES: tuple[tuple[int, bytes, str], ...] = (
    (0, b"%PDF-", "application/pdf"),
    (0, b"\x89PNG\r\n\x1a\n", "image/png"),
    (0, b"\xff\xd8\xff", "image/jpeg"),
    (0, b"GIF87a", "image/gif"),
    (0, b"GIF89a", "image/gif"),
    (0, b"BM", "image/bmp"),
    (0, b"II*\x00", "image/tiff"),
    (0, b"MM\x00*", "image/tiff"),
    (0, b"PK\x03\x04", "application/zip"),
    (0, b"PK\x05\x06", "application/zip"),
    (0, b"\x1f\x8b", "application/gzip"),
    (0, b"BZh", "application/x-bzip2"),
    (0, b"\xfd7zXZ\x00", "application/x-xz"),
    (0, b"7z\xbc\xaf\x27\x1c", "application/x-7z-compressed"),
    (0, b"Rar!\x1a\x07", "application/vnd.rar"),
    (257, b"ustar", "application/x-tar"),
    (0, b"fLaC", "audio/flac"),
    (0, b"OggS", "audio/ogg"),
    (0, b"ID3", "audio/mpeg"),
    (0, b"\x1a\x45\xdf\xa3", "video/x-matroska"),
    (0, b"SQLite format 3\x00", "application/vnd.sqlite3"),
    (0, b"\x7fELF", "application/x-executable"),
    (0, b"MZ", "application/vnd.microsoft.portable-executable"),
    (0, b"wOFF", "font/woff"),
    (0, b"wOF2", "font/woff2"),
)


def detect_magic_mime(path: str | Path) -> str | None:
    """Detect a file's MIME type by inspecting its binary header (magic bytes)."""
    try:
        with open(path, "rb") as f:
            header = f.read(264)
    except OSError:
        return None

    if not header:
        return None

    # RIFF containers (WebP, WAV, AVI)
    if len(header) >= 12 and header[:4] == b"RIFF":
        subtype = header[8:12]
        if subtype == b"WEBP":
            return "image/webp"
        if subtype == b"WAVE":
            return "audio/wav"
        if subtype == b"AVI ":
            return "video/x-msvideo"

    # ISO Base Media File Format (MP4, MOV, M4A, HEIC)
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1"):
            return "image/heic"
        if brand in (b"M4A ", b"M4B "):
            return "audio/mp4"
        if brand == b"qt  ":
            return "video/quicktime"
        return "video/mp4"

    for offset, sig, mime in _MAGIC_SIGNATURES:
        end = offset + len(sig)
        if len(header) >= end and header[offset:end] == sig:
            # Distinguish ZIP-based Office/EPUB formats via extension when possible
            if mime == "application/zip":
                ext_mime, _ = mimetypes.guess_type(str(path))
                if ext_mime and ext_mime.lower() != "application/zip":
                    return ext_mime.lower()
            return mime

    return None


def classify_category(path: str | Path) -> str:
    """Return the high-level category name for a file path (or 'other')."""
    ext = Path(path).suffix.lstrip(".").lower()
    if ext and ext in _EXT_TO_CATEGORY:
        return _EXT_TO_CATEGORY[ext]

    # Fallback to magic-byte MIME classification for extensionless/misnamed files
    magic = detect_magic_mime(path)
    if magic:
        if magic.startswith("image/"):
            return "images"
        if magic.startswith("video/"):
            return "videos"
        if magic.startswith("audio/"):
            return "audio"
        if magic == "application/pdf":
            return "documents"
        if magic in (
            "application/zip",
            "application/gzip",
            "application/x-tar",
            "application/x-bzip2",
            "application/x-xz",
            "application/x-7z-compressed",
            "application/vnd.rar",
        ):
            return "archives"
        if magic.startswith("font/"):
            return "fonts"
    return "other"


def guess_mime_type(path: str | Path) -> str:
    """Return the MIME type using magic-byte inspection with extension fallback."""
    magic = detect_magic_mime(path)
    if magic is not None:
        return magic
    mime, _ = mimetypes.guess_type(str(path))
    return (mime or "application/octet-stream").lower()


def _parse_exif_tiff_date(tiff_data: bytes) -> datetime | None:
    """Parse DateTimeOriginal (0x9003) or DateTime (0x0132) from raw TIFF EXIF bytes."""
    if len(tiff_data) < 8:
        return None
    byte_order = tiff_data[:2]
    if byte_order == b"II":
        endian = "<"
    elif byte_order == b"MM":
        endian = ">"
    else:
        return None

    magic = struct.unpack(f"{endian}H", tiff_data[2:4])[0]
    if magic != 42:
        return None

    ifd0_offset = struct.unpack(f"{endian}I", tiff_data[4:8])[0]

    def _read_ifd(offset: int) -> dict[int, tuple[int, int, bytes]]:
        entries: dict[int, tuple[int, int, bytes]] = {}
        if offset < 0 or offset + 2 > len(tiff_data):
            return entries
        count = struct.unpack(f"{endian}H", tiff_data[offset : offset + 2])[0]
        pos = offset + 2
        for _ in range(min(count, 256)):
            if pos + 12 > len(tiff_data):
                break
            tag, typ, cnt = struct.unpack(f"{endian}HHI", tiff_data[pos : pos + 8])
            val_bytes = tiff_data[pos + 8 : pos + 12]
            entries[tag] = (typ, cnt, val_bytes)
            pos += 12
        return entries

    def _extract_ascii(entry: tuple[int, int, bytes]) -> str | None:
        typ, cnt, val_bytes = entry
        if typ != 2 or cnt <= 0 or cnt > 64:
            return None
        if cnt <= 4:
            raw = val_bytes[:cnt]
        else:
            val_offset = struct.unpack(f"{endian}I", val_bytes)[0]
            if val_offset + cnt > len(tiff_data):
                return None
            raw = tiff_data[val_offset : val_offset + cnt]
        return raw.rstrip(b"\x00").decode("ascii", errors="ignore").strip()

    def _parse_dt(text: str | None) -> datetime | None:
        if not text:
            return None
        try:
            return datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
        except ValueError:
            return None

    ifd0 = _read_ifd(ifd0_offset)
    # Check ExifIFD pointer (tag 0x8769) for DateTimeOriginal (0x9003)
    if 0x8769 in ifd0:
        exif_offset = struct.unpack(f"{endian}I", ifd0[0x8769][2])[0]
        exif_ifd = _read_ifd(exif_offset)
        for tag in (0x9003, 0x9004):
            if tag in exif_ifd:
                dt = _parse_dt(_extract_ascii(exif_ifd[tag]))
                if dt is not None:
                    return dt

    # Fallback to IFD0 DateTime (0x0132)
    if 0x0132 in ifd0:
        return _parse_dt(_extract_ascii(ifd0[0x0132]))

    return None


def extract_exif_datetime(path: str | Path) -> datetime | None:
    """Extract capture datetime from JPEG or TIFF EXIF metadata (pure Python, zero deps)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
            if len(head) < 4:
                return None

            # Direct TIFF file
            if head[:2] in (b"II", b"MM"):
                f.seek(0)
                return _parse_exif_tiff_date(f.read(131_072))

            # JPEG SOI marker
            if head[:2] != b"\xff\xd8":
                return None

            f.seek(2)
            # Scan JPEG segments up to 64 segments to find APP1 (0xFFE1) Exif
            for _ in range(64):
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    break
                seg_type = marker[1]
                # Start of Scan (0xDA) or End of Image (0xD9)
                if seg_type in (0xDA, 0xD9):
                    break
                length_bytes = f.read(2)
                if len(length_bytes) < 2:
                    break
                seg_len = struct.unpack(">H", length_bytes)[0]
                if seg_len < 2:
                    break
                payload_len = seg_len - 2
                if seg_type == 0xE1 and payload_len <= 131_072:
                    payload = f.read(payload_len)
                    if payload.startswith(b"Exif\x00\x00"):
                        return _parse_exif_tiff_date(payload[6:])
                else:
                    f.seek(payload_len, 1)
    except OSError:
        return None
    return None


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
      {year} / {month} / {day}
      {mtime_date} / {mtime_year} / {mtime_month} / {mtime_day}
      {exif_date} / {exif_year} / {exif_month} / {exif_day} (EXIF capture date, falls back to mtime)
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

    if any(k in template for k in ("{exif_date}", "{exif_year}", "{exif_month}", "{exif_day}")):
        exif_dt = extract_exif_datetime(src) or mtime_dt
        tokens["{exif_date}"] = exif_dt.strftime("%Y-%m-%d")
        tokens["{exif_year}"] = exif_dt.strftime("%Y")
        tokens["{exif_month}"] = exif_dt.strftime("%m")
        tokens["{exif_day}"] = exif_dt.strftime("%d")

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
