from __future__ import annotations

import copy
import json
import logging
import os
import platform
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import AppPaths
from .events import EventSink
from .util import (
    DownloadItem,
    LauncherError,
    atomic_write_json,
    http_get_json,
    is_relative_to,
    now_iso,
    read_json,
    sha1_file,
    strip_ansi,
)

log = logging.getLogger("nbss.mojang")

VERSION_MANIFEST_URL = "https://launchermeta.mojang.com/mc/game/version_manifest_v2.json"
RESOURCES_URL = "https://resources.download.minecraft.net/"
MANIFEST_TTL = 3600

ALLOWED_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@dataclass
class LibraryPlan:
    classpath: list[Path] = field(default_factory=list)
    native_jars: list[Path] = field(default_factory=list)
    downloads: list[DownloadItem] = field(default_factory=list)
    native_excludes: list[str] = field(default_factory=lambda: ["META-INF/"])


@dataclass
class InstallPlan:
    version_json: dict[str, Any]
    version_dir: Path
    natives_dir: Path
    client_jar: Path
    downloads: list[DownloadItem]
    native_jars: list[Path]
    native_excludes: list[str]
    total_bytes: int


def _version_key(entry: dict[str, Any]) -> tuple[int, str]:
    return (0, entry.get("releaseTime", ""))


def _matches_rule(rule: dict[str, Any], features: dict[str, bool] | None = None) -> bool:
    features = features or {}
    wanted_features = rule.get("features")
    if isinstance(wanted_features, dict):
        for key, value in wanted_features.items():
            if bool(features.get(key, False)) != bool(value):
                return False
    os_info = rule.get("os") or {}
    if isinstance(os_info, dict):
        name = os_info.get("name")
        if name and name != "windows":
            return False
        arch = os_info.get("arch")
        if arch:
            machine = platform.machine().lower()
            actual = "x86_64" if machine in ("amd64", "x86_64") else ("arm64" if machine in ("arm64", "aarch64") else "x86")
            normalized = {"amd64": "x86_64", "x64": "x86_64"}.get(arch, arch)
            if normalized != actual:
                return False
        version = os_info.get("version")
        if version:
            try:
                if not re.search(version, platform.version()):
                    return False
            except re.error:
                return False
    return True


def rules_allow(rules: Any, features: dict[str, bool] | None = None) -> bool:
    if not isinstance(rules, list) or not rules:
        return True
    allowed = False
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        if _matches_rule(rule, features):
            allowed = rule.get("action", "allow") == "allow"
    return allowed


def _arg_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, int, float))]
    return []


def expand_arguments(items: Any, replacements: dict[str, str]) -> list[str]:
    if isinstance(items, str):
        items = items.split()
    if not isinstance(items, list):
        return []
    result: list[str] = []
    for item in items:
        if isinstance(item, str):
            result.append(_replace(item, replacements))
        elif isinstance(item, dict):
            if rules_allow(item.get("rules")):
                for value in _arg_values(item.get("value")):
                    result.append(_replace(value, replacements))
    return result


def _replace(text: str, replacements: dict[str, str]) -> str:
    for key, value in replacements.items():
        text = text.replace("${" + key + "}", value)
    return text


def maven_relative_path(name: str) -> str:
    """Return the repository path for a Maven coordinate (group:artifact:version...)."""
    raw = (name or "").strip()
    if not raw:
        return ""
    extension = "jar"
    if "@" in raw:
        raw, extension = raw.rsplit("@", 1)
        extension = extension or "jar"
    parts = raw.split(":")
    if len(parts) < 3:
        return ""
    group, artifact, version = parts[0], parts[1], parts[2]
    classifier = parts[3] if len(parts) > 3 else ""
    if not group or not artifact or not version:
        return ""
    if any(part in (".", "..") for part in group.split(".") + [artifact, version]):
        return ""
    filename = f"{artifact}-{version}"
    if classifier:
        filename += f"-{classifier}"
    filename += f".{extension}"
    return "/".join(group.split(".") + [artifact, version, filename])


