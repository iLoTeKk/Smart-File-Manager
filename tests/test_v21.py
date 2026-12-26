"""Tests for v2.1 features: magic-byte MIME, EXIF dates, empty-dir pruning, OS services, subcommands, and Live Studio Server."""

from __future__ import annotations

import io
import json
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from smart_file_manager.categories import (
    classify_category,
    detect_magic_mime,
    extract_exif_datetime,
    guess_mime_type,
    render_template,
)
from smart_file_manager.cli import EXIT_OK, main
from smart_file_manager.config import validate_config_data
from smart_file_manager.engine import run_once
from smart_file_manager.journal import list_journals
from smart_file_manager.server import create_studio_server
from smart_file_manager.service import generate_service_files, install_service_files


def _build_jpeg_with_exif_date(date_str: str) -> bytes:
    """Construct a minimal valid JPEG containing an APP1 Exif segment with DateTimeOriginal."""
    date_bytes = date_str.encode("ascii") + b"\x00"  # 20 bytes: "YYYY:MM:DD HH:MM:SS\x00"
    # Little-endian TIFF header (8 bytes)
    # IFD0 at offset 8: 1 entry (ExifIFD pointer 0x8769) -> 2 + 12 + 4 = 18 bytes -> ends at 26
    # ExifIFD at offset 26: 1 entry (DateTimeOriginal 0x9003) -> 2 + 12 + 4 = 18 bytes -> ends at 44
    # Date string at offset 44
    tiff = bytearray()
    tiff += b"II" + struct.pack("<HI", 42, 8)
    # IFD0: count=1, tag=0x8769, type=4 (LONG), count=1, value=26, next_ifd=0
    tiff += struct.pack("<HHHI", 1, 0x8769, 4, 1) + struct.pack("<II", 26, 0)
    # ExifIFD: count=1, tag=0x9003, type=2 (ASCII), count=20, offset=44, next_ifd=0
    tiff += struct.pack("<HHHI", 1, 0x9003, 2, len(date_bytes)) + struct.pack("<II", 44, 0)
    tiff += date_bytes

    app1_payload = b"Exif\x00\x00" + bytes(tiff)
    app1_segment = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    return b"\xff\xd8" + app1_segment + b"\xff\xd9"


