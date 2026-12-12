from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import shutil
from pathlib import Path
from typing import Any

from .config import AppPaths
from .util import LauncherError, run_capture, system_memory_mb

log = logging.getLogger("nbss.helper")


def fallback_sysinfo(path: Path | None = None) -> dict[str, Any]:
    disk_free = 0
    disk_total = 0
    try:
        usage = shutil.disk_usage(str(path or Path.home()))
        disk_free = usage.free
        disk_total = usage.total
    except OSError:
        pass
    return {
        "ok": True,
        "source": "python",
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpu": platform.processor() or "CPU",
        "cores": os.cpu_count() or 0,
        "memoryTotalMB": system_memory_mb(),
        "memoryAvailMB": 0,
        "diskFreeBytes": disk_free,
        "diskTotalBytes": disk_total,
    }


def probe(helper_exe: Path, data_dir: Path) -> dict[str, Any]:
    if helper_exe.is_file():
        code, out, err = run_capture([helper_exe, "probe", "--path", data_dir], timeout=10.0)
        if code == 0:
            text = out.strip()
            start = text.find("{")
            if start >= 0:
                try:
                    payload = json.loads(text[start:])
                    if isinstance(payload, dict) and payload.get("ok"):
                        payload["source"] = "native"
                        return payload
                except json.JSONDecodeError:
                    pass
        log.warning("native probe failed: code=%s err=%s", code, err[:300])
    return fallback_sysinfo(data_dir)


def os_caption() -> str:
    if os.name != "nt":
        return platform.platform()
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        ) as key:
            product = winreg.QueryValueEx(key, "ProductName")[0]
            build = winreg.QueryValueEx(key, "CurrentBuildNumber")[0]
            display = winreg.QueryValueEx(key, "DisplayVersion")[0]
            return f"{product} {display} (build {build})"
    except Exception:
        return platform.platform()


def is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False