def _library_key(library: dict[str, Any]) -> str:
    name = str(library.get("name") or "").strip()
    if not name:
        return ""
    raw = name.split("@", 1)[0]
    parts = raw.split(":")
    if len(parts) >= 3:
        key = f"{parts[0]}:{parts[1]}"
        if len(parts) > 3 and parts[3]:
            key += f":{parts[3]}"
        return key
    return name


def _merge_libraries(parent: list[Any], child: list[Any]) -> list[Any]:
    merged: list[dict[str, Any]] = [item for item in parent if isinstance(item, dict)]
    index: dict[str, int] = {}
    for position, library in enumerate(merged):
        key = _library_key(library)
        if key:
            index[key] = position
    for item in child:
        if not isinstance(item, dict):
            continue
        key = _library_key(item)
        if key and key in index:
            merged[index[key]] = item
        else:
            if key:
                index[key] = len(merged)
            merged.append(item)
    # Some installer-generated files contain the same coordinate twice.
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for library in reversed(merged):
        name = str(library.get("name") or "")
        if name and name in seen:
            continue
        if name:
            seen.add(name)
        deduped.append(library)
    deduped.reverse()
    return deduped


def _merge_arguments(parent: Any, child: Any) -> Any:
    if isinstance(parent, dict) and isinstance(child, dict):
        merged = dict(parent)
        for key in ("jvm", "game"):
            left = parent.get(key)
            right = child.get(key)
            if isinstance(left, list) or isinstance(right, list):
                merged[key] = list(left if isinstance(left, list) else []) + list(
                    right if isinstance(right, list) else []
                )
            elif right is not None:
                merged[key] = right
        return merged
    if isinstance(child, dict):
        return child
    return parent


