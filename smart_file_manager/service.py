"""OS background service & scheduler configuration generator (systemd, launchd, Windows Task Scheduler)."""

from __future__ import annotations

import platform
import shlex
import sys
from pathlib import Path
from typing import Literal

PlatformName = Literal["linux", "macos", "windows"]


def detect_platform() -> PlatformName:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        return "macos"
    if sys_name == "windows":
        return "windows"
    return "linux"


def generate_service_files(
    *,
    base_dir: Path,
    config_path: Path,
    interval_minutes: int = 15,
    recursive: bool = False,
    target_platform: PlatformName | None = None,
    python_executable: str | None = None,
) -> dict[str, str]:
    """Generate ready-to-install OS scheduler unit/script content keyed by filename."""
    plat = target_platform or detect_platform()
    py = python_executable or sys.executable
    base_str = str(base_dir.expanduser().resolve())
    cfg_str = str(config_path.expanduser().resolve())

    args = [py, "-m", "smart_file_manager", "run", "--base-dir", base_str, "--config", cfg_str]
    if recursive:
        args.append("--recursive")

    if plat == "linux":
        exec_cmd = " ".join(shlex.quote(a) for a in args)
        service_unit = (
            "[Unit]\n"
            "Description=Smart File Manager automated organization\n"
            "After=default.target\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart={exec_cmd}\n"
        )
        timer_unit = (
            "[Unit]\n"
            f"Description=Run Smart File Manager every {interval_minutes} minute(s)\n\n"
            "[Timer]\n"
            "OnBootSec=2min\n"
            f"OnUnitActiveSec={interval_minutes}min\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )
        return {
            "smart-file-manager.service": service_unit,
            "smart-file-manager.timer": timer_unit,
        }

    if plat == "macos":
        interval_secs = max(60, interval_minutes * 60)
        prog_args = "\n".join(f"        <string>{a}</string>" for a in args)
        plist = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n'
            "<dict>\n"
            "    <key>Label</key>\n"
            "    <string>com.smartfilemanager.agent</string>\n"
            "    <key>ProgramArguments</key>\n"
            "    <array>\n"
            f"{prog_args}\n"
            "    </array>\n"
            "    <key>StartInterval</key>\n"
            f"    <integer>{interval_secs}</integer>\n"
            "    <key>RunAtLoad</key>\n"
            "    <true/>\n"
            "</dict>\n"
            "</plist>\n"
        )
        return {"com.smartfilemanager.agent.plist": plist}

    # Windows PowerShell scheduled task script
    ps_args = f'-m smart_file_manager run --base-dir "{base_str}" --config "{cfg_str}"'
    if recursive:
        ps_args += " --recursive"
    ps_script = (
        f'$Action = New-ScheduledTaskAction -Execute "{py}" -Argument \'{ps_args}\'\n'
        f"$Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) "
        f"-RepetitionInterval (New-TimeSpan -Minutes {interval_minutes})\n"
        'Register-ScheduledTask -TaskName "SmartFileManager" '
        "-Action $Action -Trigger $Trigger -Description "
        '"Automated file organization via Smart File Manager" -Force\n'
    )
    return {"install_smart_file_manager_task.ps1": ps_script}


def install_service_files(
    files: dict[str, str],
    *,
    output_dir: Path | None = None,
    target_platform: PlatformName | None = None,
) -> list[Path]:
    """Write generated service files to `output_dir` (or the standard OS user service directory)."""
    plat = target_platform or detect_platform()
    if output_dir is not None:
        dest = output_dir.expanduser().resolve()
    elif plat == "linux":
        dest = Path.home() / ".config" / "systemd" / "user"
    elif plat == "macos":
        dest = Path.home() / "Library" / "LaunchAgents"
    else:
        dest = Path.cwd()

    dest.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename, content in files.items():
        path = dest / filename
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return written
