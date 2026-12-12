from __future__ import annotations

import glob
import logging
import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Iterable

from .config import AppPaths, ConfigManager
from .events import EventSink
from .util import (
    LauncherError,
    DownloadItem,
    ExtractionBudget,
    http_get_json,
    is_relative_to,
    parse_java_major,
    parse_java_properties,
    platform_tag,
    run_capture,
)

log = logging.getLogger("nbss.java")

ADOPTIUM_ASSETS = (
    "https://api.adoptium.net/v3/assets/latest/{major}/hotspot"
    "?os=windows&architecture={arch}&image_type=jre&vendor=eclipse"
)


@dataclass
class JavaRuntime:
    path: str
    version: str
    major: int
    arch: str
    vendor: str
    source: str = "detected"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_arch(raw: str) -> str:
    raw = (raw or "").lower()
    if raw in ("amd64", "x86_64", "x64"):
        return "x64"
    if raw in ("aarch64", "arm64"):
        return "arm64"
    if raw in ("x86", "i386", "i686"):
        return "x86"
    return raw or "unknown"


def probe_java(java_exe: Path | str, source: str = "detected") -> JavaRuntime | None:
    path = Path(java_exe)
    if not path.is_file():
        return None
    code, out, err = run_capture([path, "-XshowSettings:properties", "-version"], timeout=12.0)
    if code == -2:
        return None
    text = (err or "") + "\n" + (out or "")
    props = parse_java_properties(text)
    version = props.get("java.version", "")
    if not version:
        match = re.search(r'version "([^"]+)"', text)
        version = match.group(1) if match else ""
    major = parse_java_major(version)
    if major <= 0 and code != 0:
        return None
    vendor = props.get("java.vendor", "") or "Unknown"
    arch = _normalize_arch(props.get("os.arch", ""))
    return JavaRuntime(str(path), version, major, arch, vendor, source)


def _registry_java_homes() -> list[Path]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    results: list[Path] = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\JavaSoft\JDK"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\JavaSoft\JRE"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\JavaSoft\Java Runtime Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Eclipse Adoptium\JDK"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Eclipse Adoptium\JRE"),
    ]
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                count = winreg.QueryInfoKey(key)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(key, idx)
                        with winreg.OpenKey(key, name) as child:
                            home, _ = winreg.QueryValueEx(child, "JavaHome")
                            if home:
                                results.append(Path(home))
                    except OSError:
                        continue
        except OSError:
            continue
    return results


def _glob_dirs(patterns: Iterable[str]) -> list[Path]:
    found: list[Path] = []
    for pattern in patterns:
        try:
            found.extend(Path(p) for p in glob.glob(os.path.expandvars(pattern), recursive=True))
        except OSError:
            continue
    return found


def candidate_java_paths(paths: AppPaths, config: ConfigManager) -> list[Path]:
    candidates: list[Path] = []

    def add(path_like: str | os.PathLike[str] | None) -> None:
        if not path_like:
            return
        p = Path(path_like)
        if p.is_dir():
            p = p / "bin" / "java.exe"
        if p.suffix.lower() != ".exe" and p.name.lower() != "java":
            p = p / "bin" / "java.exe"
        candidates.append(p)

    java_path = str(config.config.get("java_path") or "").strip()
    if java_path:
        add(java_path)
    add(os.environ.get("JAVA_HOME"))

    import shutil as _shutil
    which = _shutil.which("java")
    if which:
        add(which)

    for home in _registry_java_homes():
        add(home / "bin" / "java.exe")

    appdata = os.environ.get("APPDATA", "")
    localappdata = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    patterns = [
        str(paths.java_dir / "**" / "bin" / "java.exe"),
        str(Path(program_files) / "Eclipse Adoptium" / "*" / "bin" / "java.exe"),
        str(Path(program_files) / "Eclipse Foundation" / "*" / "bin" / "java.exe"),
        str(Path(program_files) / "Java" / "*" / "bin" / "java.exe"),
        str(Path(program_files) / "Microsoft" / "jdk*" / "bin" / "java.exe"),
        str(Path(program_files) / "Zulu" / "*" / "bin" / "java.exe"),
        str(Path(program_files) / "BellSoft" / "LibericaJDK*" / "bin" / "java.exe"),
        str(Path(program_files) / "Amazon Corretto" / "*" / "bin" / "java.exe"),
        str(Path(program_files_x86) / "Java" / "*" / "bin" / "java.exe"),
    ]
    if localappdata:
        patterns.extend(
            [
                str(Path(localappdata) / "Programs" / "Eclipse Adoptium" / "*" / "bin" / "java.exe"),
                str(Path(localappdata) / "Programs" / "Microsoft" / "jdk*" / "bin" / "java.exe"),
                str(Path(localappdata) / "Programs" / "Zulu" / "*" / "bin" / "java.exe"),
            ]
        )
    if appdata:
        patterns.append(str(Path(appdata) / ".minecraft" / "runtime" / "**" / "bin" / "java.exe"))
        patterns.append(str(Path(appdata) / ".minecraft" / "runtime" / "**" / "bin" / "javaw.exe"))
    for p in _glob_dirs(patterns):
        if p.name.lower() in ("java.exe", "javaw.exe"):
            candidates.append(p)

    deduped: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key not in seen:
            seen.add(key)
            deduped.append(p)
    return deduped