def merge_version_json(parent: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    """Merge a child version (which inheritsFrom parent) into a launchable view."""
    merged = copy.deepcopy(parent)
    for key, value in child.items():
        if key in ("libraries", "arguments", "inheritsFrom", "downloads", "minecraftArguments"):
            continue
        merged[key] = copy.deepcopy(value)
    merged["libraries"] = _merge_libraries(parent.get("libraries") or [], child.get("libraries") or [])
    merged["arguments"] = _merge_arguments(parent.get("arguments"), child.get("arguments"))
    if child.get("minecraftArguments"):
        merged["minecraftArguments"] = child["minecraftArguments"]
    if parent.get("downloads") and not child.get("downloads"):
        merged["downloads"] = copy.deepcopy(parent["downloads"])
    merged.pop("inheritsFrom", None)
    return merged


class MojangService:
    def __init__(self, paths: AppPaths):
        self.paths = paths
        self.manifest_file = paths.cache_dir / "version_manifest.json"
        self.versions_cache = paths.cache_dir / "versions"
        self.assets_cache = paths.cache_dir / "assets"
        self.versions_cache.mkdir(parents=True, exist_ok=True)
        self.assets_cache.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ manifest
    def get_manifest(self, force: bool = False) -> tuple[dict[str, Any], str, str | None]:
        cached = read_json(self.manifest_file, None)
        data = None
        fetched_at = 0
        if isinstance(cached, dict):
            data = cached.get("data")
            fetched_at = int(cached.get("fetched_at") or 0)
        import time

        fresh = data and (time.time() - fetched_at) < MANIFEST_TTL
        if fresh and not force:
            return data, "cache", None
        warning = None
        try:
            payload = http_get_json(VERSION_MANIFEST_URL, timeout=30.0)
            if not isinstance(payload, dict) or "versions" not in payload:
                raise LauncherError("manifest_invalid", "Mojang 版本清单格式不正确")
            atomic_write_json(self.manifest_file, {"fetched_at": int(time.time()), "data": payload})
            return payload, "network", None
        except LauncherError as exc:
            if data:
                return data, "stale", f"无法刷新版本清单，已使用缓存：{exc.message}"
            raise

    def latest(self, manifest: dict[str, Any]) -> dict[str, Any]:
        return manifest.get("latest") or {}

    def versions(self, manifest: dict[str, Any], include_snapshots: bool = False) -> list[dict[str, Any]]:
        versions = manifest.get("versions") or []
        if not include_snapshots:
            versions = [v for v in versions if v.get("type") == "release"]
        out = []
        for item in versions:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            out.append(
                {
                    "id": item["id"],
                    "type": item.get("type", "release"),
                    "url": item.get("url", ""),
                    "releaseTime": item.get("releaseTime", ""),
                    "installed": self.is_installed(item["id"]),
                }
            )
        return out

    def find_version(self, version_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
        if not ALLOWED_ID.match(version_id):
            raise LauncherError("bad_version", "版本 ID 不合法", {"id": version_id})
        for item in manifest.get("versions") or []:
            if item.get("id") == version_id:
                return item
        raise LauncherError("version_not_found", f"版本清单中没有“{version_id}”", {"id": version_id})

    # ------------------------------------------------------------------ version json
    def local_version_json(self, version_id: str) -> Path:
        return self.paths.versions_dir / version_id / f"{version_id}.json"

    def get_version_json(self, version_id: str, manifest: dict[str, Any], force_remote: bool = False) -> dict[str, Any]:
        if not ALLOWED_ID.match(version_id):
            raise LauncherError("bad_version", "版本 ID 不合法", {"id": version_id})
        candidates: list[Path] = []
        if not force_remote:
            candidates.append(self.local_version_json(version_id))
        cache = self.versions_cache / f"{version_id}.json"
        candidates.append(cache)
        for path in candidates:
            raw = read_json(path, None)
            if isinstance(raw, dict) and raw.get("id") == version_id:
                return raw
        entry = self.find_version(version_id, manifest)
        raw = http_get_json(entry["url"], timeout=30.0)
        if not isinstance(raw, dict) or raw.get("id") != version_id:
            raise LauncherError("version_invalid", "Mojang 版本数据不完整", {"id": version_id})
        atomic_write_json(cache, raw)
        return raw

    def save_local_version_json(self, version_id: str, version_json: dict[str, Any]) -> Path:
        path = self.local_version_json(version_id)
        atomic_write_json(path, version_json)
        return path

    def _raw_version_json(self, version_id: str, manifest: dict[str, Any] | None) -> dict[str, Any]:
        local = read_json(self.local_version_json(version_id), None)
        if isinstance(local, dict) and local.get("id") == version_id:
            return local
        cache = self.versions_cache / f"{version_id}.json"
        cached = read_json(cache, None)
        if isinstance(cached, dict) and cached.get("id") == version_id:
            return cached
        if manifest is None:
            manifest = self.get_manifest()[0]
        return self.get_version_json(version_id, manifest)

    def resolve_version_json(
        self, version_id: str, manifest: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Return a merged, launchable version including inheritsFrom parents."""
        chain: list[dict[str, Any]] = []
        seen: set[str] = set()
        current = version_id
        while current:
            if current in seen:
                raise LauncherError("version_cycle", "版本继承关系出现循环", {"id": version_id})
            seen.add(current)
            raw = self._raw_version_json(current, manifest)
            chain.append(raw)
            parent = str(raw.get("inheritsFrom") or "")
            if not parent:
                break
            current = parent
            if len(chain) > 12:
                raise LauncherError("version_cycle", "版本继承层级过深", {"id": version_id})
        if not chain:
            raise LauncherError("version_not_found", f"找不到版本“{version_id}”", {"id": version_id})
        base_id = str(chain[-1].get("id") or current)
        merged = copy.deepcopy(chain[-1])
        for child in reversed(chain[:-1]):
            merged = merge_version_json(merged, child)
        merged["id"] = version_id
        merged["nbss_base_id"] = base_id
        loader = str(merged.get("nbss_loader") or "")
        if not loader:
            lowered = version_id.lower()
            main = str(merged.get("mainClass") or "").lower()
            if lowered.startswith("fabric-loader-") or "fabric" in main:
                loader = "fabric"
            elif lowered.startswith("quilt-loader-") or "quilt" in main:
                loader = "quilt"
            elif lowered.startswith("neoforge-") or "neoforge" in main:
                loader = "neoforge"
            elif "-forge-" in lowered or lowered.startswith("forge-") or "minecraftforge" in main:
                loader = "forge"
        if loader:
            merged["nbss_loader"] = loader
        return merged

    # ------------------------------------------------------------------ libraries
    def artifact_dest(self, relative: str) -> Path:
        """Public containment-checked destination for Maven-style paths."""
        return self._artifact_dest(relative)

    def _artifact_dest(self, relative: str) -> Path:
        rel = Path(relative)
        if rel.is_absolute() or ".." in rel.parts:
            raise LauncherError("bad_library_path", "库文件路径不合法", {"path": relative})
        dest = self.paths.libraries_dir / rel
        if not is_relative_to(dest, self.paths.libraries_dir):
            raise LauncherError("bad_library_path", "库文件路径越界", {"path": relative})
        return dest

    def library_plan(self, version_json: dict[str, Any]) -> LibraryPlan:
        plan = LibraryPlan()
        seen_downloads: dict[str, str] = {}
        seen_classpath: set[str] = set()
        seen_native: set[str] = set()

        def add_download(item: DownloadItem) -> None:
            if not item.url:
                return
            key = str(item.dest).lower()
            new_hash = (item.sha1 or item.sha256 or "").lower()
            if key in seen_downloads:
                old_hash = seen_downloads[key]
                if old_hash and new_hash and old_hash != new_hash:
                    raise LauncherError(
                        "library_conflict",
                        "两个库文件指向同一路径但校验值不同",
                        {"path": str(item.dest)},
                    )
                if not old_hash and new_hash:
                    seen_downloads[key] = new_hash
                return
            seen_downloads[key] = new_hash
            plan.downloads.append(item)

        def add_classpath(dest: Path) -> None:
            key = str(dest).lower()
            if key not in seen_classpath:
                seen_classpath.add(key)
                plan.classpath.append(dest)

        def add_native(dest: Path, library: dict[str, Any]) -> None:
            key = str(dest).lower()
            if key not in seen_native:
                seen_native.add(key)
                plan.native_jars.append(dest)
            excludes = (library.get("extract") or {}).get("exclude") or []
            for item in excludes:
                if isinstance(item, str) and item not in plan.native_excludes:
                    plan.native_excludes.append(item)

        for library in version_json.get("libraries") or []:
            if not isinstance(library, dict):
                continue
            if not rules_allow(library.get("rules")):
                continue
            name = str(library.get("name") or "")
            downloads = library.get("downloads") or {}
            artifact = downloads.get("artifact") or {}
            natives = library.get("natives") or {}
            native_classifier: dict[str, Any] | None = None

            if isinstance(natives, dict) and natives.get("windows"):
                classifier_key = str(natives["windows"]).replace("${arch}", "64")
                classifiers = downloads.get("classifiers") or {}
                native_classifier = classifiers.get(classifier_key)
                if native_classifier and native_classifier.get("path"):
                    dest = self._artifact_dest(str(native_classifier.get("path") or ""))
                    add_download(
                        DownloadItem(
                            url=str(native_classifier.get("url") or ""),
                            dest=dest,
                            size=int(native_classifier.get("size") or 0),
                            sha1=str(native_classifier.get("sha1") or ""),
                            label=f"{name} (natives)",
                        )
                    )
                    add_native(dest, library)

            native_artifact = False
            if ":natives-windows" in name:
                suffix = name.split(":natives-windows", 1)[1]
                if suffix and suffix.startswith("-") and suffix[1:] not in ("x86_64", "x64"):
                    native_artifact = False
                else:
                    native_artifact = bool(artifact.get("path"))

            if artifact and artifact.get("path"):
                dest = self._artifact_dest(str(artifact["path"]))
                if native_artifact:
                    add_download(
                        DownloadItem(
                            url=str(artifact.get("url") or ""),
                            dest=dest,
                            size=int(artifact.get("size") or 0),
                            sha1=str(artifact.get("sha1") or ""),
                            label=f"{name} (natives)",
                        )
                    )
                    add_native(dest, library)
                else:
                    add_download(
                        DownloadItem(
                            url=str(artifact.get("url") or ""),
                            dest=dest,
                            size=int(artifact.get("size") or 0),
                            sha1=str(artifact.get("sha1") or ""),
                            label=name,
                        )
                    )
                    add_classpath(dest)
            elif name and library.get("url"):
                # Fabric-style library entries carry name/url/sha1 at top level
                # instead of a downloads.artifact object.
                relative = maven_relative_path(name)
                if relative:
                    dest = self._artifact_dest(relative)
                    base_url = str(library.get("url") or "").rstrip("/")
                    url = base_url + "/" + relative
                    add_download(
                        DownloadItem(
                            url=url,
                            dest=dest,
                            size=int(library.get("size") or 0),
                            sha1=str(library.get("sha1") or ""),
                            sha256=str(library.get("sha256") or ""),
                            label=name,
                        )
                    )
                    add_classpath(dest)
            elif name:
                relative = maven_relative_path(name)
                if relative:
                    add_classpath(self._artifact_dest(relative))
            elif native_classifier:
                # natives-only library with no regular artifact: nothing for classpath
                pass

        return plan

    # ------------------------------------------------------------------ assets
    def get_asset_index(self, version_json: dict[str, Any], force: bool = False) -> dict[str, Any]:
        asset_info = version_json.get("assetIndex") or {}
        index_id = str(asset_info.get("id") or "")
        if not index_id or not re.match(r"^[A-Za-z0-9._-]+$", index_id):
            raise LauncherError("asset_index_missing", "版本缺少资源索引信息")
        cache = self.assets_cache / f"{index_id}.json"
        if cache.is_file() and not force:
            raw = read_json(cache, None)
            if isinstance(raw, dict) and isinstance(raw.get("objects"), dict):
                return raw
        raw = http_get_json(str(asset_info.get("url") or ""), timeout=45.0)
        if not isinstance(raw, dict) or not isinstance(raw.get("objects"), dict):
            raise LauncherError("asset_index_invalid", "资源索引格式不正确")
        atomic_write_json(cache, raw)
        return raw

    def asset_downloads(self, version_json: dict[str, Any], asset_index: dict[str, Any]) -> list[DownloadItem]:
        items: list[DownloadItem] = []
        objects = asset_index.get("objects") or {}
        for name, obj in objects.items():
            if not isinstance(obj, dict):
                continue
            digest = str(obj.get("hash") or "").lower()
            if not re.match(r"^[0-9a-f]{40}$", digest):
                continue
            dest = self.paths.assets_dir / "objects" / digest[:2] / digest
            items.append(
                DownloadItem(
                    url=RESOURCES_URL + digest[:2] + "/" + digest,
                    dest=dest,
                    size=int(obj.get("size") or 0),
                    sha1=digest,
                    label=f"asset {name}",
                )
            )
        return items

    # ------------------------------------------------------------------ install state
    def marker_path(self, version_id: str) -> Path:
        return self.paths.versions_dir / version_id / "nbss-install.json"

    def is_installed(self, version_id: str) -> bool:
        if not ALLOWED_ID.match(version_id):
            return False
        version_dir = self.paths.versions_dir / version_id
        marker = read_json(self.marker_path(version_id), None)
        if not marker:
            return False
        local_json = version_dir / f"{version_id}.json"
        local = read_json(local_json, None)
        if not isinstance(local, dict):
            return False
        parent = str(local.get("inheritsFrom") or "")
        if parent:
            return parent != version_id and self.is_installed(parent)
        client = version_dir / f"{version_id}.jar"
        return bool(client.is_file() and client.stat().st_size > 0)

    def installed_versions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.paths.versions_dir.is_dir():
            return out
        for child in self.paths.versions_dir.iterdir():
            if not child.is_dir() or not self.is_installed(child.name):
                continue
            marker = read_json(self.marker_path(child.name), {}) or {}
            local = read_json(self.local_version_json(child.name), {}) or {}
            loader = str(marker.get("loader") or local.get("nbss_loader") or "")
            if not loader:
                from .loaders import detect_loader

                loader = detect_loader(child.name, local)
            minecraft = str(marker.get("minecraft") or local.get("inheritsFrom") or "")
            out.append(
                {
                    "id": child.name,
                    "type": local.get("type", "release"),
                    "installedAt": marker.get("installedAt", ""),
                    "assetIndex": marker.get("assetIndex", ""),
                    "javaMajor": int(
                        (local.get("javaVersion") or {}).get("majorVersion")
                        or marker.get("javaMajor")
                        or 0
                    ),
                    "loader": loader,
                    "loaderVersion": str(marker.get("loaderVersion") or local.get("nbss_loader_version") or ""),
                    "minecraft": minecraft,
                    "mainClass": str(local.get("mainClass") or ""),
                }
            )
        out.sort(key=lambda x: x.get("installedAt", ""), reverse=True)
        return out

    def version_detail(self, version_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
        version_json = self.get_version_json(version_id, manifest)
        resolved = self.resolve_version_json(version_id, manifest)
        plan = self.library_plan(resolved)
        base_id = str(resolved.get("nbss_base_id") or version_id)
        base_json = version_json if base_id == version_id else self._raw_version_json(base_id, manifest)
        client = (base_json.get("downloads") or {}).get("client") or {}
        asset_info = resolved.get("assetIndex") or {}
        logging_file = (((resolved.get("logging") or {}).get("client") or {}).get("file") or {})
        loader = str(resolved.get("nbss_loader") or "")
        marker = read_json(self.marker_path(version_id), {}) or {}
        total = (
            (int(client.get("size") or 0) if not loader else 0)
            + sum(int(d.size or 0) for d in plan.downloads)
            + (int(asset_info.get("totalSize") or 0) if not loader else 0)
            + int(logging_file.get("size") or 0)
        )
        return {
            "id": version_id,
            "type": resolved.get("type", "release"),
            "releaseTime": resolved.get("releaseTime", ""),
            "javaMajor": int((resolved.get("javaVersion") or {}).get("majorVersion") or 8),
            "assetIndex": asset_info.get("id", ""),
            "assetSize": int(asset_info.get("totalSize") or 0),
            "clientSize": int(client.get("size") or 0),
            "libraries": len(plan.classpath),
            "natives": len(plan.native_jars),
            "totalDownload": total,
            "installed": self.is_installed(version_id),
            "loader": loader,
            "loaderVersion": str(marker.get("loaderVersion") or resolved.get("nbss_loader_version") or ""),
            "minecraft": base_id if loader else "",
            "mainClass": str(resolved.get("mainClass") or ""),
        }

    def build_install_plan(self, version_id: str, manifest: dict[str, Any], force: bool = False) -> InstallPlan:
        version_json = self.get_version_json(version_id, manifest)
        if version_json.get("inheritsFrom"):
            raise LauncherError(
                "loader_install_required",
                "这是模组加载器版本，请通过加载器安装流程重新安装",
                {"id": version_id},
            )
        version_dir = self.paths.versions_dir / version_id
        natives_dir = version_dir / "natives"
        local_json = version_dir / f"{version_id}.json"
        self.save_local_version_json(version_id, version_json)

        plan = self.library_plan(version_json)
        downloads: list[DownloadItem] = []

        client = (version_json.get("downloads") or {}).get("client") or {}
        if not client.get("url"):
            raise LauncherError("client_missing", "该版本没有客户端下载地址", {"id": version_id})
        client_jar = version_dir / f"{version_id}.jar"
        downloads.append(
            DownloadItem(
                url=str(client["url"]),
                dest=client_jar,
                size=int(client.get("size") or 0),
                sha1=str(client.get("sha1") or ""),
                label="client.jar",
            )
        )
        downloads.extend(plan.downloads)

        asset_info = version_json.get("assetIndex") or {}
        asset_index = self.get_asset_index(version_json)
        asset_index_path = self.paths.assets_dir / "indexes" / f"{asset_info.get('id')}.json"
        # get_asset_index already fetched the JSON; store it directly instead of
        # downloading the same (large) index a second time through the fetcher.
        atomic_write_json(asset_index_path, asset_index)
        downloads.extend(self.asset_downloads(version_json, asset_index))

        logging_file = (((version_json.get("logging") or {}).get("client") or {}).get("file") or {})
        if logging_file.get("url"):
            log_name = str(logging_file.get("id") or "client.xml")
            log_name = re.sub(r"[^A-Za-z0-9._-]", "_", log_name)
            downloads.append(
                DownloadItem(
                    url=str(logging_file["url"]),
                    dest=self.paths.assets_dir / "log_configs" / log_name,
                    size=int(logging_file.get("size") or 0),
                    sha1=str(logging_file.get("sha1") or ""),
                    label="log4j config",
                )
            )

        # dedupe by destination, preserving first hash info
        deduped: list[DownloadItem] = []
        seen: dict[str, str] = {}
        for item in downloads:
            key = str(item.dest).lower()
            if key in seen:
                continue
            seen[key] = item.sha1 or item.sha256
            deduped.append(item)
        total_bytes = sum(max(0, int(item.size or 0)) for item in deduped)

        if force:
            shutil.rmtree(natives_dir, ignore_errors=True)
        return InstallPlan(
            version_json=version_json,
            version_dir=version_dir,
            natives_dir=natives_dir,
            client_jar=client_jar,
            downloads=deduped,
            native_jars=plan.native_jars,
            native_excludes=plan.native_excludes,
            total_bytes=total_bytes,
        )

    def install(
        self,
        version_id: str,
        manifest: dict[str, Any],
        events: EventSink,
        task_id: str,
        fetch_items: Callable[..., dict[str, Any]],
        force: bool = False,
    ) -> dict[str, Any]:
        if self.is_installed(version_id) and not force:
            return {"id": version_id, "alreadyInstalled": True, "files": 0, "bytes": 0}
        events.progress(task_id, "prepare", f"正在准备 {version_id} 的安装清单…")
        plan = self.build_install_plan(version_id, manifest, force=force)
        plan.natives_dir.mkdir(parents=True, exist_ok=True)
        natives = [
            {"jar": str(jar), "dest": str(plan.natives_dir), "exclude": list(plan.native_excludes)}
            for jar in plan.native_jars
        ]
        stats = fetch_items(plan.downloads, "download", f"正在下载 Minecraft {version_id}", natives)
        if plan.native_jars:
            events.progress(task_id, "natives", "正在解压原生库…")
        marker = {
            "id": version_id,
            "installedAt": now_iso(),
            "assetIndex": (plan.version_json.get("assetIndex") or {}).get("id", ""),
            "clientSha1": sha1_file(plan.client_jar) if plan.client_jar.is_file() else "",
            "natives": len(plan.native_jars),
        }
        atomic_write_json(self.marker_path(version_id), marker)
        events.progress(
            task_id,
            "done",
            f"Minecraft {version_id} 安装完成",
            done=1,
            total=1,
            bytes_done=plan.total_bytes,
            bytes_total=plan.total_bytes,
        )
        return {
            "id": version_id,
            "alreadyInstalled": False,
            "files": len(plan.downloads),
            "bytes": plan.total_bytes,
            "path": str(plan.version_dir),
            "stats": stats,
        }
