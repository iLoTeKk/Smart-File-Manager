"""Zero-dependency local HTTP server powering the interactive Config Studio Web UI."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from smart_file_manager import __version__
from smart_file_manager.config import ConfigError, validate_config_data
from smart_file_manager.engine import run_once
from smart_file_manager.journal import list_journals, undo_journal

logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 2 * 1024 * 1024  # 2 MiB


def _builder_html_path() -> Path:
    return Path(__file__).resolve().parent / "assets" / "config_builder.html"


def create_studio_server(
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    default_base_dir: str | None = None,
    default_config_path: str | None = None,
    journal_dir: Path | None = None,
    token: str | None = None,
) -> tuple[ThreadingHTTPServer, str]:
    """Create and return `(ThreadingHTTPServer, auth_token)` bound to `host:port`."""
    auth_token = token or secrets.token_urlsafe(24)
    html_file = _builder_html_path()

    class StudioHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("Studio HTTP: " + format, *args)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _require_auth(self) -> bool:
            provided = self.headers.get("X-SFM-Token", "")
            if not secrets.compare_digest(provided, auth_token):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid or missing session token"})
                return False
            return True

        def _read_json_body(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                return None
            if length <= 0 or length > MAX_REQUEST_BYTES:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Request body empty or too large"})
                return None
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return None
            if not isinstance(data, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON body must be an object"})
                return None
            return data

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]

            if path in ("/", "/index.html"):
                if not html_file.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Config Studio HTML not found"})
                    return
                html = html_file.read_text(encoding="utf-8")
                bootstrap = json.dumps(
                    {
                        "enabled": True,
                        "token": auth_token,
                        "version": __version__,
                        "defaultBaseDir": default_base_dir or str(Path.home() / "Downloads"),
                        "defaultConfigPath": default_config_path or "rules.json",
                    }
                )
                inject = f"<script>window.__SFM_SERVER__ = {bootstrap};</script>\n</head>"
                html = html.replace("</head>", inject, 1)
                body = html.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/health":
                self._send_json(HTTPStatus.OK, {"status": "ok", "version": __version__})
                return

            if path == "/api/history":
                if not self._require_auth():
                    return
                records = list_journals(journal_dir=journal_dir, limit=25)
                self._send_json(HTTPStatus.OK, {"history": records})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if not self._require_auth():
                return

            body = self._read_json_body()
            if body is None:
                return

            if path == "/api/validate":
                try:
                    cfg = validate_config_data(body.get("config"))
                    self._send_json(
                        HTTPStatus.OK,
                        {"valid": True, "rules": len(cfg.rules), "errors": []},
                    )
                except ConfigError as exc:
                    self._send_json(
                        HTTPStatus.OK,
                        {"valid": False, "rules": 0, "errors": exc.errors},
                    )
                return

            if path in ("/api/preview", "/api/execute"):
                dry_run = path == "/api/preview"
                base_dir_str = body.get("base_dir")
                if not isinstance(base_dir_str, str) or not base_dir_str.strip():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "'base_dir' is required"})
                    return
                base_dir = Path(base_dir_str).expanduser().resolve()
                if not base_dir.is_dir():
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": f"Directory does not exist: {base_dir}"},
                    )
                    return

                try:
                    app_cfg = validate_config_data(body.get("config"))
                except ConfigError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Invalid configuration", "errors": exc.errors},
                    )
                    return

                summary = run_once(
                    base_dir,
                    app_cfg,
                    recursive=bool(body.get("recursive", False)),
                    dry_run=dry_run,
                    include_temp=bool(body.get("include_temp", False)),
                    prune_empty=bool(body.get("prune_empty", False)),
                    journal_dir=journal_dir,
                )
                self._send_json(HTTPStatus.OK, summary.to_dict())
                return

            if path == "/api/save-config":
                target_str = body.get("path")
                if not isinstance(target_str, str) or not target_str.strip():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "'path' is required"})
                    return
                cfg_data = body.get("config")
                try:
                    validate_config_data(cfg_data)
                except ConfigError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Invalid configuration", "errors": exc.errors},
                    )
                    return
                target = Path(target_str).expanduser().resolve()
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open(target, "w", encoding="utf-8") as f:
                        json.dump(cfg_data, f, indent=2)
                        f.write("\n")
                    self._send_json(HTTPStatus.OK, {"saved": True, "path": str(target)})
                except OSError as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return

            if path == "/api/undo":
                jpath_str = body.get("journal_path")
                if not isinstance(jpath_str, str) or not jpath_str.strip():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "'journal_path' is required"})
                    return
                jpath = Path(jpath_str).expanduser().resolve()
                if not jpath.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Journal not found: {jpath}"})
                    return
                try:
                    summary = undo_journal(jpath, dry_run=bool(body.get("dry_run", False)))
                    self._send_json(HTTPStatus.OK, summary.to_dict())
                except (OSError, json.JSONDecodeError, KeyError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    server = ThreadingHTTPServer((host, port), StudioHandler)
    return server, auth_token


def run_studio_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    default_base_dir: str | None = None,
    default_config_path: str | None = None,
) -> int:
    """Start the local Config Studio server and block until Ctrl+C."""
    server, _token = create_studio_server(
        host=host,
        port=port,
        default_base_dir=default_base_dir,
        default_config_path=default_config_path,
    )
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    logger.info("Smart File Manager Studio running at %s (press Ctrl+C to stop)", url)

    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down Config Studio server...")
    finally:
        server.server_close()
    return 0
