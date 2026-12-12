from __future__ import annotations

import json
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from . import __version__
from .config import AppPaths, ConfigManager
from .helper import probe
from .java import _find_java_exe, _safe_extract_zip
from .mods import _safe_filename, _safe_relative
from .mojang import MojangService, maven_relative_path, merge_version_json, rules_allow
from .util import LauncherError, offline_uuid, parse_java_major, system_memory_mb


def _check(name: str, condition: bool, detail: str = "") -> dict[str, Any]:
    return {"name": name, "ok": bool(condition), "detail": detail}


def run_self_test(runtime_dir: Path | None = None) -> int:
    checks: list[dict[str, Any]] = []
    checks.append(_check("version", bool(__version__), __version__))
    checks.append(_check("offline_uuid", offline_uuid("Notch") == "b50ad385-829d-3141-a216-7e7d7539ba7f", offline_uuid("Notch")))
    checks.append(_check("java_major_8", parse_java_major("1.8.0_431") == 8, "1.8.0_431"))
    checks.append(_check("java_major_21", parse_java_major("21.0.5") == 21, "21.0.5"))
    checks.append(_check("rules_os", rules_allow([{"action": "allow"}, {"action": "disallow", "os": {"name": "osx"}}])))
    features = [{"action": "allow", "features": {"has_custom_resolution": True}}]
    checks.append(_check("rules_features_true", rules_allow(features, {"has_custom_resolution": True})))
    checks.append(_check("rules_features_false", not rules_allow(features, {})))
    total = system_memory_mb()
    checks.append(_check("system_memory", total >= 1024, f"{total} MB"))
    checks.append(
        _check(
            "maven_path",
            maven_relative_path("org.ow2.asm:asm:9.8")
            == "org/ow2/asm/asm/9.8/asm-9.8.jar",
            maven_relative_path("org.ow2.asm:asm:9.8"),
        )
    )
    checks.append(
        _check(
            "maven_classifier",
            maven_relative_path("net.neoforged:neoform:1.21.11-20251209.172050:mappings@tsrg.lzma")
            == "net/neoforged/neoform/1.21.11-20251209.172050/neoform-1.21.11-20251209.172050-mappings.tsrg.lzma",
            "classifier+extension",
        )
    )
    parent_version = {
        "id": "1.21.11",
        "mainClass": "net.minecraft.client.main.Main",
        "libraries": [{"name": "com.example:shared:1.0"}],
        "arguments": {"game": ["--version", "${version_name}"], "jvm": ["-Dparent=1"]},
        "downloads": {"client": {"url": "https://example.invalid/client.jar", "sha1": "0" * 40}},
    }
    child_version = {
        "id": "fabric-loader-test",
        "inheritsFrom": "1.21.11",
        "mainClass": "test.LoaderMain",
        "libraries": [
            {"name": "com.example:shared:1.0", "url": "https://example.invalid/maven/"},
            {"name": "net.fabricmc:fabric-loader:1.0.0"},
        ],
        "arguments": {"game": ["--fml.mcVersion", "1.21.11"]},
    }
    merged = merge_version_json(parent_version, child_version)
    shared = [lib for lib in merged.get("libraries", []) if "shared" in lib.get("name", "")]
    checks.append(_check("merge_mainclass", merged.get("mainClass") == "test.LoaderMain", str(merged.get("mainClass"))))
    checks.append(_check("merge_no_inherits", "inheritsFrom" not in merged, "inheritsFrom removed"))
    checks.append(
        _check(
            "merge_libraries",
            len(merged.get("libraries") or []) == 2
            and len(shared) == 1
            and shared[0].get("url") == "https://example.invalid/maven/",
            f"libraries={len(merged.get('libraries') or [])}",
        )
    )
    checks.append(
        _check(
            "merge_arguments",
            len((merged.get("arguments") or {}).get("game") or []) == 4
            and (merged.get("arguments") or {}).get("jvm") == ["-Dparent=1"],
            str(merged.get("arguments")),
        )
    )
    checks.append(
        _check(
            "merge_client_download",
            ((merged.get("downloads") or {}).get("client") or {}).get("url", "").startswith("https://example.invalid/"),
            "parent client retained",
        )
    )
    checks.append(_check("mod_filename_base", _safe_filename("../../evil.jar") == "evil.jar", _safe_filename("../../evil.jar")))
    checks.append(_check("mod_filename_ok", _safe_relative("demo.jar") == "demo.jar", "demo.jar"))
    mod_escape_blocked = False
    try:
        _safe_relative("../evil.jar")
    except LauncherError:
        mod_escape_blocked = True
    checks.append(_check("mod_filename_traversal", mod_escape_blocked, "blocked ../evil.jar"))
    mod_type_blocked = False
    try:
        _safe_relative("notes.txt")
    except LauncherError:
        mod_type_blocked = True
    checks.append(_check("mod_filename_ext", mod_type_blocked, "blocked non-jar"))

    with tempfile.TemporaryDirectory(prefix="nbss-selftest-") as tmp:
        paths = AppPaths(data_dir=Path(tmp), runtime_dir=Path(tmp) / "runtime", game_dir=Path(tmp) / "minecraft")
        paths.ensure()
        config = ConfigManager(paths)
        config.update({"username": "测试 Player!", "memory_mb": 999999})
        checks.append(_check("config_username", config.config["username"] == "Player", config.config["username"]))
        checks.append(_check("config_memory", config.config["memory_mb"] <= max(2048, total - 1024), str(config.config["memory_mb"])))
        checks.append(_check("config_roundtrip", config.file.is_file(), str(config.file)))

        mojang = MojangService(paths)
        plan = mojang.library_plan(
            {
                "libraries": [
                    {
                        "name": "com.example:fabric-lib:1.0",
                        "url": "https://example.invalid/maven",
                        "sha1": "1" * 40,
                    },
                    {"name": "net.fabricmc:generated:1.0"},
                    {
                        "name": "org.lwjgl:lwjgl:3.3.3:natives-windows",
                        "downloads": {
                            "artifact": {
                                "path": "org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows.jar",
                                "url": "https://example.invalid/natives.jar",
                                "sha1": "2" * 40,
                            }
                        },
                    },
                ]
            }
        )
        classpath_names = {p.name: p for p in plan.classpath}
        checks.append(
            _check(
                "library_fabric_url",
                "fabric-lib-1.0.jar" in classpath_names
                and any(
                    d.url == "https://example.invalid/maven/com/example/fabric-lib/1.0/fabric-lib-1.0.jar"
                    for d in plan.downloads
                ),
                f"downloads={len(plan.downloads)}",
            )
        )
        checks.append(
            _check(
                "library_generated_path",
                "generated-1.0.jar" in classpath_names
                and classpath_names["generated-1.0.jar"]
                == paths.libraries_dir / "net/fabricmc/generated/1.0/generated-1.0.jar",
                str(classpath_names.get("generated-1.0.jar", "")),
            )
        )
        checks.append(
            _check(
                "library_native",
                len(plan.native_jars) == 1 and plan.native_jars[0].name == "lwjgl-3.3.3-natives-windows.jar",
                str(plan.native_jars),
            )
        )
        bad_library_blocked = False
        try:
            mojang.library_plan(
                {
                    "libraries": [
                        {
                            "name": "com.example:bad:1.0",
                            "downloads": {
                                "artifact": {"path": "../escape.jar", "url": "https://example.invalid/escape.jar"}
                            },
                        }
                    ]
                }
            )
        except LauncherError:
            bad_library_blocked = True
        checks.append(_check("library_path_traversal", bad_library_blocked, "blocked ../escape.jar"))

        nested_zip = Path(tmp) / "java-nested.zip"
        with zipfile.ZipFile(nested_zip, "w") as archive:
            archive.writestr("jre-21/bin/java.exe", b"MZ")
        nested_dir = Path(tmp) / "java-nested"
        _safe_extract_zip(nested_zip, nested_dir)
        nested_found = _find_java_exe(nested_dir)
        checks.append(_check("java_zip_nested", bool(nested_found and nested_found.name == "java.exe"),
                             str(nested_found)))

        flat_zip = Path(tmp) / "java-flat.zip"
        with zipfile.ZipFile(flat_zip, "w") as archive:
            archive.writestr("bin/java.exe", b"MZ")
        flat_dir = Path(tmp) / "java-flat"
        _safe_extract_zip(flat_zip, flat_dir)
        flat_found = _find_java_exe(flat_dir)
        flat_root = flat_found.parent.parent.resolve() == flat_dir.resolve() if flat_found else False
        checks.append(_check("java_zip_flat", bool(flat_found and flat_root), str(flat_found)))

        evil_zip = Path(tmp) / "java-evil.zip"
        with zipfile.ZipFile(evil_zip, "w") as archive:
            archive.writestr("../escape.txt", b"nope")
        blocked = False
        try:
            _safe_extract_zip(evil_zip, Path(tmp) / "java-evil")
        except LauncherError:
            blocked = True
        checks.append(_check("java_zip_traversal", blocked and not (Path(tmp) / "escape.txt").exists()))

        if os.name == "nt":
            from .launch import LaunchSession

            reader_log = Path(tmp) / "reader.log"
            captured: list[str] = []
            exits: list[int] = []
            proc = subprocess.Popen(
                ["cmd", "/c", "echo NBSS-READER-OK"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            session = LaunchSession(proc, reader_log, "reader-test", captured.append,
                                    lambda code, duration: exits.append(code))
            session.start()
            session._thread.join(timeout=15)
            reader_ok = (
                any("NBSS-READER-OK" in line for line in captured)
                and reader_log.is_file()
                and "NBSS-READER-OK" in reader_log.read_text(encoding="utf-8", errors="replace")
                and bool(exits)
            )
            checks.append(_check("game_output_reader", reader_ok, f"lines={len(captured)} exit={exits}"))

    if runtime_dir:
        helper = runtime_dir / "native" / "nbss-helper.exe"
        fetcher = runtime_dir / "fetcher" / "nbss-fetch.exe"
        bootstrap = runtime_dir / "java" / "nbss-bootstrap.jar"
        checks.append(_check("helper_present", helper.is_file(), str(helper)))
        checks.append(_check("fetcher_present", fetcher.is_file(), str(fetcher)))
        checks.append(_check("bootstrap_present", bootstrap.is_file(), str(bootstrap)))
        if helper.is_file():
            info = probe(helper, runtime_dir)
            checks.append(_check("helper_probe", info.get("source") == "native", str(info.get("os", ""))))

    ok = all(item["ok"] for item in checks)
    payload = {"ok": ok, "version": __version__, "pid": os.getpid(), "checks": checks}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ok else 1
