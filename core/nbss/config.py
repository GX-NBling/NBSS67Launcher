from __future__ import annotations

import copy
import json
import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .util import LauncherError, atomic_write_json, read_json, system_memory_mb

log = logging.getLogger("nbss.config")

CONFIG_KEYS = {
    "username",
    "game_dir",
    "java_mode",
    "java_path",
    "memory_mb",
    "selected_version",
    "auto_download_java",
    "show_snapshots",
    "launch_count",
    "play_time_seconds",
    "last_log",
    "window",
}


@dataclass
class AppPaths:
    data_dir: Path
    runtime_dir: Path
    game_dir: Path

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def java_dir(self) -> Path:
        return self.data_dir / "java"

    @property
    def versions_dir(self) -> Path:
        return self.game_dir / "versions"

    @property
    def libraries_dir(self) -> Path:
        return self.game_dir / "libraries"

    @property
    def assets_dir(self) -> Path:
        return self.game_dir / "assets"

    @property
    def mods_dir(self) -> Path:
        return self.game_dir / "mods"

    def ensure(self) -> None:
        for path in (
            self.data_dir,
            self.cache_dir,
            self.cache_dir / "versions",
            self.cache_dir / "jobs",
            self.logs_dir,
            self.java_dir,
            self.game_dir,
            self.versions_dir,
            self.libraries_dir,
            self.assets_dir,
            self.assets_dir / "indexes",
            self.assets_dir / "objects",
            self.mods_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def validate_game_dir(paths: AppPaths, candidate: Path) -> None:
    """Validate a candidate game directory without touching the saved config."""
    if not candidate.is_absolute():
        raise LauncherError("bad_game_dir", "游戏目录必须是绝对路径", {"path": str(candidate)})
    if candidate.exists() and not candidate.is_dir():
        raise LauncherError("bad_game_dir", "该路径是文件，不能作为游戏目录", {"path": str(candidate)})
    probe = AppPaths(
        data_dir=paths.data_dir,
        runtime_dir=paths.runtime_dir,
        game_dir=candidate,
    )
    try:
        probe.ensure()
        probe_file = candidate / ".nbss-write-test"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
    except OSError as exc:
        raise LauncherError(
            "bad_game_dir",
            "无法创建或写入游戏目录",
            {"path": str(candidate), "error": str(exc)},
        ) from exc


def default_memory() -> int:
    total = system_memory_mb()
    guess = max(2048, int(total * 0.25) // 512 * 512)
    return int(min(max(guess, 2048), 8192))


def default_config(paths: AppPaths) -> dict[str, Any]:
    return {
        "username": "Steve",
        "game_dir": str(paths.game_dir),
        "java_mode": "auto",
        "java_path": "",
        "memory_mb": default_memory(),
        "selected_version": "",
        "auto_download_java": True,
        "show_snapshots": False,
        "launch_count": 0,
        "play_time_seconds": 0,
        "last_log": "",
        "window": {"width": 1180, "height": 760, "maximized": False},
    }


class ConfigManager:
    def __init__(self, paths: AppPaths):
        self.paths = paths
        self.file = paths.data_dir / "config.json"
        self._lock = threading.RLock()
        self.config = default_config(paths)
        self.load()

    def load(self) -> None:
        raw = read_json(self.file, None)
        if not isinstance(raw, dict):
            return
        merged = default_config(self.paths)
        for key, value in raw.items():
            if key in merged and value is not None:
                merged[key] = value
        if not isinstance(merged.get("window"), dict):
            merged["window"] = default_config(self.paths)["window"]
        with self._lock:
            self.config = merged
            self._normalize()

    def _normalize(self) -> None:
        cfg = self.config
        username = str(cfg.get("username") or "Steve").strip()
        username = "".join(ch for ch in username if ch.isascii() and (ch.isalnum() or ch == "_"))
        cfg["username"] = (username or "Steve")[:16]
        game_dir = str(cfg.get("game_dir") or "").strip()
        game_path = Path(game_dir).expanduser() if game_dir else self.paths.game_dir
        # If the portable folder was moved, the old default <...>\data\minecraft
        # may no longer exist. Follow the exe instead of silently using a stale path.
        if (
            game_dir
            and not game_path.exists()
            and game_path.name.lower() == "minecraft"
            and game_path.parent.name.lower() == "data"
        ):
            game_path = self.paths.game_dir
        cfg["game_dir"] = str(game_path.resolve())
        if cfg.get("java_mode") not in ("auto", "manual"):
            cfg["java_mode"] = "auto"
        cfg["java_path"] = str(cfg.get("java_path") or "")
        try:
            mem = int(cfg.get("memory_mb") or 2048)
        except (TypeError, ValueError):
            mem = 2048
        total = system_memory_mb()
        upper = max(2048, min(32768, total - 1024))
        cfg["memory_mb"] = max(1024, min(mem, upper))
        cfg["auto_download_java"] = bool(cfg.get("auto_download_java", True))
        cfg["show_snapshots"] = bool(cfg.get("show_snapshots", False))
        cfg["launch_count"] = max(0, int(cfg.get("launch_count") or 0))
        cfg["play_time_seconds"] = max(0, int(cfg.get("play_time_seconds") or 0))
        cfg["selected_version"] = str(cfg.get("selected_version") or "")
        cfg["last_log"] = str(cfg.get("last_log") or "")

    @property
    def game_dir(self) -> Path:
        return Path(self.config["game_dir"])

    def save(self) -> None:
        with self._lock:
            atomic_write_json(self.file, self.config)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.config)

    def restore(self, snapshot: dict[str, Any]) -> None:
        with self._lock:
            self.config = copy.deepcopy(snapshot)

    def update(self, patch: dict[str, Any], *, save: bool = True) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return self.config
        allowed = {
            "username",
            "game_dir",
            "java_mode",
            "java_path",
            "memory_mb",
            "selected_version",
            "auto_download_java",
            "show_snapshots",
            "window",
        }
        with self._lock:
            for key, value in patch.items():
                if key in allowed:
                    self.config[key] = value
            self._normalize()
            if save:
                self.save()
            return self.config

    def bump_launch(self, seconds: int = 0) -> None:
        with self._lock:
            self.config["launch_count"] = int(self.config.get("launch_count", 0)) + 1
            self.config["play_time_seconds"] = int(self.config.get("play_time_seconds", 0)) + max(0, int(seconds))
            self.save()

    def set_last_log(self, path: Path | str) -> None:
        with self._lock:
            self.config["last_log"] = str(path)
            self.save()

    def as_dict(self) -> dict[str, Any]:
        return dict(self.config)

    def redacted(self) -> dict[str, Any]:
        return json.loads(json.dumps(self.config))


def exe_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def choose_data_dir(explicit: str | None = None) -> tuple[Path, str]:
    env = explicit or os.environ.get("NBSS67_DATA_DIR")
    if env:
        path = Path(env).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path, "env"
    base = exe_dir()
    portable = base / "data"
    try:
        portable.mkdir(parents=True, exist_ok=True)
        probe = portable / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return portable, "portable"
    except OSError:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(local) / "NBSS67Launcher"
        path.mkdir(parents=True, exist_ok=True)
        return path, "localappdata"


def setup_file_logging(paths: AppPaths) -> None:
    try:
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(paths.logs_dir / "core.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(handler)
        stderr = logging.StreamHandler(sys.stderr)
        stderr.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(stderr)
    except OSError:
        pass
