from __future__ import annotations

import base64
import logging
import os
import re
import subprocess
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import APP_BRAND, APP_NAME, __version__
from .config import AppPaths, ConfigManager
from .events import EventSink
from .java import JavaRuntime
from .mojang import MojangService, expand_arguments
from .util import (
    CREATE_NO_WINDOW,
    ExtractionBudget,
    LauncherError,
    is_relative_to,
    offline_uuid,
    strip_ansi,
)

log = logging.getLogger("nbss.launch")

LINE_SPLIT = re.compile(rb"\r\n|\r|\n")
LOG4J_OPEN = re.compile(r"<log4j:Event\b([^>]*)>")
LOG4J_ATTR = re.compile(r'([\w:.-]+)="([^"]*)"')
LOG4J_MESSAGE = re.compile(r"<log4j:Message><!\[CDATA\[(.*?)\]\]></log4j:Message>", re.S)
LOG4J_THROWABLE = re.compile(r"<log4j:Throwable><!\[CDATA\[(.*?)\]\]></log4j:Throwable>", re.S)
MAX_LOG4J_EVENT_LINES = 2000
MAX_LOG4J_EVENT_CHARS = 256 * 1024


@dataclass
class LaunchPlan:
    args: list[str]
    java: Path
    cwd: Path
    log_path: Path
    version_id: str
    plan_path: Path