class TestV21Features(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_magic_byte_mime_and_category_detection(self) -> None:
        # Misnamed PDF with .dat extension
        pdf_disguised = self.root / "download.dat"
        pdf_disguised.write_bytes(b"%PDF-1.7\n%...")
        self.assertEqual(detect_magic_mime(pdf_disguised), "application/pdf")
        self.assertEqual(guess_mime_type(pdf_disguised), "application/pdf")
        self.assertEqual(classify_category(pdf_disguised), "documents")

        # Extensionless PNG
        png_noext = self.root / "image_blob"
        png_noext.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        self.assertEqual(detect_magic_mime(png_noext), "image/png")
        self.assertEqual(classify_category(png_noext), "images")

        # WebP via RIFF container
        webp = self.root / "pic"
        webp.write_bytes(b"RIFF\x24\x00\x00\x00WEBPVP8 ")
        self.assertEqual(detect_magic_mime(webp), "image/webp")

    def test_exif_date_extraction_and_template_tokens(self) -> None:
        photo = self.root / "vacation.jpg"
        photo.write_bytes(_build_jpeg_with_exif_date("2023:08:19 14:25:00"))

        dt = extract_exif_datetime(photo)
        self.assertIsNotNone(dt)
        assert dt is not None
        self.assertEqual((dt.year, dt.month, dt.day), (2023, 8, 19))

        rendered = render_template("Photos/{exif_year}/{exif_month}/{exif_date}_{name}.{extension}", photo)
        self.assertEqual(rendered, "Photos/2023/08/2023-08-19_vacation.jpg")

    def test_prune_empty_dirs_after_recursive_move(self) -> None:
        inbox = self.root / "inbox"
        nested = inbox / "a" / "b"
        nested.mkdir(parents=True)
        (nested / "doc.pdf").write_bytes(b"%PDF-1.4")
        dest = self.root / "pdfs"

        cfg = validate_config_data(
            {"rules": [{"when": {"extension": "pdf"}, "action": "move", "dest": str(dest)}]}
        )
        summary = run_once(inbox, cfg, recursive=True, prune_empty=True, record_journal=False)
        self.assertEqual(summary.succeeded, 1)
        self.assertTrue((dest / "doc.pdf").exists())
        self.assertFalse(nested.exists())
        self.assertFalse((inbox / "a").exists())
        # Base dir itself must NEVER be deleted
        self.assertTrue(inbox.exists())
        self.assertEqual(len(summary.pruned_dirs), 2)

    def test_service_file_generation_and_install(self) -> None:
        cfg_path = self.root / "rules.json"
        cfg_path.write_text('{"rules": []}', encoding="utf-8")

        linux_files = generate_service_files(
            base_dir=self.root, config_path=cfg_path, interval_minutes=10, target_platform="linux"
        )
        self.assertIn("smart-file-manager.service", linux_files)
        self.assertIn("smart-file-manager.timer", linux_files)
        self.assertIn("OnUnitActiveSec=10min", linux_files["smart-file-manager.timer"])

        mac_files = generate_service_files(
            base_dir=self.root, config_path=cfg_path, interval_minutes=5, target_platform="macos"
        )
        self.assertIn("com.smartfilemanager.agent.plist", mac_files)
        self.assertIn("<integer>300</integer>", mac_files["com.smartfilemanager.agent.plist"])

        win_files = generate_service_files(
            base_dir=self.root, config_path=cfg_path, interval_minutes=15, target_platform="windows"
        )
        self.assertIn("install_smart_file_manager_task.ps1", win_files)

        out_dir = self.root / "svc_out"
        written = install_service_files(linux_files, output_dir=out_dir, target_platform="linux")
        self.assertEqual(len(written), 2)
        self.assertTrue(all(p.is_file() for p in written))

    def test_subcommand_cli_validate_run_service_and_history(self) -> None:
        inbox = self.root / "in"
        inbox.mkdir()
        (inbox / "a.txt").write_text("hello", encoding="utf-8")
        dest = self.root / "out"
        cfg = self.root / "rules.json"
        cfg.write_text(
            json.dumps({"rules": [{"when": {"extension": "txt"}, "action": "move", "dest": str(dest)}]}),
            encoding="utf-8",
        )
        journal_file = self.root / "j.json"

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["validate", str(cfg), "--json"]), EXIT_OK)
        self.assertTrue(json.loads(buf.getvalue())["valid"])

        buf_run = io.StringIO()
        with redirect_stdout(buf_run):
            code = main(
                [
                    "run",
                    "--base-dir",
                    str(inbox),
                    "--config",
                    str(cfg),
                    "--journal",
                    str(journal_file),
                    "--json",
                ]
            )
        self.assertEqual(code, EXIT_OK)
        self.assertTrue((dest / "a.txt").exists())

        buf_undo = io.StringIO()
        with redirect_stdout(buf_undo):
            self.assertEqual(main(["undo", str(journal_file), "--json"]), EXIT_OK)
        self.assertTrue((inbox / "a.txt").exists())

        buf_svc = io.StringIO()
        with redirect_stdout(buf_svc):
            self.assertEqual(
                main(
                    [
                        "service",
                        "--base-dir",
                        str(inbox),
                        "--config",
                        str(cfg),
                        "--platform",
                        "linux",
                        "--json",
                    ]
                ),
                EXIT_OK,
            )
        self.assertIn("smart-file-manager.timer", json.loads(buf_svc.getvalue())["files"])

    def test_live_studio_http_server_endpoints(self) -> None:
        inbox = self.root / "studio_inbox"
        inbox.mkdir()
        (inbox / "report.pdf").write_bytes(b"%PDF-1.5")
        dest = self.root / "studio_pdfs"
        jdir = self.root / "studio_journals"

        server, token = create_studio_server(
            host="127.0.0.1",
            port=0,
            default_base_dir=str(inbox),
            journal_dir=jdir,
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{port}"

        def _post(path: str, payload: dict, auth: str | None = token) -> tuple[int, dict]:
            req = urllib.request.Request(
                base_url + path,
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", **({"X-SFM-Token": auth} if auth else {})},
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        try:
            # 1. HTML bootstrap injection
            with urllib.request.urlopen(base_url + "/", timeout=5) as r:
                html = r.read().decode("utf-8")
                self.assertIn("window.__SFM_SERVER__", html)

            # 2. Unauthorized POST rejected with 403
            status_403, _ = _post("/api/validate", {"config": {"rules": []}}, auth=None)
            self.assertEqual(status_403, 403)

            # 3. Preview (dry-run) -> Execute -> History -> Undo
            cfg = {"rules": [{"when": {"extension": "pdf"}, "action": "move", "dest": str(dest)}]}
            st_prev, prev_data = _post("/api/preview", {"base_dir": str(inbox), "config": cfg})
            self.assertEqual(st_prev, 200)
            self.assertEqual(prev_data["dry_run_count"], 1)
            self.assertTrue((inbox / "report.pdf").exists())

            st_exec, exec_data = _post("/api/execute", {"base_dir": str(inbox), "config": cfg})
            self.assertEqual(st_exec, 200)
            self.assertEqual(exec_data["succeeded"], 1)
            self.assertTrue((dest / "report.pdf").exists())

            hist = list_journals(journal_dir=jdir)
            self.assertEqual(len(hist), 1)

            st_undo, undo_data = _post("/api/undo", {"journal_path": hist[0]["path"]})
            self.assertEqual(st_undo, 200)
            self.assertEqual(undo_data["succeeded"], 1)
            self.assertTrue((inbox / "report.pdf").exists())

            # 4. Save config to disk
            saved_cfg = self.root / "saved_rules.json"
            st_save, save_data = _post("/api/save-config", {"path": str(saved_cfg), "config": cfg})
            self.assertEqual(st_save, 200)
            self.assertTrue(save_data["saved"])
            self.assertTrue(saved_cfg.is_file())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
