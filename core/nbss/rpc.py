from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import __version__
from .config import AppPaths, ConfigManager, choose_data_dir, setup_file_logging
from .events import EventSink
from .fetcher import FetchRunner
from .service import Service
from .util import LauncherError

log = logging.getLogger("nbss.rpc")


class RpcServer:
    def __init__(self, data_dir: Path, runtime_dir: Path):
        self.data_dir = data_dir
        self.runtime_dir = runtime_dir
        self.paths = AppPaths(data_dir=data_dir, runtime_dir=runtime_dir, game_dir=data_dir / "minecraft")
        self.paths.ensure()
        setup_file_logging(self.paths)
        self.events = EventSink()
        self.config = ConfigManager(self.paths)
        startup_warning = ""
        self.paths.game_dir = Path(self.config.config["game_dir"])
        try:
            self.paths.ensure()
        except OSError as exc:
            fallback = data_dir / "minecraft"
            log.warning("configured game_dir is unusable (%s); falling back to %s", exc, fallback)
            self.config.update({"game_dir": str(fallback)}, save=False)
            try:
                self.config.save()
            except OSError:
                log.exception("failed to persist fallback game_dir")
            self.paths.game_dir = fallback
            self.paths.ensure()
            startup_warning = f"原游戏目录不可用，已回退到默认目录：{fallback}"
        self.fetcher = FetchRunner(self.paths, self.events, runtime_dir / "fetcher" / "nbss-fetch.exe")
        self.service = Service(
            self.paths,
            self.config,
            self.events,
            self.fetcher,
            runtime_dir / "native" / "nbss-helper.exe",
            runtime_dir / "java" / "nbss-bootstrap.jar",
            startup_warning=startup_warning,
        )
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="rpc")
        self._methods = {
            "init": self.service.init,
            "manifest": self.service.manifest,
            "version_detail": self.service.version_detail,
            "install": self.service.install,
            "launch": self.service.launch,
            "cancel": self.service.cancel,
            "loader_versions": self.service.loader_versions,
            "loader_install": self.service.loader_install,
            "mods_search": self.service.mods_search,
            "mods_list": self.service.mods_list,
            "mod_install": self.service.mod_install,
            "mod_toggle": self.service.mod_toggle,
            "mod_remove": self.service.mod_remove,
            "java_detect": self.service.java_detect,
            "java_install": self.service.java_install,
            "stop_game": self.service.stop_game,
            "game_status": self.service.game_status,
            "settings_save": self.service.settings_save,
            "open_path": self.service.open_path,
            "logs_latest": self.service.logs_latest,
            "sysinfo": self.service.sysinfo,
            "shutdown": self.service.shutdown,
        }

    def respond(self, request_id: Any, ok: bool, result: Any = None, error: Any = None) -> None:
        payload: dict[str, Any] = {"id": request_id, "ok": ok}
        if ok:
            payload["result"] = result
        else:
            payload["error"] = error
        self.events.emit(payload)

    def handle(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        method = str(message.get("method") or "")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        func = self._methods.get(method)
        if not func:
            self.respond(request_id, False, error={"code": "unknown_method", "message": f"未知方法：{method}", "details": {}})
            return
        try:
            result = func(**params)
            self.respond(request_id, True, result=result)
        except LauncherError as exc:
            self.respond(request_id, False, error=exc.to_dict())
        except TypeError as exc:
            log.warning("bad params for %s: %s", method, exc)
            self.respond(
                request_id,
                False,
                error={"code": "bad_params", "message": "请求参数不正确", "details": {"error": str(exc)}},
            )
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("RPC method %s failed", method)
            self.respond(
                request_id,
                False,
                error={"code": "internal_error", "message": "启动器内部错误", "details": {"error": str(exc)}},
            )

    def serve(self) -> int:
        self.events.event(
            "hello",
            appVersion=__version__,
            dataDir=str(self.data_dir),
            runtimeDir=str(self.runtime_dir),
            pid=os.getpid(),
        )
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                log.warning("invalid JSON from shell: %.200s", line)
                continue
            if not isinstance(message, dict):
                continue
            method = str(message.get("method") or "")
            if method == "shutdown":
                try:
                    result = self.service.shutdown()
                    self.respond(message.get("id"), True, result=result)
                except Exception as exc:
                    self.respond(message.get("id"), False, error={"code": "shutdown_failed", "message": str(exc), "details": {}})
                break
            self._executor.submit(self.handle, message)
        # stdin closed or shutdown requested
        try:
            self.service.shutdown()
        except Exception:
            log.exception("shutdown cleanup failed")
        self._executor.shutdown(wait=False, cancel_futures=True)
        time.sleep(0.15)
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nbss-core", description="NBSS67 Launcher core runtime")
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--app-version", default=__version__)
    parser.add_argument("--self-test", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.self_test:
        from .selftest import run_self_test

        runtime_dir = Path(args.runtime_dir).expanduser().resolve() if args.runtime_dir else None
        return run_self_test(runtime_dir)
    if args.data_dir:
        data_dir = Path(args.data_dir).expanduser().resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
    else:
        data_dir, _ = choose_data_dir()
    if args.runtime_dir:
        runtime_dir = Path(args.runtime_dir).expanduser().resolve()
    else:
        runtime_dir = Path(__file__).resolve().parents[1] / "runtime"
    server = RpcServer(data_dir, runtime_dir)
    try:
        return server.serve()
    except KeyboardInterrupt:
        return 130
    finally:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        os._exit(0)
