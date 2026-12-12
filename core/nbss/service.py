from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import APP_NAME, __version__
from .config import AppPaths, ConfigManager, validate_game_dir
from .events import EventSink
from .fetcher import FetchRunner
from .helper import probe
from .java import discover_java, install_java, pick_java, JavaRuntime
from .launch import Launcher, LaunchSession
from .loaders import LoaderService, list_loader_versions, LOADER_LABELS
from .mods import ModrinthService
from .mojang import MojangService
from .util import LauncherError, DownloadItem, format_bytes, now_iso, tail_text

log = logging.getLogger("nbss.service")

MAX_CONSOLE_LINES = 4000


class Task:
    def __init__(self, kind: str):
        self.id = f"{kind}-{uuid.uuid4().hex[:10]}"
        self.kind = kind
        self.cancel_event = threading.Event()
        self.started = time.time()


class Service:
    def __init__(
        self,
        paths: AppPaths,
        config: ConfigManager,
        events: EventSink,
        fetcher: FetchRunner,
        helper_exe: Path,
        bootstrap_jar: Path,
        startup_warning: str = "",
    ):
        self.paths = paths
        self.config = config
        self.events = events
        self.fetcher = fetcher
        self.helper_exe = helper_exe
        self.bootstrap_jar = bootstrap_jar
        self.mojang = MojangService(paths)
        self.launcher = Launcher(paths, config, events, self.mojang, helper_exe, bootstrap_jar)
        self.loaders = LoaderService(paths, config, events, self.mojang)
        self.mods = ModrinthService(paths, config, events)
        self._task_lock = threading.Lock()
        self._task: Task | None = None
        self._game_lock = threading.Lock()
        self._session: LaunchSession | None = None
        self._game_version = ""
        self._started_at = 0.0
        self._shutting_down = False
        self._manual_stop = False
        self.startup_warning = startup_warning
        self._settings_lock = threading.RLock()
        self._sysinfo = probe(helper_exe, paths.data_dir)
        self._java_cache: list[JavaRuntime] | None = None
        self._java_cache_at = 0.0
        self._console: list[dict[str, Any]] = []
        self.paths.ensure()

    # ------------------------------------------------------------------ helpers
    def _busy(self) -> Task | None:
        with self._task_lock:
            return self._task

    def _begin(self, kind: str) -> Task:
        with self._task_lock:
            if self._task is not None:
                raise LauncherError(
                    "busy",
                    f"已有任务正在进行：{self._task.kind}",
                    {"task_id": self._task.id, "kind": self._task.kind},
                )
            task = Task(kind)
            self._task = task
            return task

    def _end(self, task: Task) -> None:
        with self._task_lock:
            if self._task is task:
                self._task = None
        try:
            self.fetcher.terminate()
        except Exception:
            pass

    def _ensure_not_running(self, action: str) -> None:
        with self._game_lock:
            if self._session is not None:
                raise LauncherError("game_running", f"游戏正在运行，无法{action}")

    def _java_runtimes(self, refresh: bool = False) -> list[JavaRuntime]:
        if not refresh and self._java_cache and time.time() - self._java_cache_at < 120:
            return self._java_cache
        runtimes = discover_java(self.paths, self.config)
        self._java_cache = runtimes
        self._java_cache_at = time.time()
        return runtimes

    def _fetch_items(
        self,
        task: Task,
        items: list[DownloadItem],
        phase: str,
        message: str,
        natives: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        total = sum(int(i.size or 0) for i in items)
        self.events.progress(
            task.id,
            phase,
            message,
            total=len(items),
            bytes_total=total,
        )
        return self.fetcher.run(
            task.id,
            items,
            natives or [],
            phase,
            message,
            task.cancel_event.is_set,
        )

    def _require_manifest(self, force: bool = False) -> tuple[dict[str, Any], str | None]:
        manifest, source, warning = self.mojang.get_manifest(force=force)
        if warning:
            self.events.toast(warning, "warning", "版本清单")
        return manifest, warning

    def _require_version(self, version_id: str, force: bool = False) -> dict[str, Any]:
        manifest, _ = self._require_manifest(force)
        return self.mojang.get_version_json(version_id, manifest)

    def _init_paths(self) -> None:
        self.paths.game_dir = Path(self.config.config["game_dir"])
        self.paths.ensure()
        self.mojang = MojangService(self.paths)
        self.launcher = Launcher(self.paths, self.config, self.events, self.mojang, self.helper_exe, self.bootstrap_jar)
        self.loaders = LoaderService(self.paths, self.config, self.events, self.mojang)
        self.mods = ModrinthService(self.paths, self.config, self.events)

    # ------------------------------------------------------------------ API
    def init(self) -> dict[str, Any]:
        self.paths.ensure()
        manifest_error = ""
        latest = None
        try:
            manifest, _warning = self._require_manifest()
            latest = manifest.get("latest") or {}
        except LauncherError as exc:
            manifest_error = exc.message
        installed = self.mojang.installed_versions()
        java_runtimes = [r.to_dict() for r in self._java_runtimes()]
        latest_log = ""
        last_log = str(self.config.config.get("last_log") or "")
        if last_log and Path(last_log).is_file():
            latest_log = tail_text(Path(last_log), 250)
        return {
            "appName": APP_NAME,
            "appVersion": __version__,
            "config": self.config.redacted(),
            "paths": {
                "dataDir": str(self.paths.data_dir),
                "runtimeDir": str(self.paths.runtime_dir),
                "gameDir": str(self.paths.game_dir),
                "logsDir": str(self.paths.logs_dir),
                "assetsDir": str(self.paths.assets_dir),
                "librariesDir": str(self.paths.libraries_dir),
                "versionsDir": str(self.paths.versions_dir),
                "javaDir": str(self.paths.java_dir),
                "modsDir": str(self.paths.mods_dir),
            },
            "installed": installed,
            "java": {"runtimes": java_runtimes},
            "sysinfo": self._sysinfo,
            "latest": latest,
            "manifestError": manifest_error,
            "latestLog": latest_log,
            "warning": self.startup_warning,
            "task": (lambda t: {"id": t.id, "kind": t.kind} if t else None)(self._busy()),
        }

    def manifest(self, force: bool = False) -> dict[str, Any]:
        manifest, source, warning = self.mojang.get_manifest(force=force)
        versions = self.mojang.versions(manifest, include_snapshots=True)
        return {
            "latest": manifest.get("latest") or {},
            "versions": versions,
            "source": source,
            "warning": warning,
            "fetchedAt": now_iso(),
        }

    def version_detail(self, version_id: str) -> dict[str, Any]:
        manifest, _ = self._require_manifest()
        return self.mojang.version_detail(version_id, manifest)

    def install(self, version_id: str, force: bool = False) -> dict[str, Any]:
        self._ensure_not_running("安装版本")
        task = self._begin("install")
        try:
            manifest, _ = self._require_manifest()
            self.events.event("task", task_id=task.id, kind=task.kind, status="started", version=version_id)
            result = self.mojang.install(
                version_id,
                manifest,
                self.events,
                task.id,
                lambda items, phase, message, natives=None: self._fetch_items(task, items, phase, message, natives),
                force=force,
            )
            self._java_cache = None
            self.events.event("task", task_id=task.id, kind=task.kind, status="done", version=version_id)
            self.events.toast(f"Minecraft {version_id} 安装完成", "success", "📦 版本安装")
            return result
        finally:
            self._end(task)

    def cancel(self, task_id: str = "") -> dict[str, Any]:
        with self._task_lock:
            task = self._task
        if not task or (task_id and task.id != task_id):
            return {"cancelled": False}
        task.cancel_event.set()
        self.fetcher.terminate()
        self.loaders.cancel()
        return {"cancelled": True, "task_id": task.id}

    # ------------------------------------------------------------------ loaders
    def loader_versions(self, mc_version: str, loader: str, force: bool = False) -> dict[str, Any]:
        return list_loader_versions(mc_version, loader, force=force)

    def loader_install(
        self,
        mc_version: str,
        loader: str,
        loader_version: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        self._ensure_not_running("安装模组加载器")
        task = self._begin("loader")
        try:
            manifest, _ = self._require_manifest()
            base_json = self.mojang.get_version_json(mc_version, manifest)
            required_java = int((base_json.get("javaVersion") or {}).get("majorVersion") or 8)
            java = pick_java(self._java_runtimes(refresh=True), required_java, self.config)
            self.events.event(
                "task",
                task_id=task.id,
                kind=task.kind,
                status="started",
                version=mc_version,
                loader=loader,
            )
            if not self.mojang.is_installed(mc_version):
                self.events.log("loader", f"📦 正在先安装原版 Minecraft {mc_version}…")
                self.mojang.install(
                    mc_version,
                    manifest,
                    self.events,
                    task.id,
                    lambda items, phase, message, natives=None: self._fetch_items(
                        task, items, phase, message, natives
                    ),
                )
            result = self.loaders.install(
                mc_version,
                loader,
                loader_version,
                java,
                task.id,
                lambda items, phase, message, natives=None: self._fetch_items(
                    task, items, phase, message, natives
                ),
                task.cancel_event.is_set,
            )
            self.config.update({"selected_version": result["version"]})
            self.events.event(
                "task",
                task_id=task.id,
                kind=task.kind,
                status="done",
                version=result["version"],
                loader=loader,
            )
            label = LOADER_LABELS.get(loader, loader)
            self.events.toast(
                f"{label} {result.get('loaderVersion', '')} 已就绪，可以启动或安装模组了",
                "success",
                f"🧵 {label} 安装完成",
            )
            return {**result, "installed": self.mojang.installed_versions()}
        finally:
            self._end(task)

    # ------------------------------------------------------------------ mods
    def mods_search(
        self,
        query: str = "",
        mc_version: str = "",
        loader: str = "",
        offset: int = 0,
        limit: int = 20,
        sort: str = "relevance",
    ) -> dict[str, Any]:
        return self.mods.search(query, mc_version, loader, offset, limit, sort)

    def mods_list(self, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        return self.mods.list_mods(mc_version, loader)

    def mod_install(self, project_id: str, mc_version: str, loader: str) -> dict[str, Any]:
        self._ensure_not_running("安装模组")
        task = self._begin("mod")
        try:
            self.events.event(
                "task",
                task_id=task.id,
                kind=task.kind,
                status="started",
                project=project_id,
                version=mc_version,
                loader=loader,
            )
            result = self.mods.install(
                project_id,
                mc_version,
                loader,
                task.id,
                lambda items, phase, message, natives=None: self._fetch_items(
                    task, items, phase, message, natives
                ),
                task.cancel_event.is_set,
            )
            self.events.event(
                "task",
                task_id=task.id,
                kind=task.kind,
                status="done",
                project=project_id,
                version=mc_version,
                loader=loader,
            )
            return {**result, "mods": self.mods.list_mods(mc_version, loader)["mods"]}
        finally:
            self._end(task)

    def mod_toggle(
        self, filename: str, enabled: bool = True, mc_version: str = "", loader: str = ""
    ) -> dict[str, Any]:
        return self.mods.toggle(filename, bool(enabled), mc_version, loader)

    def mod_remove(self, filename: str, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        return self.mods.remove(filename, mc_version, loader)

    def java_detect(self, refresh: bool = True) -> dict[str, Any]:
        runtimes = self._java_runtimes(refresh=refresh)
        return {"runtimes": [r.to_dict() for r in runtimes]}

    def java_install(self, major: int) -> dict[str, Any]:
        task = self._begin("java")
        try:
            if not self.config.config.get("auto_download_java", True):
                raise LauncherError("java_download_disabled", "设置中已关闭 Java 自动下载")
            runtime = install_java(
                int(major),
                self.paths,
                self.config,
                self.events,
                task.id,
                lambda items, phase, message, natives=None: self._fetch_items(task, items, phase, message, natives),
                cancel_check=task.cancel_event.is_set,
            )
            self._java_cache = None
            self.events.event(
                "java_installed",
                major=runtime.major,
                path=runtime.path,
                version=runtime.version,
            )
            return runtime.to_dict()
        finally:
            self._end(task)

    def launch(self, version_id: str, username: str = "", memory_mb: int = 0) -> dict[str, Any]:
        self._ensure_not_running("启动游戏")
        if username or memory_mb:
            patch: dict[str, Any] = {}
            if username:
                patch["username"] = username
            if memory_mb:
                patch["memory_mb"] = memory_mb
            self.config.update(patch)
        username = self.config.config["username"]
        memory = int(self.config.config["memory_mb"])
        task = self._begin("launch")
        try:
            manifest, _ = self._require_manifest()
            resolved = self.mojang.resolve_version_json(version_id, manifest)
            loader = str(resolved.get("nbss_loader") or "")
            base_id = str(resolved.get("nbss_base_id") or version_id)
            required_java = int((resolved.get("javaVersion") or {}).get("majorVersion") or 8)
            java = pick_java(self._java_runtimes(refresh=True), required_java, self.config)
            self.events.event(
                "task",
                task_id=task.id,
                kind="launch",
                status="started",
                version=version_id,
                java=f"{java.major}",
            )

            if base_id != version_id and not self.mojang.is_installed(base_id):
                self.events.log("launcher", f"📦 正在补装基础版本 {base_id}…")
                self.mojang.install(
                    base_id,
                    manifest,
                    self.events,
                    task.id,
                    lambda items, phase, message, natives=None: self._fetch_items(task, items, phase, message, natives),
                )
            if not self.mojang.is_installed(version_id):
                if loader:
                    label = LOADER_LABELS.get(loader, loader)
                    raise LauncherError(
                        "loader_missing",
                        f"{label} 版本文件不完整，请在“模组”页重新安装该加载器",
                        {"id": version_id, "loader": loader},
                    )
                self.events.log("launcher", f"📦 首次启动 {version_id}，正在下载所需文件…")
                self.mojang.install(
                    version_id,
                    manifest,
                    self.events,
                    task.id,
                    lambda items, phase, message, natives=None: self._fetch_items(task, items, phase, message, natives),
                )
            else:
                self.events.progress(task.id, "prepare", "正在检查本地版本…", done=1, total=1)

            # Update selected version after successful preflight.
            self.config.update({"selected_version": version_id})
            try:
                plan = self.launcher.build_launch(version_id, manifest, username, java, memory)
            except LauncherError as exc:
                if exc.code != "install_incomplete":
                    raise
                if loader:
                    label = LOADER_LABELS.get(loader, loader)
                    raise LauncherError(
                        "loader_incomplete",
                        f"{label} 版本文件缺失，请在“模组”页重新安装该加载器",
                        exc.details,
                    ) from exc
                self.events.toast("本地文件不完整，正在自动修复…", "warning", "🔧 修复")
                self.mojang.install(
                    version_id,
                    manifest,
                    self.events,
                    task.id,
                    lambda items, phase, message, natives=None: self._fetch_items(task, items, phase, message, natives),
                    force=True,
                )
                plan = self.launcher.build_launch(version_id, manifest, username, java, memory)

            self.config.set_last_log(plan.log_path)
            self.paths.logs_dir.mkdir(parents=True, exist_ok=True)
            self.events.log("launcher", f"🚀 正在启动 Minecraft {version_id} · Java {java.major} · {memory} MB")
            session = self.launcher.start_session(plan, self._on_game_line, self._on_game_exit)
            with self._game_lock:
                if self._shutting_down:
                    session.stop()
                    raise LauncherError("shutting_down", "启动器正在退出")
                self._session = session
                self._game_version = version_id
                self._started_at = time.time()
                self._manual_stop = False
            session.start()
            self.events.state(game="running", version=version_id, pid=session.pid, logPath=str(plan.log_path))
            self.events.toast(f"Minecraft {version_id} 已启动", "success", "🚀 启动成功")
            self.events.event("task", task_id=task.id, kind="launch", status="done", version=version_id)
            return {
                "started": True,
                "version": version_id,
                "pid": session.pid,
                "javaMajor": java.major,
                "memoryMB": memory,
                "logPath": str(plan.log_path),
            }
        finally:
            self._end(task)

    def _on_game_line(self, line: str) -> None:
        self._console.append({"t": time.time(), "line": line})
        if len(self._console) > MAX_CONSOLE_LINES:
            del self._console[:1000]
        self.events.log("game", line)

    def _on_game_exit(self, code: int, duration: float) -> None:
        with self._game_lock:
            version = self._game_version
            manual = self._manual_stop
            self._session = None
            self._game_version = ""
            self._manual_stop = False
        self.config.bump_launch(int(duration))
        if manual:
            code = 0
        self.events.state(
            game="stopped",
            version=version,
            code=code,
            duration=int(duration),
            launchCount=int(self.config.config.get("launch_count") or 0),
            playTimeSeconds=int(self.config.config.get("play_time_seconds") or 0),
        )
        if code == 0:
            self.events.toast(f"游戏已退出，本次游玩 {max(1, int(duration // 60))} 分钟", "info", "👋 退出")
        else:
            self.events.toast(f"游戏异常退出（代码 {code}），请查看日志", "error", "💥 崩溃")
        self._console.clear()

    def stop_game(self) -> dict[str, Any]:
        with self._game_lock:
            session = self._session
            if session is not None:
                self._manual_stop = True
        if not session:
            return {"stopped": False}
        self.events.log("launcher", "⏹ 正在停止游戏…")
        session.stop()
        return {"stopped": True}

    def game_status(self) -> dict[str, Any]:
        with self._game_lock:
            running = self._session is not None
            version = self._game_version
            pid = self._session.pid if self._session else 0
        return {"running": running, "version": version, "pid": pid}

    def settings_save(self, patch: dict[str, Any] | None = None) -> dict[str, Any]:
        patch = patch or {}
        if not isinstance(patch, dict):
            patch = {}
        if "game_dir" in patch:
            candidate = patch.get("game_dir")
            if (
                not isinstance(candidate, str)
                or not candidate.strip()
                or not Path(candidate).expanduser().is_absolute()
            ):
                raise LauncherError(
                    "bad_game_dir",
                    "游戏目录必须是绝对路径",
                    {"path": str(candidate)},
                )
        with self._game_lock:
            running = self._session is not None
        if running and ("game_dir" in patch or "java_path" in patch or "java_mode" in patch):
            raise LauncherError("game_running", "游戏运行时不能修改目录或 Java 设置")
        with self._settings_lock:
            snapshot = self.config.snapshot()
            old_game_dir = self.paths.game_dir
            old_services = (self.mojang, self.launcher, self.loaders, self.mods)
            self.config.update(patch, save=False)
            new_game_dir = Path(self.config.config["game_dir"])
            if new_game_dir != old_game_dir:
                try:
                    validate_game_dir(self.paths, new_game_dir)
                except LauncherError:
                    self.config.restore(snapshot)
                    raise
            try:
                self.config.save()
                if new_game_dir != old_game_dir:
                    self._init_paths()
            except (OSError, LauncherError) as exc:
                self.config.restore(snapshot)
                try:
                    self.config.save()
                except OSError:
                    log.exception("failed to persist rolled-back settings")
                self.paths.game_dir = old_game_dir
                self.mojang, self.launcher, self.loaders, self.mods = old_services
                try:
                    self.paths.ensure()
                except OSError:
                    log.exception("failed to restore previous AppPaths")
                if isinstance(exc, LauncherError):
                    raise
                raise LauncherError(
                    "settings_save_failed",
                    "设置保存失败，已回滚到之前的配置",
                    {"error": str(exc)},
                ) from exc
            self._java_cache = None
        return {"config": self.config.redacted(), "paths": self._paths_dict(), "installed": self.mojang.installed_versions()}

    def _paths_dict(self) -> dict[str, Any]:
        return {
            "dataDir": str(self.paths.data_dir),
            "runtimeDir": str(self.paths.runtime_dir),
            "gameDir": str(self.paths.game_dir),
            "logsDir": str(self.paths.logs_dir),
            "assetsDir": str(self.paths.assets_dir),
            "librariesDir": str(self.paths.libraries_dir),
            "versionsDir": str(self.paths.versions_dir),
            "javaDir": str(self.paths.java_dir),
            "modsDir": str(self.paths.mods_dir),
        }

    def open_path(self, kind: str = "", path: str = "") -> dict[str, Any]:
        """Open one of the launcher's known locations.

        Only the kind enum below is accepted.  Arbitrary paths are ignored so
        the RPC surface cannot be used as a generic ``os.startfile`` proxy.
        """
        targets: dict[str, Path] = {
            "game": self.paths.game_dir,
            "logs": self.paths.logs_dir,
            "data": self.paths.data_dir,
            "java": self.paths.java_dir,
            "versions": self.paths.versions_dir,
            "mods": self.paths.mods_dir,
        }
        select_file = False
        if kind == "lastlog":
            last = str(self.config.config.get("last_log") or "")
            target = Path(last) if last else None
            select_file = bool(target and target.is_file())
        elif kind in targets:
            target = targets[kind]
        else:
            raise LauncherError("bad_path_kind", "不支持打开该路径类型", {"kind": kind})
        if not target:
            raise LauncherError("path_missing", "路径不存在")
        if target.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            raise LauncherError("path_missing", "路径不存在", {"path": str(target)})
        try:
            if os.name == "nt":
                if select_file:
                    subprocess.Popen(["explorer", "/select,", str(target)], creationflags=0)
                else:
                    os.startfile(str(target))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except OSError as exc:
            raise LauncherError("open_failed", "无法打开路径", {"path": str(target), "error": str(exc)}) from exc
        return {"opened": str(target)}

    def logs_latest(self) -> dict[str, Any]:
        last = str(self.config.config.get("last_log") or "")
        if not last or not Path(last).is_file():
            return {"path": last, "text": ""}
        return {"path": last, "text": tail_text(Path(last), 500)}

    def sysinfo(self) -> dict[str, Any]:
        self._sysinfo = probe(self.helper_exe, self.paths.data_dir)
        return self._sysinfo

    def shutdown(self) -> dict[str, Any]:
        self._shutting_down = True
        with self._task_lock:
            task = self._task
        if task:
            task.cancel_event.set()
        self.fetcher.terminate()
        self.stop_game()
        return {"ok": True}