def discover_java(paths: AppPaths, config: ConfigManager, limit: int = 14) -> list[JavaRuntime]:
    runtimes: list[JavaRuntime] = []
    seen: set[str] = set()
    for candidate in candidate_java_paths(paths, config):
        if len(runtimes) >= limit:
            break
        try:
            key = str(candidate.resolve()).lower()
        except OSError:
            key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        runtime = probe_java(candidate, source="downloaded" if paths.java_dir in candidate.parents else "detected")
        if runtime:
            if runtime.major <= 0:
                continue
            runtimes.append(runtime)
    runtimes.sort(key=lambda r: (r.major, r.version), reverse=True)
    return runtimes


def pick_java(
    runtimes: list[JavaRuntime],
    required_major: int,
    config: ConfigManager,
) -> JavaRuntime:
    manual = str(config.config.get("java_path") or "").strip()
    if config.config.get("java_mode") == "manual" and manual:
        runtime = probe_java(manual, source="manual")
        if not runtime:
            raise LauncherError(
                "java_invalid",
                "手动指定的 Java 路径无效，请在设置中重新选择 java.exe",
                {"path": manual},
            )
        if runtime.major < required_major:
            raise LauncherError(
                "java_too_old",
                f"该版本需要 Java {required_major}，当前手动指定的 Java 是 {runtime.major}",
                {
                    "required_major": required_major,
                    "current_major": runtime.major,
                    "runtimes": [r.to_dict() for r in runtimes],
                    "auto_download_java": bool(config.config.get("auto_download_java")),
                },
            )
        return runtime

    suitable = [r for r in runtimes if r.major >= required_major]
    if suitable:
        return suitable[0]
    best = runtimes[0] if runtimes else None
    if best:
        raise LauncherError(
            "java_too_old",
            f"该版本需要 Java {required_major}，当前最高只有 Java {best.major}",
            {
                "required_major": required_major,
                "current_major": best.major,
                "runtimes": [r.to_dict() for r in runtimes],
                "auto_download_java": bool(config.config.get("auto_download_java")),
            },
        )
    raise LauncherError(
        "java_missing",
        f"未找到 Java {required_major} 运行时",
        {
            "required_major": required_major,
            "current_major": 0,
            "runtimes": [],
            "auto_download_java": bool(config.config.get("auto_download_java")),
        },
    )


def _safe_extract_zip(
    archive: Path,
    dest: Path,
    *,
    max_total_bytes: int = 2 * 1024 * 1024 * 1024,
    max_file_bytes: int = 512 * 1024 * 1024,
) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    budget = ExtractionBudget(
        max_total_bytes=max_total_bytes,
        max_file_bytes=max_file_bytes,
    )
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            target = (dest / info.filename).resolve()
            if not is_relative_to(target, root):
                raise LauncherError("bad_archive", "Java 压缩包包含非法路径", {"entry": info.filename})
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            budget.permit(info.filename, info.file_size, info.compress_size)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    budget.consume(info.filename, len(chunk))
                    out.write(chunk)


