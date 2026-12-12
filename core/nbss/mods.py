"""Online mod browsing / installation backed by the Modrinth API."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from .config import AppPaths, ConfigManager
from .events import EventSink
from .util import (
    DownloadItem,
    LauncherError,
    atomic_write_json,
    http_get_json,
    now_iso,
    read_json,
)

log = logging.getLogger("nbss.mods")

MODRINTH_API = "https://api.modrinth.com/v2"
USER_AGENT_NOTE = "NBSS67Launcher/0.1 (local launcher)"
INDEX_NAME = ".nbss-mods.json"
LOADER_TAGS = {"fabric": "fabric", "forge": "forge", "neoforge": "neoforge", "quilt": "quilt"}
PROJECT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
FILENAME_RE = re.compile(r"^[^<>:\"/\\|?*\x00-\x1f]{1,180}$")

SEARCH_CACHE_TTL = 240
VERSION_CACHE_TTL = 240
_search_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}
_version_cache: dict[tuple, tuple[float, list[dict[str, Any]]]] = {}
_cache_lock = threading.Lock()


def _now() -> float:
    return time.time()


def _clean_text(value: Any, limit: int = 2000) -> str:
    return str(value or "").strip()[:limit]


def _safe_filename(name: str) -> str:
    raw = Path(str(name or "")).name
    raw = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw).strip(" .")
    if not raw:
        raise LauncherError("bad_mod_file", "模组文件名不合法")
    if not raw.lower().endswith(".jar"):
        raw += ".jar"
    if len(raw) > 180:
        stem = raw[:-4][:172]
        raw = stem + ".jar"
    return raw


def _safe_relative(filename: str) -> str:
    name = str(filename or "").strip()
    if not name or Path(name).name != name or "/" in name or "\\" in name or name in (".", ".."):
        raise LauncherError("bad_mod_file", "模组文件名不合法", {"file": filename})
    if not (name.lower().endswith(".jar") or name.lower().endswith(".jar.disabled")):
        raise LauncherError("bad_mod_file", "只能操作 .jar 模组文件", {"file": filename})
    if not FILENAME_RE.match(name):
        raise LauncherError("bad_mod_file", "模组文件名包含非法字符", {"file": filename})
    return name


class ModrinthService:
    def __init__(self, paths: AppPaths, config: ConfigManager, events: EventSink):
        self.paths = paths
        self.config = config
        self.events = events
        # Serialize index read-modify-write and the matching file operations.
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ api
    def _get(self, url: str, timeout: float = 45.0) -> Any:
        return http_get_json(url, timeout=timeout)

    def search(
        self,
        query: str = "",
        mc_version: str = "",
        loader: str = "",
        offset: int = 0,
        limit: int = 20,
        sort: str = "relevance",
    ) -> dict[str, Any]:
        query = _clean_text(query, 80)
        mc_version = _clean_text(mc_version, 32)
        loader = _clean_text(loader, 24).lower()
        offset = max(0, min(int(offset or 0), 2000))
        limit = max(1, min(int(limit or 20), 30))
        allowed_sort = {"relevance", "downloads", "follows", "newest", "updated"}
        index = sort if sort in allowed_sort else "relevance"
        facets: list[list[str]] = [["project_type:mod"]]
        if mc_version:
            facets.append([f"versions:{mc_version}"])
        if loader in LOADER_TAGS:
            facets.append([f"categories:{LOADER_TAGS[loader]}"])
        key = (query, mc_version, loader, index, offset, limit)
        with _cache_lock:
            cached = _search_cache.get(key)
            if cached and _now() - cached[0] < SEARCH_CACHE_TTL:
                return dict(cached[1])
        params = {
            "query": query,
            "offset": offset,
            "limit": limit,
            "index": index,
            "facets": json.dumps(facets, separators=(",", ":")),
        }
        url = f"{MODRINTH_API}/search?{urllib.parse.urlencode(params)}"
        raw = self._get(url)
        if not isinstance(raw, dict):
            raise LauncherError("modrinth_invalid", "Modrinth 搜索返回格式不正确")
        hits: list[dict[str, Any]] = []
        for item in raw.get("hits") or []:
            if not isinstance(item, dict):
                continue
            hits.append(
                {
                    "projectId": _clean_text(item.get("project_id"), 64),
                    "slug": _clean_text(item.get("slug"), 96),
                    "title": _clean_text(item.get("title"), 120),
                    "description": _clean_text(item.get("description"), 600),
                    "author": _clean_text(item.get("author"), 80),
                    "downloads": int(item.get("downloads") or 0),
                    "follows": int(item.get("follows") or 0),
                    "iconUrl": _clean_text(item.get("icon_url"), 500),
                    "categories": [str(c) for c in (item.get("categories") or [])][:12],
                    "versions": [str(v) for v in (item.get("versions") or [])][-6:],
                    "latestVersion": _clean_text(item.get("latest_version"), 64),
                    "license": _clean_text(item.get("license"), 40),
                    "clientSide": _clean_text(item.get("client_side"), 20),
                }
            )
        payload = {
            "hits": hits,
            "total": int(raw.get("total_hits") or 0),
            "offset": int(raw.get("offset") or offset),
            "limit": int(raw.get("limit") or limit),
            "query": query,
            "minecraft": mc_version,
            "loader": loader,
        }
        with _cache_lock:
            _search_cache[key] = (_now(), payload)
        return dict(payload)

    def _project_versions(self, project_id: str, mc_version: str, loader: str) -> list[dict[str, Any]]:
        project_id = _clean_text(project_id, 64)
        if not PROJECT_RE.match(project_id):
            raise LauncherError("bad_project", "模组项目 ID 不合法", {"project": project_id})
        key = (project_id, mc_version, loader)
        with _cache_lock:
            cached = _version_cache.get(key)
            if cached and _now() - cached[0] < VERSION_CACHE_TTL:
                return cached[1]
        params = {
            "game_versions": json.dumps([mc_version] if mc_version else [], separators=(",", ":")),
            "loaders": json.dumps([loader] if loader else [], separators=(",", ":")),
        }
        url = f"{MODRINTH_API}/project/{urllib.parse.quote(project_id)}/version?{urllib.parse.urlencode(params)}"
        raw = self._get(url)
        if not isinstance(raw, list):
            raise LauncherError("modrinth_invalid", "Modrinth 版本列表格式不正确")
        versions = [item for item in raw if isinstance(item, dict)]
        with _cache_lock:
            _version_cache[key] = (_now(), versions)
        return versions

    def _version_by_id(self, version_id: str) -> dict[str, Any] | None:
        version_id = _clean_text(version_id, 64)
        if not re.match(r"^[A-Za-z0-9._-]{1,64}$", version_id):
            return None
        try:
            raw = self._get(f"{MODRINTH_API}/version/{urllib.parse.quote(version_id)}")
            return raw if isinstance(raw, dict) else None
        except LauncherError:
            return None

    @staticmethod
    def _primary_file(version: dict[str, Any]) -> dict[str, Any] | None:
        files = [f for f in (version.get("files") or []) if isinstance(f, dict)]
        jars = [f for f in files if str(f.get("filename") or "").lower().endswith(".jar")]
        primary = next((f for f in jars if f.get("primary")), None)
        return primary or (jars[0] if jars else None)

    def _package(self, version: dict[str, Any], project_id: str = "") -> dict[str, Any] | None:
        file = self._primary_file(version)
        if not file:
            return None
        filename = _safe_filename(str(file.get("filename") or ""))
        hashes = file.get("hashes") or {}
        url = str(file.get("url") or "")
        if not url.startswith(("https://", "http://")):
            return None
        project = project_id or str(version.get("project_id") or "")
        return {
            "projectId": project,
            "versionId": str(version.get("id") or ""),
            "title": _clean_text(version.get("name") or project, 120),
            "versionNumber": _clean_text(version.get("version_number"), 80),
            "filename": filename,
            "url": url,
            "size": int(file.get("size") or 0),
            "sha1": str(hashes.get("sha1") or ""),
            "gameVersions": [str(v) for v in (version.get("game_versions") or [])],
            "loaders": [str(v) for v in (version.get("loaders") or [])],
            "dependencies": [d for d in (version.get("dependencies") or []) if isinstance(d, dict)],
            "published": str(version.get("date_published") or ""),
        }

    def _resolve_packages(
        self, project_id: str, mc_version: str, loader: str, warnings: list[str]
    ) -> list[dict[str, Any]]:
        resolved: list[dict[str, Any]] = []
        resolved_ids: set[str] = set()
        seen: set[str] = set()

        def resolve(current: str, depth: int) -> None:
            if not current or current in seen:
                return
            if depth > 4 or len(seen) > 20:
                warnings.append("依赖层级过深，已停止继续解析")
                return
            seen.add(current)
            versions = self._project_versions(current, mc_version, loader)
            if not versions:
                warnings.append(f"{current} 没有兼容 Minecraft {mc_version} / {loader} 的版本")
                return
            version = versions[0]
            package = self._package(version, current)
            if not package:
                warnings.append(f"{current} 没有可下载的 jar 文件")
                return
            if package["projectId"] in resolved_ids:
                return
            for dependency in package.get("dependencies") or []:
                if str(dependency.get("dependency_type") or "") != "required":
                    continue
                dep_project = str(dependency.get("project_id") or "")
                dep_version = str(dependency.get("version_id") or "")
                if not dep_project and dep_version:
                    detail = self._version_by_id(dep_version)
                    if detail:
                        dep_project = str(detail.get("project_id") or "")
                if dep_project:
                    resolve(dep_project, depth + 1)
            resolved.append(package)
            resolved_ids.add(package["projectId"])

        resolve(project_id, 0)
        return resolved

    # ------------------------------------------------------------------ index
    def _index_file(self) -> Path:
        return self.paths.mods_dir / INDEX_NAME

    def _load_index(self) -> dict[str, Any]:
        raw = read_json(self._index_file(), None)
        if not isinstance(raw, dict):
            return {"version": 1, "mods": {}}
        mods = raw.get("mods")
        if not isinstance(mods, dict):
            mods = {}
        return {"version": 1, "mods": {str(k): v for k, v in mods.items() if isinstance(v, dict)}}

    def _save_index(self, index: dict[str, Any]) -> None:
        atomic_write_json(self._index_file(), index)

    def _entry_for(self, index: dict[str, Any], filename: str) -> tuple[str, dict[str, Any]] | None:
        for key, entry in index["mods"].items():
            if key == filename or str(entry.get("file") or "") == filename:
                return key, entry
        return None

    def _installed_projects(self, index: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        for entry in index["mods"].values():
            project = str(entry.get("projectId") or "")
            if project:
                out[project] = str(entry.get("file") or "")
        return out

    # ------------------------------------------------------------------ public
    def install(
        self,
        project_id: str,
        mc_version: str,
        loader: str,
        task_id: str,
        fetch_items: Callable[..., dict[str, Any]],
        cancel_check: Callable[[], bool],
    ) -> dict[str, Any]:
        with self._lock:
            return self._install_locked(
                project_id, mc_version, loader, task_id, fetch_items, cancel_check
            )

    def _install_locked(
        self,
        project_id: str,
        mc_version: str,
        loader: str,
        task_id: str,
        fetch_items: Callable[..., dict[str, Any]],
        cancel_check: Callable[[], bool],
    ) -> dict[str, Any]:
        loader = _clean_text(loader, 24).lower()
        if loader not in LOADER_TAGS:
            raise LauncherError("loader_required", "请先选择带模组加载器的版本", {"loader": loader})
        if not mc_version:
            raise LauncherError("version_required", "缺少 Minecraft 版本")
        self.paths.mods_dir.mkdir(parents=True, exist_ok=True)
        index = self._load_index()
        warnings: list[str] = []
        packages = self._resolve_packages(project_id, mc_version, loader, warnings)
        if not packages:
            raise LauncherError(
                "mod_not_compatible",
                "没有找到与该版本和加载器兼容的模组文件",
                {"project": project_id, "minecraft": mc_version, "loader": loader},
            )
        self.events.progress(task_id, "mod", f"正在准备 {len(packages)} 个模组文件…", total=len(packages))
        existing = self._installed_projects(index)
        downloads: list[DownloadItem] = []
        used_names: dict[str, str] = {}
        for package in packages:
            filename = package["filename"]
            owner = used_names.get(filename.lower())
            if owner and owner != package["projectId"]:
                stem = filename[:-4] if filename.lower().endswith(".jar") else filename
                filename = f"{stem}-{package['projectId'][:6]}.jar"
            used_names[filename.lower()] = package["projectId"]
            dest = self.paths.mods_dir / filename
            if dest.exists() and filename.lower() not in {
                str(entry.get("file") or "").lower() for entry in index["mods"].values()
            }:
                raise LauncherError("mod_file_conflict", f"模组目录中已存在同名文件：{filename}")
            package["filename"] = filename
            downloads.append(
                DownloadItem(
                    url=package["url"],
                    dest=dest,
                    size=int(package.get("size") or 0),
                    sha1=str(package.get("sha1") or ""),
                    label=f"mod {package['title']} {package['versionNumber']}".strip(),
                )
            )
        fetch_items(downloads, "mod", f"正在下载 {len(downloads)} 个模组文件")
        installed: list[dict[str, Any]] = []
        old_files: list[Path] = []
        for package in packages:
            project = package["projectId"]
            old_name = existing.get(project)
            if old_name and old_name.lower() != package["filename"].lower():
                old = self.paths.mods_dir / old_name
                if old.is_file():
                    old_files.append(old)
                entry = self._entry_for(index, old_name)
                if entry:
                    index["mods"].pop(entry[0], None)
            entry = {
                "file": package["filename"],
                "projectId": project,
                "title": package["title"],
                "versionId": package["versionId"],
                "versionNumber": package["versionNumber"],
                "gameVersions": package["gameVersions"],
                "loaders": package["loaders"],
                "size": package["size"],
                "sha1": package["sha1"],
                "installedAt": now_iso(),
                "enabled": not package["filename"].lower().endswith(".disabled"),
            }
            index["mods"][package["filename"]] = entry
            installed.append(
                {
                    "file": package["filename"],
                    "projectId": project,
                    "title": package["title"],
                    "versionNumber": package["versionNumber"],
                    "dependencies": len(package.get("dependencies") or []),
                }
            )
        self._save_index(index)
        for old in old_files:
            try:
                old.unlink()
            except OSError:
                pass
        if warnings:
            self.events.toast("；".join(warnings[:3]), "warning", "模组依赖")
        self.events.progress(task_id, "done", f"已安装 {len(installed)} 个模组文件", done=1, total=1)
        return {
            "installed": installed,
            "count": len(installed),
            "warnings": warnings,
            "modsDir": str(self.paths.mods_dir),
        }

    def list_mods(self, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        with self._lock:
            return self._list_mods_locked(mc_version, loader)

    def _list_mods_locked(self, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        self.paths.mods_dir.mkdir(parents=True, exist_ok=True)
        index = self._load_index()
        files: dict[str, Path] = {}
        for child in self.paths.mods_dir.iterdir():
            if not child.is_file():
                continue
            lowered = child.name.lower()
            if lowered.endswith(".jar") or lowered.endswith(".jar.disabled"):
                files[child.name] = child
        entries: list[dict[str, Any]] = []
        used: set[str] = set()
        changed = False
        for key, entry in list(index["mods"].items()):
            name = str(entry.get("file") or key)
            if name not in files:
                index["mods"].pop(key, None)
                changed = True
                continue
            used.add(name)
            path = files[name]
            enabled = not name.lower().endswith(".disabled")
            game_versions = [str(v) for v in (entry.get("gameVersions") or [])]
            loaders = [str(v) for v in (entry.get("loaders") or [])]
            compatible = True
            if mc_version and game_versions and mc_version not in game_versions:
                compatible = False
            if loader and loaders and loader not in loaders:
                compatible = False
            entries.append(
                {
                    "file": name,
                    "projectId": str(entry.get("projectId") or ""),
                    "title": str(entry.get("title") or path.stem),
                    "versionNumber": str(entry.get("versionNumber") or ""),
                    "versionId": str(entry.get("versionId") or ""),
                    "gameVersions": game_versions,
                    "loaders": loaders,
                    "enabled": enabled,
                    "compatible": compatible,
                    "size": path.stat().st_size,
                    "installedAt": str(entry.get("installedAt") or ""),
                    "known": bool(entry.get("projectId")),
                }
            )
        for name, path in files.items():
            if name in used:
                continue
            entries.append(
                {
                    "file": name,
                    "projectId": "",
                    "title": path.stem,
                    "versionNumber": "",
                    "versionId": "",
                    "gameVersions": [],
                    "loaders": [],
                    "enabled": not name.lower().endswith(".disabled"),
                    "compatible": True,
                    "size": path.stat().st_size,
                    "installedAt": "",
                    "known": False,
                }
            )
        if changed:
            self._save_index(index)
        entries.sort(key=lambda item: (not item["enabled"], item["title"].lower(), item["file"].lower()))
        return {
            "mods": entries,
            "count": len(entries),
            "enabled": sum(1 for item in entries if item["enabled"]),
            "modsDir": str(self.paths.mods_dir),
            "minecraft": mc_version,
            "loader": loader,
        }

    def toggle(self, filename: str, enabled: bool, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        with self._lock:
            return self._toggle_locked(filename, enabled, mc_version, loader)

    def _toggle_locked(self, filename: str, enabled: bool, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        requested = _safe_relative(filename)
        name = requested
        index = self._load_index()
        source = self.paths.mods_dir / name
        if not source.is_file():
            # A caller may hold an entry from a list snapshot taken before a
            # concurrent toggle renamed the file.  Follow the rename instead
            # of failing, so two toggles cannot leave an unmanaged jar behind.
            alternate = name[:-9] if name.lower().endswith(".jar.disabled") else name + ".disabled"
            alt_path = self.paths.mods_dir / alternate
            if alt_path.is_file():
                name = alternate
                source = alt_path
            else:
                raise LauncherError("mod_missing", "模组文件不存在", {"file": name})
        if enabled:
            target_name = name[:-9] if name.lower().endswith(".jar.disabled") else name
        else:
            target_name = name if name.lower().endswith(".jar.disabled") else name + ".disabled"
        target = self.paths.mods_dir / target_name
        if target_name != name:
            if target.exists():
                raise LauncherError("mod_conflict", "目标文件已存在", {"file": target_name})
            source.rename(target)
        entry = self._entry_for(index, name) or self._entry_for(index, requested)
        if entry:
            key, meta = entry
            index["mods"].pop(key, None)
            meta["file"] = target_name
            meta["enabled"] = bool(enabled)
            index["mods"][target_name] = meta
            self._save_index(index)
        return self.list_mods(mc_version, loader)

    def remove(self, filename: str, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        with self._lock:
            return self._remove_locked(filename, mc_version, loader)

    def _remove_locked(self, filename: str, mc_version: str = "", loader: str = "") -> dict[str, Any]:
        name = _safe_relative(filename)
        target = self.paths.mods_dir / name
        if target.is_file():
            target.unlink()
        index = self._load_index()
        entry = self._entry_for(index, name)
        if entry:
            index["mods"].pop(entry[0], None)
            self._save_index(index)
        return self.list_mods(mc_version, loader)
