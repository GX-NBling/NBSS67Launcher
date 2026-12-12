"""Mod loader support: Fabric, Forge and NeoForge.

Fabric is installed directly from the official meta API.  Forge and NeoForge
use their official installers, which perform the binary patching and processor
steps; the installers are run headless with the selected Java runtime.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Callable

from .config import AppPaths, ConfigManager
from .events import EventSink
from .java import JavaRuntime
from .mojang import MojangService
from .util import (
    CREATE_NO_WINDOW,
    DownloadItem,
    LauncherError,
    atomic_write_json,
    http_get_bytes,
    http_get_json,
    now_iso,
    read_json,
    sha1_file,
    sha256_file,
)

log = logging.getLogger("nbss.loaders")

SUPPORTED_LOADERS = ("fabric", "forge", "neoforge")
LOADER_LABELS = {"fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge"}

FABRIC_META = "https://meta.fabricmc.net/v2"
FORGE_MAVEN = "https://maven.minecraftforge.net"
FORGE_METADATA = FORGE_MAVEN + "/net/minecraftforge/forge/maven-metadata.xml"
NEOFORGE_MAVEN = "https://maven.neoforged.net/releases"
BMCLAPI = "https://bmclapi2.bangbang93.com"
BMCLAPI_MAVEN = BMCLAPI + "/maven/"
NEOFORGE_METADATA = NEOFORGE_MAVEN + "/net/neoforged/neoforge/maven-metadata.xml"
NEOFORGE_MIRROR_METADATA = BMCLAPI_MAVEN + "net/neoforged/neoforge/maven-metadata.xml"

VERSION_CACHE_TTL = 600
_versions_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_cache_lock = threading.Lock()

ID_RE = re.compile(r"^[A-Za-z0-9._+-]{1,96}$")
MC_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
SHA1_RE = re.compile(r"^[0-9a-fA-F]{40}$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _now() -> float:
    return time.time()


def _version_key(text: str) -> tuple:
    parts: list[Any] = []
    for token in re.split(r"([0-9]+)", text):
        if token.isdigit():
            parts.append((0, int(token)))
        elif token:
            parts.append((1, token.lower()))
    return tuple(parts)


def _sort_desc(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda item: _version_key(str(item.get("version") or "")), reverse=True)


def _require_mc(mc_version: str) -> str:
    mc_version = (mc_version or "").strip()
    if not MC_RE.match(mc_version):
        raise LauncherError("bad_version", "Minecraft 版本 ID 不合法", {"id": mc_version})
    return mc_version


def _require_loader(loader: str) -> str:
    loader = (loader or "").strip().lower()
    if loader not in SUPPORTED_LOADERS:
        raise LauncherError("bad_loader", "不支持的模组加载器", {"loader": loader})
    return loader


def detect_loader(version_id: str, version_json: dict[str, Any] | None = None) -> str:
    version_json = version_json or {}
    explicit = str(version_json.get("nbss_loader") or "")
    if explicit in SUPPORTED_LOADERS:
        return explicit
    source = (version_id or "").lower()
    main = str(version_json.get("mainClass") or "").lower()
    if source.startswith("fabric-loader-") or "fabric" in main:
        return "fabric"
    if source.startswith("quilt-loader-") or "quilt" in main:
        return "quilt"
    if source.startswith("neoforge-") or "neoforge" in main:
        return "neoforge"
    if "-forge-" in source or source.startswith("forge-") or "minecraftforge" in main:
        return "forge"
    return ""


def _neo_prefix(mc_version: str) -> str:
    parts = mc_version.split(".")
    if parts and parts[0] == "1" and len(parts) >= 3:
        return f"{parts[1]}.{parts[2]}."
    if len(parts) >= 2:
        return f"{parts[0]}.{parts[1]}."
    return mc_version + "."


def _fabric_versions(mc_version: str) -> dict[str, Any]:
    url = f"{FABRIC_META}/versions/loader/{mc_version}"
    raw = http_get_json(url, timeout=45.0)
    if not isinstance(raw, list):
        raise LauncherError("loader_meta_invalid", "Fabric 加载器列表格式不正确")
    rows: list[dict[str, Any]] = []
    recommended = ""
    for item in raw:
        if not isinstance(item, dict):
            continue
        loader = item.get("loader") or {}
        version = str(loader.get("version") or "")
        if not version or not ID_RE.match(version):
            continue
        stable = bool(loader.get("stable"))
        rows.append(
            {
                "version": version,
                "stable": stable,
                "label": version,
                "intermediary": (item.get("intermediary") or {}).get("version", ""),
            }
        )
        if stable and not recommended:
            recommended = version
    if not recommended and rows:
        recommended = rows[0]["version"]
    for row in rows:
        row["recommended"] = row["version"] == recommended
    return {"versions": rows, "recommended": recommended, "source": "network"}


def _forge_versions(mc_version: str) -> dict[str, Any]:
    raw = http_get_bytes(FORGE_METADATA, timeout=60.0)
    text = raw.decode("utf-8", "replace")
    prefix = mc_version + "-"
    rows: list[dict[str, Any]] = []
    for match in re.finditer(r"<version>\s*([^<]+?)\s*</version>", text):
        full = match.group(1).strip()
        if not full.startswith(prefix):
            continue
        forge = full[len(prefix):]
        if not forge or not ID_RE.match(full):
            continue
        rows.append(
            {
                "version": forge,
                "full": full,
                "stable": not bool(re.search(r"-(beta|pre|rc)", forge, re.I)),
                "label": forge,
            }
        )
    rows = _sort_desc(rows)
    recommended = rows[0]["version"] if rows else ""
    for row in rows:
        row["recommended"] = row["version"] == recommended
    return {"versions": rows, "recommended": recommended, "source": "network"}


def _neoforge_versions(mc_version: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    source = "network"
    # BMCLAPI is a reliable official mirror for NeoForge metadata on networks
    # where maven.neoforged.net is unreachable.
    try:
        raw = http_get_json(f"{BMCLAPI}/neoforge/list/{mc_version}", timeout=45.0)
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                version = str(item.get("version") or "")
                if not version or not ID_RE.match(version):
                    continue
                rows.append(
                    {
                        "version": version,
                        "full": str(item.get("rawVersion") or f"neoforge-{version}"),
                        "stable": not bool(re.search(r"-(beta|alpha|pre|rc)", version, re.I)),
                        "label": version,
                    }
                )
            source = "bmclapi"
    except LauncherError:
        rows = []
    if not rows:
        text = ""
        for url in (NEOFORGE_METADATA, NEOFORGE_MIRROR_METADATA):
            try:
                text = http_get_bytes(url, timeout=45.0).decode("utf-8", "replace")
                source = "network" if "neoforged.net" in url else "bmclapi"
                break
            except LauncherError:
                continue
        prefix = _neo_prefix(mc_version)
        for match in re.finditer(r"<version>\s*([^<]+?)\s*</version>", text):
            version = match.group(1).strip()
            if not version.startswith(prefix) or not ID_RE.match(version):
                continue
            rows.append(
                {
                    "version": version,
                    "full": f"neoforge-{version}",
                    "stable": not bool(re.search(r"-(beta|alpha|pre|rc)", version, re.I)),
                    "label": version,
                }
            )
    rows = _sort_desc(rows)
    recommended = rows[0]["version"] if rows else ""
    for row in rows:
        row["recommended"] = row["version"] == recommended
    return {"versions": rows, "recommended": recommended, "source": source}


def list_loader_versions(mc_version: str, loader: str, force: bool = False) -> dict[str, Any]:
    mc_version = _require_mc(mc_version)
    loader = _require_loader(loader)
    key = (loader, mc_version)
    with _cache_lock:
        cached = _versions_cache.get(key)
        if cached and not force and _now() - cached[0] < VERSION_CACHE_TTL:
            return dict(cached[1])
    if loader == "fabric":
        data = _fabric_versions(mc_version)
    elif loader == "forge":
        data = _forge_versions(mc_version)
    else:
        data = _neoforge_versions(mc_version)
    payload = {
        "loader": loader,
        "loaderLabel": LOADER_LABELS[loader],
        "minecraft": mc_version,
        **data,
        "fetchedAt": now_iso(),
    }
    with _cache_lock:
        _versions_cache[key] = (_now(), payload)
    return dict(payload)


class LoaderService:
    def __init__(self, paths: AppPaths, config: ConfigManager, events: EventSink, mojang: MojangService):
        self.paths = paths
        self.config = config
        self.events = events
        self.mojang = mojang
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def _set_proc(self, proc: subprocess.Popen[bytes] | None) -> None:
        with self._lock:
            self._proc = proc

    def cancel(self) -> None:
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            self._terminate_tree(proc)

    def versions(self, mc_version: str, loader: str, force: bool = False) -> dict[str, Any]:
        return list_loader_versions(mc_version, loader, force=force)

    # ------------------------------------------------------------------ fabric
    def _fabric_profile(self, mc_version: str, loader_version: str) -> dict[str, Any]:
        if not ID_RE.match(loader_version):
            raise LauncherError("bad_loader_version", "Fabric 加载器版本不合法", {"version": loader_version})
        url = f"{FABRIC_META}/versions/loader/{mc_version}/{loader_version}/profile/json"
        profile = http_get_json(url, timeout=60.0)
        if not isinstance(profile, dict) or not profile.get("id") or not profile.get("inheritsFrom"):
            raise LauncherError("loader_meta_invalid", "Fabric 加载器配置不完整")
        profile["nbss_loader"] = "fabric"
        profile["nbss_loader_version"] = loader_version
        return profile

    def _install_fabric(
        self,
        mc_version: str,
        loader_version: str,
        task_id: str,
        fetch_items: Callable[..., dict[str, Any]],
        cancel_check: Callable[[], bool],
    ) -> dict[str, Any]:
        self.events.progress(task_id, "loader", f"正在获取 Fabric {loader_version} 配置…")
        profile = self._fabric_profile(mc_version, loader_version)
        version_id = str(profile["id"])
        if not ID_RE.match(version_id):
            raise LauncherError("bad_loader_version", "Fabric 版本 ID 不合法", {"id": version_id})
        version_dir = self.paths.versions_dir / version_id
        version_dir.mkdir(parents=True, exist_ok=True)
        self.mojang.save_local_version_json(version_id, profile)

        plan = self.mojang.library_plan(profile)
        downloads = list(plan.downloads)
        self._enrich_downloads(downloads)
        if downloads:
            fetch_items(downloads, "loader", f"正在下载 Fabric {loader_version} 库文件")
        missing = [str(path) for path in plan.classpath if not path.is_file()]
        if missing:
            raise LauncherError(
                "loader_incomplete",
                "Fabric 库文件下载不完整",
                {"missing": missing[:20], "count": len(missing)},
            )
        marker = {
            "id": version_id,
            "loader": "fabric",
            "loaderVersion": loader_version,
            "minecraft": mc_version,
            "installedAt": now_iso(),
            "method": "meta",
        }
        atomic_write_json(self.mojang.marker_path(version_id), marker)
        self.events.progress(task_id, "done", f"Fabric {loader_version} 安装完成", done=1, total=1)
        return {
            "version": version_id,
            "loader": "fabric",
            "loaderVersion": loader_version,
            "minecraft": mc_version,
            "installed": True,
        }

    def _enrich_downloads(self, downloads: list[DownloadItem]) -> None:
        for item in downloads:
            if item.sha1 or item.sha256 or not item.url:
                continue
            try:
                raw = http_get_bytes(item.url.rstrip("/") + ".sha1", timeout=15.0)
                text = raw.decode("ascii", "ignore").strip().split()[0]
                if re.fullmatch(r"[0-9a-fA-F]{40}", text):
                    item.sha1 = text.lower()
            except LauncherError:
                pass

    # ------------------------------------------------------------------ forge / neoforge
    def _installer_urls(self, loader: str, mc_version: str, loader_version: str) -> tuple[list[str], str]:
        if loader == "forge":
            full = f"{mc_version}-{loader_version}"
            path = f"net/minecraftforge/forge/{full}/forge-{full}-installer.jar"
            return [
                f"{FORGE_MAVEN}/{path}",
                f"{BMCLAPI_MAVEN}{path}",
            ], f"{mc_version}-forge-{loader_version}"
        path = f"net/neoforged/neoforge/{loader_version}/neoforge-{loader_version}-installer.jar"
        return [
            f"{BMCLAPI_MAVEN}{path}",
            f"{NEOFORGE_MAVEN}/{path}",
        ], f"neoforge-{loader_version}"

    @staticmethod
    def _remote_hash(base_url: str) -> tuple[str, str]:
        """Fetch a strict .sha256/.sha1 sidecar from the installer directory."""
        for suffix, kind, pattern in (
            (".sha256", "sha256", SHA256_RE),
            (".sha1", "sha1", SHA1_RE),
        ):
            try:
                raw = http_get_bytes(base_url + suffix, timeout=20.0, max_bytes=4096)
            except LauncherError:
                continue
            text = raw.decode("ascii", "ignore").strip()
            token = text.split()[0] if text else ""
            if pattern.fullmatch(token):
                return kind, token.lower()
        return "", ""

    @staticmethod
    def _verify_installer_hash(path: Path, kind: str, expected: str) -> bool:
        try:
            actual = sha256_file(path) if kind == "sha256" else sha1_file(path)
        except OSError:
            return False
        return actual.lower() == expected.lower()

    def _download_installer(
        self,
        loader: str,
        mc_version: str,
        loader_version: str,
        task_id: str,
        fetch_items: Callable[..., dict[str, Any]],
        cancel_check: Callable[[], bool],
    ) -> tuple[Path, str, bool]:
        urls, expected_id = self._installer_urls(loader, mc_version, loader_version)
        target = self.paths.cache_dir / "installers" / f"{loader}-{loader_version}-installer.jar"
        target.parent.mkdir(parents=True, exist_ok=True)
        errors: list[str] = []
        unverified = False
        for url in urls:
            if cancel_check():
                raise LauncherError("cancelled", "操作已取消")
            kind, digest = self._remote_hash(url)
            if not digest:
                unverified = True
                errors.append(f"{url}: 没有可用的 .sha1/.sha256 校验文件")
                continue
            if target.is_file() and self._verify_installer_hash(target, kind, digest):
                return target, expected_id, url.startswith(BMCLAPI)
            target.unlink(missing_ok=True)
            self.events.progress(task_id, "loader", f"正在下载并校验 {LOADER_LABELS[loader]} 安装器…")
            try:
                fetch_items(
                    [
                        DownloadItem(
                            url=url,
                            dest=target,
                            size=0,
                            sha1=digest if kind == "sha1" else "",
                            sha256=digest if kind == "sha256" else "",
                            label=f"{loader} installer",
                        )
                    ],
                    "loader",
                    f"正在下载 {LOADER_LABELS[loader]} 安装器",
                )
            except LauncherError as exc:
                errors.append(f"{url}: {exc.message}")
                target.unlink(missing_ok=True)
                continue
            if not target.is_file() or not self._verify_installer_hash(target, kind, digest):
                errors.append(f"{url}: 安装器哈希校验失败")
                target.unlink(missing_ok=True)
                continue
            return target, expected_id, url.startswith(BMCLAPI)
        if unverified and len(errors) == len(urls):
            raise LauncherError(
                "installer_unverified",
                f"无法获取 {LOADER_LABELS[loader]} 安装器的校验值，出于安全考虑已拒绝执行",
                {"errors": errors[:4]},
            )
        raise LauncherError(
            "installer_download_failed",
            f"无法下载或校验 {LOADER_LABELS[loader]} 安装器，请检查网络",
            {"errors": errors[:4]},
        )

    def _read_installer_id(self, installer: Path) -> str:
        try:
            with zipfile.ZipFile(installer, "r") as archive:
                raw = archive.read("version.json")
            payload = json.loads(raw.decode("utf-8"))
            version_id = str(payload.get("id") or "")
            if ID_RE.match(version_id):
                return version_id
        except (OSError, KeyError, zipfile.BadZipFile, json.JSONDecodeError):
            pass
        return ""

    # ------------------------------------------------------------------ neoforge
    @staticmethod
    def _installer_mirror_url(url: str) -> str:
        """Route NeoForge/Forge maven URLs through BMCLAPI when needed."""
        prefixes = (
            "https://maven.neoforged.net/releases/",
            "https://maven.minecraftforge.net/",
            "https://maven.creeperhost.net/",
            "https://repo1.maven.org/maven2/",
        )
        for prefix in prefixes:
            if url.startswith(prefix):
                return BMCLAPI_MAVEN + url[len(prefix):]
        return url

    def _neoforge_offline_downloads(self, installer: Path) -> list[DownloadItem]:
        """Collect every library the NeoForge installer needs.

        The NeoForge installer ignores --mirror for its profile libraries, and
        maven.neoforged.net is unreachable on some networks.  Pre-fetching the
        files through BMCLAPI lets the installer run with --offline.
        """
        from .mojang import maven_relative_path

        try:
            with zipfile.ZipFile(installer, "r") as archive:
                profile = json.loads(archive.read("install_profile.json").decode("utf-8"))
                version = json.loads(archive.read("version.json").decode("utf-8"))
        except (OSError, KeyError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
            raise LauncherError(
                "loader_meta_invalid", "NeoForge 安装器内容不完整", {"error": str(exc)}
            ) from exc
        items: list[DownloadItem] = []
        seen: set[str] = set()
        for document in (profile, version):
            for library in document.get("libraries") or []:
                if not isinstance(library, dict):
                    continue
                artifact = (library.get("downloads") or {}).get("artifact") or {}
                name = str(library.get("name") or "")
                relative = str(artifact.get("path") or maven_relative_path(name)).strip()
                if not relative:
                    continue
                try:
                    dest = self.mojang.artifact_dest(relative)
                except LauncherError:
                    # Absolute, UNC, drive-letter and ../ paths are rejected by
                    # the same containment check used for Mojang libraries.
                    log.warning("skipping unsafe NeoForge library path: %s", relative)
                    continue
                key = str(dest).lower()
                if key in seen:
                    continue
                sha1 = str(artifact.get("sha1") or "").lower()
                if dest.is_file() and dest.stat().st_size > 0:
                    try:
                        if not sha1 or sha1_file(dest).lower() == sha1:
                            seen.add(key)
                            continue
                    except OSError:
                        pass
                url = str(artifact.get("url") or "")
                if not url:
                    continue
                seen.add(key)
                items.append(
                    DownloadItem(
                        url=self._installer_mirror_url(url),
                        dest=dest,
                        size=int(artifact.get("size") or 0),
                        sha1=sha1,
                        label=name or relative,
                    )
                )
        return items

    def _terminate_tree(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                    timeout=15,
                )
            else:
                proc.terminate()
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass

    def _run_installer(
        self,
        installer: Path,
        java: JavaRuntime,
        use_mirror: bool,
        task_id: str,
        cancel_check: Callable[[], bool],
        offline: bool = False,
    ) -> None:
        mirror = BMCLAPI_MAVEN if use_mirror else ""
        cmd = [
            str(java.path),
            "-Dfile.encoding=UTF-8",
            "-Dstdout.encoding=UTF-8",
            "-Dstderr.encoding=UTF-8",
            "-Djava.awt.headless=true",
            "-jar",
            str(installer),
            "--installClient",
            str(self.paths.game_dir),
        ]
        if mirror:
            cmd.extend(["--mirror", mirror])
        if offline:
            cmd.append("--offline")
        profiles = self.paths.game_dir / "launcher_profiles.json"
        if not profiles.is_file():
            atomic_write_json(profiles, {"profiles": {}, "settings": {}, "version": 3})
        log_path = self.paths.logs_dir / f"loader-{int(time.time())}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.events.log("loader", f"🧵 正在运行 {installer.name}（Java {java.major}）")
        with self._lock:
            if cancel_check():
                raise LauncherError("cancelled", "操作已取消")
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.paths.game_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=CREATE_NO_WINDOW,
            )
            self._proc = proc
        tail: list[str] = []
        lines: queue.Queue[bytes | None] = queue.Queue()

        def pump_output() -> None:
            try:
                assert proc.stdout is not None
                for raw_line in iter(proc.stdout.readline, b""):
                    lines.put(raw_line)
            except (OSError, ValueError):
                pass
            finally:
                lines.put(None)

        pump = threading.Thread(target=pump_output, name="installer-output", daemon=True)
        pump.start()
        code = -1
        try:
            with log_path.open("a", encoding="utf-8", errors="replace", newline="\n") as fh:
                while True:
                    if cancel_check():
                        self._terminate_tree(proc)
                        raise LauncherError("cancelled", "操作已取消")
                    try:
                        line_raw = lines.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    if line_raw is None:
                        break
                    line = line_raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    fh.write(line + "\n")
                    fh.flush()
                    tail.append(line)
                    if len(tail) > 200:
                        del tail[:100]
                    if any(token in line.lower() for token in ("download", "install", "extract", "error", "warning", "processing")):
                        self.events.log("loader", line[:500])
            deadline = time.time() + 60
            while proc.poll() is None:
                if cancel_check():
                    self._terminate_tree(proc)
                    raise LauncherError("cancelled", "操作已取消")
                if time.time() > deadline:
                    self._terminate_tree(proc)
                    raise subprocess.TimeoutExpired(cmd, 60)
                time.sleep(0.1)
            code = proc.returncode if proc.returncode is not None else -1
        except subprocess.TimeoutExpired:
            self._terminate_tree(proc)
            code = -1
        finally:
            self._set_proc(None)
        if cancel_check():
            raise LauncherError("cancelled", "操作已取消")
        if code != 0:
            raise LauncherError(
                "loader_installer_failed",
                f"{installer.name} 安装失败（代码 {code}）",
                {"log": str(log_path), "tail": "\n".join(tail[-30:])},
            )

    def _install_installer(
        self,
        loader: str,
        mc_version: str,
        loader_version: str,
        java: JavaRuntime,
        task_id: str,
        fetch_items: Callable[..., dict[str, Any]],
        cancel_check: Callable[[], bool],
    ) -> dict[str, Any]:
        installer, expected_id, use_mirror = self._download_installer(
            loader, mc_version, loader_version, task_id, fetch_items, cancel_check
        )
        detected_id = self._read_installer_id(installer)
        if detected_id and detected_id != expected_id:
            raise LauncherError(
                "installer_mismatch",
                f"安装器版本与请求的 {LOADER_LABELS[loader]} 不一致，已拒绝执行",
                {"expected": expected_id, "detected": detected_id},
            )
        version_id = detected_id or expected_id
        if not ID_RE.match(version_id):
            raise LauncherError("bad_loader_version", "安装器版本 ID 不合法", {"id": version_id})
        offline = False
        if loader == "neoforge":
            # maven.neoforged.net is unreachable on some networks, and the
            # installer ignores --mirror for profile libraries.  Fetch every
            # dependency through BMCLAPI first, then let the installer run
            # strictly offline against the local cache.
            prefetch = self._neoforge_offline_downloads(installer)
            if prefetch:
                self.events.progress(
                    task_id,
                    "loader",
                    f"正在下载 NeoForge 依赖库（{len(prefetch)} 个文件）…",
                )
                fetch_items(prefetch, "loader", f"正在下载 NeoForge 依赖库（{len(prefetch)} 个文件）")
            offline = True
        self.events.progress(task_id, "loader", f"正在安装 {LOADER_LABELS[loader]} {loader_version}…")
        self._run_installer(installer, java, use_mirror, task_id, cancel_check, offline=offline)
        version_json_path = self.mojang.local_version_json(version_id)
        raw = read_json(version_json_path, None)
        if not isinstance(raw, dict):
            # Some installer versions use a slightly different folder name.
            candidates = []
            if self.paths.versions_dir.is_dir():
                for child in self.paths.versions_dir.iterdir():
                    if child.is_dir() and (child.name.startswith(f"{mc_version}-forge-") or child.name.startswith("neoforge-")):
                        candidate = child / f"{child.name}.json"
                        payload = read_json(candidate, None)
                        if isinstance(payload, dict) and payload.get("inheritsFrom") == mc_version:
                            candidates.append((child.name, payload))
            if candidates:
                version_id, raw = candidates[0]
                version_json_path = self.mojang.local_version_json(version_id)
        if not isinstance(raw, dict):
            raise LauncherError(
                "loader_install_incomplete",
                f"{LOADER_LABELS[loader]} 安装器没有生成版本配置",
                {"expected": str(version_json_path)},
            )
        raw["nbss_loader"] = loader
        raw["nbss_loader_version"] = loader_version
        atomic_write_json(version_json_path, raw)
        marker = {
            "id": version_id,
            "loader": loader,
            "loaderVersion": loader_version,
            "minecraft": mc_version,
            "installedAt": now_iso(),
            "method": "installer",
        }
        atomic_write_json(self.mojang.marker_path(version_id), marker)
        resolved = self.mojang.resolve_version_json(version_id, None)
        plan = self.mojang.library_plan(resolved)
        missing = [str(path) for path in plan.classpath if not path.is_file()]
        if missing:
            raise LauncherError(
                "loader_incomplete",
                f"{LOADER_LABELS[loader]} 库文件不完整",
                {"missing": missing[:20], "count": len(missing)},
            )
        self.events.progress(task_id, "done", f"{LOADER_LABELS[loader]} {loader_version} 安装完成", done=1, total=1)
        return {
            "version": version_id,
            "loader": loader,
            "loaderVersion": loader_version,
            "minecraft": mc_version,
            "installed": True,
        }

    def install(
        self,
        mc_version: str,
        loader: str,
        loader_version: str,
        java: JavaRuntime,
        task_id: str,
        fetch_items: Callable[..., dict[str, Any]],
        cancel_check: Callable[[], bool],
    ) -> dict[str, Any]:
        mc_version = _require_mc(mc_version)
        loader = _require_loader(loader)
        loader_version = (loader_version or "").strip()
        if not loader_version:
            data = list_loader_versions(mc_version, loader)
            loader_version = str(data.get("recommended") or "")
            if not loader_version and data.get("versions"):
                loader_version = str(data["versions"][0]["version"])
        if not loader_version or not ID_RE.match(loader_version):
            raise LauncherError("bad_loader_version", "加载器版本不合法", {"version": loader_version})
        if loader == "fabric":
            return self._install_fabric(mc_version, loader_version, task_id, fetch_items, cancel_check)
        return self._install_installer(
            loader, mc_version, loader_version, java, task_id, fetch_items, cancel_check
        )