def _find_java_exe(root: Path) -> Path | None:
    direct = root / "bin" / "java.exe"
    if direct.is_file():
        return direct
    matches = list(root.glob("*/bin/java.exe"))
    if matches:
        return matches[0]
    matches = list(root.glob("**/bin/java.exe"))
    return matches[0] if matches else None


def install_java(
    major: int,
    paths: AppPaths,
    config: ConfigManager,
    events: EventSink,
    task_id: str,
    fetch_items: Callable[[list[DownloadItem], str, str], dict[str, Any]],
    cancel_check: Callable[[], bool] = lambda: False,
) -> JavaRuntime:
    major = int(major)
    if major < 8 or major > 99:
        raise LauncherError("bad_java_version", "请求的 Java 版本不合法", {"major": major})

    existing = [r for r in discover_java(paths, config) if r.major == major and paths.java_dir in Path(r.path).parents]
    if existing:
        events.toast(f"已找到 Java {major}，无需重复下载", "success")
        return existing[0]

    os_name, arch = platform_tag()
    api_arch = "x64" if arch == "x64" else ("aarch64" if arch == "arm64" else "x86")
    url = ADOPTIUM_ASSETS.format(major=major, arch=api_arch)
    events.progress(task_id, "java_lookup", f"正在查询 Temurin Java {major}…")
    payload = http_get_json(url, timeout=45.0)
    if not isinstance(payload, list) or not payload:
        raise LauncherError("java_asset_missing", f"Adoptium 未提供 Windows {api_arch} 的 Java {major} JRE", {"url": url})
    chosen = None
    for item in payload:
        package = ((item or {}).get("binary") or {}).get("package") or {}
        if package.get("link") and package.get("checksum"):
            chosen = item
            break
    if not chosen:
        raise LauncherError("java_asset_missing", "Adoptium 返回的数据缺少下载信息", {"url": url})

    package = chosen["binary"]["package"]
    name: str = package.get("name") or f"temurin-{major}-jre.zip"
    size = int(package.get("size") or 0)
    sha256 = str(package.get("checksum") or "").lower()
    link = str(package.get("link"))
    safe_name = re.sub(r"[^A-Za-z0-9._+-]", "_", name)
    zip_path = paths.cache_dir / "java" / safe_name
    target = paths.java_dir / safe_name.removesuffix(".zip")
    target.parent.mkdir(parents=True, exist_ok=True)

    events.progress(
        task_id,
        "java_download",
        f"正在下载 Temurin Java {major} JRE（{round(size / 1024 / 1024)} MB）…",
        bytes_total=size,
    )
    fetch_items(
        [
            DownloadItem(
                url=link,
                dest=zip_path,
                size=size,
                sha256=sha256,
                label=f"Temurin Java {major}",
            )
        ],
        "java_download",
        f"正在下载 Java {major}",
    )
    if cancel_check():
        raise LauncherError("cancelled", "已取消 Java 下载")

    events.progress(task_id, "java_extract", "正在解压 Java 运行时…")
    temp_dir = Path(tempfile.mkdtemp(prefix=".java-", dir=str(paths.java_dir)))
    try:
        _safe_extract_zip(zip_path, temp_dir)
        found = _find_java_exe(temp_dir)
        if not found:
            raise LauncherError("java_extract_failed", "解压后的 Java 运行时中未找到 java.exe")
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        source_root = found.parent.parent
        if source_root.resolve() == temp_dir.resolve():
            # The archive has no top-level container: rename the temp dir itself.
            temp_dir.rename(target)
        else:
            shutil.move(str(source_root), str(target))
            # remove leftover container dirs (normally empty)
            for leftover in temp_dir.iterdir():
                if leftover.is_dir():
                    shutil.rmtree(leftover, ignore_errors=True)
                else:
                    leftover.unlink(missing_ok=True)
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)

    java_exe = target / "bin" / "java.exe"
    runtime = probe_java(java_exe, source="downloaded")
    if not runtime:
        raise LauncherError("java_extract_failed", "下载的 Java 无法运行，文件可能已损坏", {"path": str(java_exe)})
    try:
        zip_path.unlink(missing_ok=True)
    except OSError:
        pass
    events.toast(f"Java {runtime.major} 已就绪", "success", "Java 运行时")
    return runtime