class LaunchSession:
    def __init__(
        self,
        proc: subprocess.Popen[bytes],
        log_path: Path,
        version_id: str,
        on_line: Callable[[str], None],
        on_exit: Callable[[int, float], None],
    ):
        self.proc = proc
        self.log_path = log_path
        self.version_id = version_id
        self.on_line = on_line
        self.on_exit = on_exit
        self.started_at = time.time()
        self._stop_requested = False
        self._exited = False
        self._lock = threading.Lock()
        self._log_event: list[str] | None = None
        self._thread = threading.Thread(target=self._reader, name="game-output", daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def pid(self) -> int:
        return int(self.proc.pid)

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
        if self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                try:
                    self.proc.kill()
                except OSError:
                    pass

    def _reader(self) -> None:
        buffer = b""
        fh = None
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            fh = self.log_path.open("a", encoding="utf-8", errors="replace", newline="\n")
            assert self.proc.stdout is not None
            read_chunk = getattr(self.proc.stdout, "read1", self.proc.stdout.read)
            while True:
                chunk = read_chunk(8192)
                if not chunk:
                    break
                buffer += chunk
                while True:
                    match = LINE_SPLIT.search(buffer)
                    if not match:
                        break
                    raw = buffer[: match.start()]
                    buffer = buffer[match.end():]
                    self._handle_line(raw, fh)
            if buffer:
                self._handle_line(buffer, fh)
            if self._log_event:
                self._output_line("\n".join(self._log_event), fh)
                self._log_event = None
        except OSError as exc:
            log.debug("game output read failed: %s", exc)
        finally:
            try:
                if fh:
                    fh.close()
            except OSError:
                pass
            try:
                code = self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                code = -1
            duration = time.time() - self.started_at
            already_exited = False
            with self._lock:
                if self._exited:
                    already_exited = True
                else:
                    self._exited = True
            if not already_exited:
                try:
                    self.on_exit(int(code), duration)
                except Exception:
                    log.exception("on_exit callback failed")

    def _handle_line(self, raw: bytes, fh: Any) -> None:
        text = strip_ansi(raw.decode("utf-8", "replace")).rstrip()
        if self._log_event is not None:
            self._log_event.append(text)
            size = sum(len(line) for line in self._log_event)
            if len(self._log_event) > MAX_LOG4J_EVENT_LINES or size > MAX_LOG4J_EVENT_CHARS:
                # An unterminated <log4j:Event> must not grow without bound.
                block = "\n".join(self._log_event)
                self._log_event = None
                self._output_line(block, fh)
                return
            if "</log4j:Event>" in text:
                block = "\n".join(self._log_event)
                self._log_event = None
                self._emit_log_event(block, fh)
            return
        stripped = text.strip()
        if stripped.startswith("<log4j:Event"):
            if "</log4j:Event>" in stripped:
                self._emit_log_event(stripped, fh)
            else:
                self._log_event = [text]
            return
        self._output_line(text, fh)

    def _emit_log_event(self, block: str, fh: Any) -> None:
        opening = LOG4J_OPEN.search(block)
        attrs = dict(LOG4J_ATTR.findall(opening.group(1))) if opening else {}
        level = attrs.get("level", "INFO").upper()
        thread_name = attrs.get("thread", "main")
        stamp = ""
        try:
            stamp = time.strftime("%H:%M:%S", time.localtime(int(attrs.get("timestamp", "0")) / 1000))
        except (ValueError, OSError, OverflowError):
            stamp = time.strftime("%H:%M:%S")
        message_match = LOG4J_MESSAGE.search(block)
        message = (message_match.group(1) if message_match else block).strip()
        self._output_line(f"[{stamp}] [{thread_name}/{level}]: {message}", fh)
        throwable_match = LOG4J_THROWABLE.search(block)
        if throwable_match and fh:
            try:
                fh.write(throwable_match.group(1).rstrip() + "\n")
                fh.flush()
            except OSError:
                pass

    def _output_line(self, text: str, fh: Any) -> None:
        if fh:
            try:
                fh.write(text + "\n")
                fh.flush()
            except OSError:
                pass
        try:
            self.on_line(text)
        except Exception:
            log.exception("on_line callback failed")


class Launcher:
    def __init__(
        self,
        paths: AppPaths,
        config: ConfigManager,
        events: EventSink,
        mojang: MojangService,
        helper_exe: Path,
        bootstrap_jar: Path,
    ):
        self.paths = paths
        self.config = config
        self.events = events
        self.mojang = mojang
        self.helper_exe = helper_exe
        self.bootstrap_jar = bootstrap_jar

    def _extract_natives(self, version_json: dict[str, Any], natives_dir: Path) -> None:
        plan = self.mojang.library_plan(version_json)
        if not plan.native_jars:
            natives_dir.mkdir(parents=True, exist_ok=True)
            return
        natives_dir.mkdir(parents=True, exist_ok=True)
        root = natives_dir.resolve()
        excludes = plan.native_excludes or ["META-INF/"]
        budget = ExtractionBudget(
            max_total_bytes=1024 * 1024 * 1024,
            max_file_bytes=256 * 1024 * 1024,
            max_entries=20_000,
        )
        for jar in plan.native_jars:
            if not jar.is_file():
                raise LauncherError("native_missing", "原生库文件缺失，请重新安装该版本", {"path": str(jar)})
            try:
                with zipfile.ZipFile(jar, "r") as zf:
                    for info in zf.infolist():
                        name = info.filename
                        if info.is_dir():
                            continue
                        if any(name.startswith(prefix) for prefix in excludes):
                            continue
                        if name.startswith("META-INF/") or name.endswith("module-info.class"):
                            continue
                        target = (natives_dir / name).resolve()
                        if not is_relative_to(target, root):
                            continue
                        budget.permit(name, info.file_size, info.compress_size)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as src, target.open("wb") as out:
                            while True:
                                chunk = src.read(1024 * 256)
                                if not chunk:
                                    break
                                budget.consume(name, len(chunk))
                                out.write(chunk)
            except (OSError, zipfile.BadZipFile) as exc:
                raise LauncherError("native_extract_failed", f"原生库解压失败：{jar.name}", {"error": str(exc)}) from exc

    def build_launch(
        self,
        version_id: str,
        manifest: dict[str, Any],
        username: str,
        java: JavaRuntime,
        memory_mb: int,
    ) -> LaunchPlan:
        version_json = self.mojang.resolve_version_json(version_id, manifest)
        version_dir = self.paths.versions_dir / version_id
        base_id = str(version_json.get("nbss_base_id") or version_id)
        jar_id = str(version_json.get("jar") or base_id)
        client_jar = self.paths.versions_dir / jar_id / f"{jar_id}.jar"
        if not client_jar.is_file():
            raise LauncherError("install_incomplete", "客户端文件缺失，请重新安装", {"missing": [str(client_jar)]})

        lib_plan = self.mojang.library_plan(version_json)
        missing = [str(p) for p in lib_plan.classpath if not p.is_file()]
        if missing:
            raise LauncherError(
                "install_incomplete",
                "部分库文件缺失，请重新安装该版本",
                {"missing": missing[:20], "count": len(missing)},
            )

        natives_dir = version_dir / "natives"
        if not natives_dir.is_dir() or not any(natives_dir.iterdir()):
            self.events.log("launcher", "⛏ 正在解压原生库…")
            self._extract_natives(version_json, natives_dir)

        assets_index = (version_json.get("assetIndex") or {}).get("id", "")
        assets_index_path = self.paths.assets_dir / "indexes" / f"{assets_index}.json"
        if not assets_index_path.is_file():
            raise LauncherError("install_incomplete", "资源索引缺失，请重新安装该版本", {"missing": [str(assets_index_path)]})

        log_config_path = None
        log_cfg = (((version_json.get("logging") or {}).get("client") or {}).get("file") or {})
        if log_cfg:
            candidate = self.paths.assets_dir / "log_configs" / str(log_cfg.get("id") or "")
            if candidate.is_file():
                log_config_path = candidate

        memory_mb = max(512, int(memory_mb))
        classpath = ";".join([str(p) for p in lib_plan.classpath] + [str(client_jar)])
        token = "0" * 32
        uuid = offline_uuid(username)

        replacements: dict[str, str] = {
            "auth_player_name": username,
            "version_name": version_id,
            "game_directory": str(self.paths.game_dir),
            "assets_root": str(self.paths.assets_dir),
            "assets_index_name": assets_index,
            "auth_uuid": uuid,
            "auth_access_token": token,
            "auth_session": token,
            "clientid": "",
            "auth_xuid": "",
            "user_type": "legacy",
            "version_type": version_json.get("type", "release"),
            "natives_directory": str(natives_dir),
            "launcher_name": APP_NAME,
            "launcher_version": __version__,
            "classpath": classpath,
            "classpath_separator": ";",
            "library_directory": str(self.paths.libraries_dir),
            "resolution_width": "854",
            "resolution_height": "480",
            "quickPlayPath": "",
            "quickPlaySingleplayer": "",
            "quickPlayMultiplayer": "",
            "quickPlayRealms": "",
            "path": str(log_config_path) if log_config_path else "",
            "game_assets": str(self.paths.assets_dir / "virtual" / "legacy"),
        }

        arguments = version_json.get("arguments") or {}
        jvm_args: list[str]
        game_args: list[str]
        if isinstance(arguments, dict) and isinstance(arguments.get("jvm"), list):
            jvm_args = expand_arguments(arguments.get("jvm"), replacements)
            game_args = expand_arguments(arguments.get("game"), replacements)
        else:
            jvm_args = []
            game_args = expand_arguments(version_json.get("minecraftArguments") or "", replacements)

        if any("${" in arg for arg in jvm_args + game_args):
            self.events.log("launcher", "⚠ 启动参数中存在未知占位符，已忽略相关参数", "warning")
            jvm_args = [a for a in jvm_args if "${" not in a]
            game_args = [a for a in game_args if "${" not in a]

        prefix = [f"-Xms{max(512, min(memory_mb // 2, 2048))}M", f"-Xmx{memory_mb}M", "-Dfile.encoding=UTF-8"]
        if not any(a.startswith("-Dminecraft.launcher.brand=") for a in jvm_args):
            prefix.append(f"-Dminecraft.launcher.brand={APP_NAME}")
        if not any(a.startswith("-Dminecraft.launcher.version=") for a in jvm_args):
            prefix.append(f"-Dminecraft.launcher.version={__version__}")
        if not any(a == "-Djava.library.path=" + str(natives_dir) or a.startswith("-Djava.library.path=") for a in jvm_args):
            prefix.append(f"-Djava.library.path={natives_dir}")
        if log_config_path:
            if not any(a.startswith("-Dlog4j.configurationFile=") for a in jvm_args):
                prefix.append(f"-Dlog4j.configurationFile={log_config_path}")
        else:
            jvm_args = [a for a in jvm_args if not a.startswith("-Dlog4j.configurationFile=")]

        if not any(a in ("-cp", "-classpath", "--class-path") for a in jvm_args):
            jvm_args.extend(["-cp", classpath])

        # Some newer versions put --userType in game args; ensure offline type is present.
        if "--userType" not in game_args and "--userType" not in jvm_args:
            game_args.extend(["--userType", "legacy"])
        if "--versionType" not in game_args:
            game_args.extend(["--versionType", str(version_json.get("type", "release"))])

        main_class = str(version_json.get("mainClass") or "net.minecraft.client.main.Main")
        final_args = prefix + jvm_args + [main_class] + game_args
        final_args = [str(a) for a in final_args]

        timestamp = time.strftime("%Y%m%d-%H%M%S")
        log_path = self.paths.logs_dir / f"game-{version_id}-{timestamp}.log"
        plan_dir = self.paths.cache_dir / "launch"
        plan_dir.mkdir(parents=True, exist_ok=True)
        plan_path = plan_dir / f"plan-{timestamp}-{os.getpid()}.properties"
        lines = [
            "# NBSS67 launch plan",
            f"version={version_id}",
            f"mainClass={main_class}",
            f"java={java.path}",
            f"cwd={self.paths.game_dir}",
        ]
        for idx, arg in enumerate(final_args):
            encoded = base64.b64encode(arg.encode("utf-8")).decode("ascii")
            lines.append(f"arg.{idx}={encoded}")
        plan_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        return LaunchPlan(
            args=final_args,
            java=Path(java.path),
            cwd=self.paths.game_dir,
            log_path=log_path,
            version_id=version_id,
            plan_path=plan_path,
        )

    def start_session(
        self,
        plan: LaunchPlan,
        on_line: Callable[[str], None],
        on_exit: Callable[[int, float], None],
    ) -> LaunchSession:
        if not self.helper_exe.is_file():
            raise LauncherError("helper_missing", "进程管理组件缺失，运行时可能不完整", {"path": str(self.helper_exe)})
        if not self.bootstrap_jar.is_file():
            raise LauncherError("bootstrap_missing", "Java 启动引导缺失，运行时可能不完整", {"path": str(self.bootstrap_jar)})
        plan.cwd.mkdir(parents=True, exist_ok=True)
        log_path = plan.log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"===== {APP_NAME} {__version__} · {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
            fh.write(f"version={plan.version_id}\njava={plan.java}\narguments={len(plan.args)}\n\n")

        cmd = [
            str(self.helper_exe),
            "run",
            "--log",
            str(log_path),
            "--cwd",
            str(plan.cwd),
            "--",
            str(plan.java),
            "-Xms32m",
            "-Xmx256m",
            "-Dfile.encoding=UTF-8",
            "-jar",
            str(self.bootstrap_jar),
            str(plan.plan_path),
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            creationflags=CREATE_NO_WINDOW,
        )
        return LaunchSession(proc, log_path, plan.version_id, on_line, on_exit)
