from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from .config import AppPaths
from .events import EventSink
from .util import CREATE_NO_WINDOW, LauncherError, DownloadItem, atomic_write_json, format_bytes

log = logging.getLogger("nbss.fetcher")


class FetchRunner:
    def __init__(self, paths: AppPaths, events: EventSink, fetcher_exe: Path):
        self.paths = paths
        self.events = events
        self.fetcher_exe = fetcher_exe
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def _set_proc(self, proc: subprocess.Popen[bytes] | None) -> None:
        with self._lock:
            self._proc = proc

    def terminate(self) -> None:
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def run(
        self,
        task_id: str,
        downloads: list[DownloadItem],
        natives: list[dict[str, Any]],
        phase: str,
        message: str,
        cancel_check: Callable[[], bool],
        on_process: Callable[[subprocess.Popen[bytes] | None], None] | None = None,
    ) -> dict[str, Any]:
        if not self.fetcher_exe.is_file():
            raise LauncherError("fetcher_missing", "下载组件缺失，运行时可能不完整", {"path": str(self.fetcher_exe)})
        job = {
            "id": task_id,
            "concurrency": 24,
            "phase": phase,
            "message": message,
            "downloads": [item.to_job() for item in downloads],
            "natives": natives,
        }
        job_path = self.paths.cache_dir / "jobs" / f"{task_id}-{uuid.uuid4().hex[:8]}.json"
        atomic_write_json(job_path, job)

        proc = subprocess.Popen(
            [str(self.fetcher_exe), "--job", str(job_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=CREATE_NO_WINDOW,
        )
        self._set_proc(proc)
        if on_process:
            on_process(proc)
        stderr_lines: list[str] = []

        def read_stderr() -> None:
            assert proc.stderr is not None
            try:
                for raw in iter(proc.stderr.readline, b""):
                    line = raw.decode("utf-8", "replace").strip()
                    if line:
                        stderr_lines.append(line)
                        if len(stderr_lines) > 80:
                            del stderr_lines[:40]
                        log.debug("fetcher: %s", line)
            except OSError:
                pass

        err_thread = threading.Thread(target=read_stderr, name="fetcher-stderr", daemon=True)
        err_thread.start()

        final: dict[str, Any] | None = None
        error_payload: dict[str, Any] | None = None
        try:
            assert proc.stdout is not None
            while True:
                if cancel_check():
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                    raise LauncherError("cancelled", "操作已取消")
                raw = proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = payload.get("type")
                if kind == "progress":
                    done = int(payload.get("done") or 0)
                    total = int(payload.get("total") or 0)
                    bytes_done = int(payload.get("bytes") or 0)
                    bytes_total = int(payload.get("totalBytes") or 0)
                    speed = float(payload.get("speed") or 0)
                    pphase = str(payload.get("phase") or phase)
                    self.events.progress(
                        task_id,
                        pphase,
                        message,
                        done=done,
                        total=total,
                        bytes_done=bytes_done,
                        bytes_total=bytes_total,
                        speed=speed,
                    )
                elif kind == "phase":
                    self.events.progress(
                        task_id,
                        str(payload.get("phase") or phase),
                        str(payload.get("message") or message),
                    )
                elif kind == "done":
                    final = payload
                elif kind == "error":
                    error_payload = payload
        finally:
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            err_thread.join(timeout=2)
            self._set_proc(None)
            if on_process:
                on_process(None)
            try:
                job_path.unlink(missing_ok=True)
            except OSError:
                pass

        if cancel_check():
            raise LauncherError("cancelled", "操作已取消")
        if proc.returncode != 0 or error_payload:
            detail = ""
            if error_payload:
                detail = str(error_payload.get("message") or error_payload.get("url") or "")
            if not detail and stderr_lines:
                detail = stderr_lines[-1]
            raise LauncherError(
                "download_failed",
                "文件下载失败" + (f"：{detail}" if detail else ""),
                {
                    "exit_code": proc.returncode,
                    "stderr": "\n".join(stderr_lines[-20:]),
                    "url": (error_payload or {}).get("url", ""),
                },
            )
        if not final:
            raise LauncherError(
                "download_failed",
                "下载组件未返回完成状态",
                {"exit_code": proc.returncode, "stderr": "\n".join(stderr_lines[-20:])},
            )
        self.events.progress(
            task_id,
            "complete",
            f"下载完成，共 {format_bytes(final.get('totalBytes') or 0)}",
            done=int(final.get("files") or 0),
            total=int(final.get("files") or 0),
            bytes_done=int(final.get("totalBytes") or 0),
            bytes_total=int(final.get("totalBytes") or 0),
        )
        return final
