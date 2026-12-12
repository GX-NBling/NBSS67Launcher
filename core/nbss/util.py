from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TextIO

APP_USER_AGENT = "NBSS67Launcher/0.1 (Windows; offline launcher)"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class LauncherError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


ALLOWED_HTTP_SCHEMES = ("http", "https")
MAX_HTTP_BYTES = 64 * 1024 * 1024


def validate_http_url(url: str) -> str:
    """Reject non-HTTP(S) URLs before handing them to urllib."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError as exc:
        raise LauncherError("bad_url", "下载地址不合法", {"url": url}) from exc
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_HTTP_SCHEMES:
        raise LauncherError(
            "bad_url_scheme",
            "只允许 http/https 网络地址",
            {"url": url, "scheme": parts.scheme},
        )
    if not parts.netloc:
        raise LauncherError("bad_url", "下载地址缺少主机名", {"url": url})
    return url


class _CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Apply the same scheme allowlist to every redirect hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        validate_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_HTTP_OPENER = urllib.request.build_opener(_CheckedRedirectHandler())


def http_get_bytes(
    url: str,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
    max_bytes: int = MAX_HTTP_BYTES,
) -> bytes:
    validate_http_url(url)
    hdrs = {"User-Agent": APP_USER_AGENT, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with _HTTP_OPENER.open(req, timeout=timeout) as resp:
            declared = resp.headers.get("Content-Length")
            if declared:
                try:
                    if int(declared) > max_bytes:
                        raise LauncherError(
                            "response_too_large",
                            "服务器返回的数据超过允许大小",
                            {"url": url, "size": int(declared), "limit": max_bytes},
                        )
                except ValueError:
                    pass
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise LauncherError(
                    "response_too_large",
                    "服务器返回的数据超过允许大小",
                    {"url": url, "limit": max_bytes},
                )
            return data
    except LauncherError:
        raise
    except urllib.error.HTTPError as exc:
        raise LauncherError("http_error", f"请求失败：HTTP {exc.code}", {"url": url}) from exc
    except urllib.error.URLError as exc:
        raise LauncherError("network_error", f"网络请求失败：{exc.reason}", {"url": url}) from exc
    except TimeoutError as exc:
        raise LauncherError("network_timeout", "网络请求超时", {"url": url}) from exc


def http_get_json(url: str, timeout: float = 30.0) -> Any:
    raw = http_get_bytes(url, timeout=timeout, headers={"Accept": "application/json"})
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LauncherError("bad_json", "服务器返回了无法解析的数据", {"url": url}) from exc


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


_REPLACE_LOCKS: dict[str, threading.Lock] = {}
_REPLACE_LOCKS_GUARD = threading.Lock()


def _replace_lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _REPLACE_LOCKS_GUARD:
        lock = _REPLACE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _REPLACE_LOCKS[key] = lock
        return lock


def _replace_with_retry(tmp: Path, path: Path) -> None:
    """Replace a file, serializing in-process writers and retrying transient locks.

    Windows refuses ``os.replace`` while another handle has the destination
    open, and concurrent replacements of the same path can surface as
    ``PermissionError``.  A per-target lock removes the in-process race; the
    short retry loop tolerates external readers such as antivirus scanners.
    """
    lock = _replace_lock_for(path)
    delay = 0.01
    for attempt in range(8):
        try:
            with lock:
                os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.2)


def _atomic_write(path: Path, writer: Callable[[TextIO], None]) -> None:
    """Write through a unique temp file, fsync, then atomically replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            writer(fh)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    def write(fh: TextIO) -> None:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    _atomic_write(path, write)


def write_text(path: Path, text: str) -> None:
    _atomic_write(path, lambda fh: fh.write(text))


def sha1_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as fh:
        while True:
            data = fh.read(chunk)
            if not data:
                break
            digest.update(data)
    return digest.hexdigest()


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            data = fh.read(chunk)
            if not data:
                break
            digest.update(data)
    return digest.hexdigest()


def offline_uuid(name: str) -> str:
    """Mimic Java's UUID.nameUUIDFromBytes(("OfflinePlayer:" + name).getBytes(UTF_8))."""
    digest = bytearray(hashlib.md5(("OfflinePlayer:" + name).encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def format_bytes(num: int | float | None) -> str:
    if not num or num <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(num)
    idx = 0
    while value >= 1024 and idx < len(units) - 1:
        value /= 1024
        idx += 1
    if idx == 0:
        return f"{int(value)} {units[idx]}"
    return f"{value:.1f} {units[idx]}"


def parse_java_major(version: str) -> int:
    if not version:
        return 0
    parts = version.split(".")
    try:
        if parts[0] == "1" and len(parts) > 1:
            return int(re.match(r"\d+", parts[1]).group(0))  # type: ignore[union-attr]
        return int(re.match(r"\d+", parts[0]).group(0))  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        return 0


def parse_java_properties(stderr_text: str) -> dict[str, str]:
    props: dict[str, str] = {}
    for line in stderr_text.splitlines():
        line = line.strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key and " " not in key:
            props[key] = value.strip()
    return props


def run_capture(args: list[str | os.PathLike[str]], timeout: float = 15.0,
                cwd: Path | None = None, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            [str(a) for a in args],
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except OSError as exc:
        return -2, "", str(exc)


def which(cmd: str) -> str | None:
    found = shutil.which(cmd)
    return found


def sanitize_username(value: str) -> str:
    value = (value or "").strip()
    value = re.sub(r"[^A-Za-z0-9_]", "", value)
    return value[:16]


def is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


def unique_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for path in paths:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def tail_text(path: Path, max_lines: int = 400, max_bytes: int = 2 * 1024 * 1024) -> str:
    """Read only the end of a log file instead of loading it fully into memory."""
    if max_lines <= 0:
        return ""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            position = fh.tell()
            block = 64 * 1024
            data = b""
            # Read backwards in blocks until enough line breaks or the byte cap.
            while position > 0 and len(data) < max_bytes and data.count(b"\n") <= max_lines:
                step = min(block, position)
                position -= step
                fh.seek(position)
                data = fh.read(step) + data
        text = data.decode("utf-8", "replace")
        lines = text.splitlines(keepends=True)
        return "".join(lines[-max_lines:])
    except OSError:
        return ""


@dataclass
class ExtractionBudget:
    """Track uncompressed archive output to stop zip bombs early."""

    max_total_bytes: int = 2 * 1024 * 1024 * 1024
    max_file_bytes: int = 512 * 1024 * 1024
    max_entries: int = 200_000
    max_ratio: int = 200
    entries: int = 0
    total_bytes: int = 0

    def permit(self, name: str, file_size: int, compress_size: int = 0) -> None:
        if file_size < 0 or file_size > self.max_file_bytes:
            raise LauncherError(
                "archive_too_large",
                "压缩包中的单个文件超过大小限制",
                {"entry": name, "size": file_size, "limit": self.max_file_bytes},
            )
        if compress_size > 0 and file_size > 1024 * 1024:
            if file_size // max(1, compress_size) > self.max_ratio:
                raise LauncherError(
                    "archive_suspicious_ratio",
                    "压缩包解压比例异常，已中止",
                    {"entry": name, "size": file_size, "compressed": compress_size},
                )
        if self.entries + 1 > self.max_entries:
            raise LauncherError("archive_too_many_entries", "压缩包条目数量超过限制", {"limit": self.max_entries})
        if self.total_bytes + file_size > self.max_total_bytes:
            raise LauncherError(
                "archive_too_large",
                "压缩包解压后的总大小超过限制",
                {"limit": self.max_total_bytes},
            )
        self.entries += 1

    def consume(self, name: str, count: int) -> None:
        self.total_bytes += max(0, int(count))
        if self.total_bytes > self.max_total_bytes:
            raise LauncherError(
                "archive_too_large",
                "压缩包解压后的总大小超过限制",
                {"entry": name, "limit": self.max_total_bytes},
            )


def system_memory_mb() -> int:
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return int(stat.ullTotalPhys // (1024 * 1024))
        if sys.platform == "darwin":
            return 8192
        pages = os.sysconf("SC_PAGE_SIZE")
        total = os.sysconf("SC_PHYS_PAGES")
        return int(pages * total // (1024 * 1024))
    except Exception:
        return 8192


def platform_tag() -> tuple[str, str]:
    if sys.platform.startswith("win"):
        os_name = "windows"
    elif sys.platform == "darwin":
        os_name = "osx"
    else:
        os_name = "linux"
    machine = os.environ.get("PROCESSOR_ARCHITECTURE", "").lower()
    if not machine:
        import platform as _platform
        machine = _platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        arch = "x64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    else:
        arch = "x86"
    return os_name, arch


@dataclass
class DownloadItem:
    url: str
    dest: Path
    size: int = 0
    sha1: str = ""
    sha256: str = ""
    optional: bool = False
    label: str = ""

    def to_job(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "dest": str(self.dest),
            "size": int(self.size or 0),
            "sha1": (self.sha1 or "").lower(),
            "sha256": (self.sha256 or "").lower(),
            "optional": bool(self.optional),
            "label": self.label,
        }
