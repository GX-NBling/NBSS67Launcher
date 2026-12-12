from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from nbss.config import AppPaths, ConfigManager, validate_game_dir
from nbss.events import EventSink
from nbss.fetcher import FetchRunner
from nbss.loaders import LoaderService
from nbss.mods import INDEX_NAME, ModrinthService
from nbss.mojang import MojangService
from nbss.service import Service
from nbss.util import (
    ExtractionBudget,
    LauncherError,
    atomic_write_json,
    http_get_bytes,
    read_json,
    tail_text,
    validate_http_url,
)


def make_paths(tmp_path: Path) -> AppPaths:
    paths = AppPaths(
        data_dir=tmp_path / "data",
        runtime_dir=tmp_path / "runtime",
        game_dir=tmp_path / "data" / "minecraft",
    )
    paths.ensure()
    return paths


def make_service(tmp_path: Path) -> Service:
    paths = make_paths(tmp_path)
    config = ConfigManager(paths)
    events = EventSink()
    fetcher = FetchRunner(paths, events, tmp_path / "missing-fetcher.exe")
    return Service(
        paths,
        config,
        events,
        fetcher,
        tmp_path / "missing-helper.exe",
        tmp_path / "missing-bootstrap.jar",
    )


def test_invalid_game_dir_does_not_persist(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    original = service.config.config["game_dir"]
    blocker = tmp_path / "not-a-dir.txt"
    blocker.write_text("x", encoding="utf-8")

    with pytest.raises(LauncherError) as excinfo:
        service.settings_save({"game_dir": str(blocker)})
    assert excinfo.value.code == "bad_game_dir"

    persisted = read_json(service.config.file, None)
    assert persisted is None or persisted.get("game_dir") == original
    assert str(service.paths.game_dir) == original
    assert service.config.config["game_dir"] == original


def test_valid_game_dir_is_persisted_and_paths_updated(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    target = tmp_path / "new-game"
    result = service.settings_save({"game_dir": str(target)})

    assert Path(result["config"]["game_dir"]) == target.resolve()
    assert service.paths.game_dir == target.resolve()
    assert (target / "versions").is_dir()
    persisted = read_json(service.config.file, {})
    assert Path(persisted["game_dir"]) == target.resolve()


def test_settings_save_failure_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = make_service(tmp_path)
    original = service.config.snapshot()
    target = tmp_path / "another-game"
    calls = {"count": 0}

    def flaky_save(self: ConfigManager) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("disk full")
        # The rollback save must succeed.
        from nbss.util import atomic_write_json

        atomic_write_json(self.file, self.config)

    monkeypatch.setattr(ConfigManager, "save", flaky_save)

    with pytest.raises(LauncherError) as excinfo:
        service.settings_save({"game_dir": str(target)})
    assert excinfo.value.code == "settings_save_failed"
    assert service.config.config["game_dir"] == original["game_dir"]
    assert str(service.paths.game_dir) == original["game_dir"]
    persisted = read_json(service.config.file, {})
    assert persisted["game_dir"] == original["game_dir"]


def test_validate_game_dir_rejects_relative_and_file(tmp_path: Path) -> None:
    paths = make_paths(tmp_path)
    blocker = tmp_path / "file.bin"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(LauncherError):
        validate_game_dir(paths, Path("relative/path"))
    with pytest.raises(LauncherError):
        validate_game_dir(paths, blocker)


def test_settings_save_rejects_relative_game_dir(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    original = service.config.config["game_dir"]
    with pytest.raises(LauncherError) as excinfo:
        service.settings_save({"game_dir": "relative/minecraft"})
    assert excinfo.value.code == "bad_game_dir"
    assert service.config.config["game_dir"] == original
    assert str(service.paths.game_dir) == original


def test_atomic_write_uses_unique_temps(tmp_path: Path) -> None:
    target = tmp_path / "shared.json"
    payloads = [{"worker": index, "values": list(range(50))} for index in range(12)]
    barrier = threading.Barrier(len(payloads))
    errors: list[BaseException] = []

    def worker(payload: dict) -> None:
        try:
            barrier.wait(timeout=10)
            for _ in range(20):
                atomic_write_json(target, payload)
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(payload,)) for payload in payloads]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors
    final = read_json(target, None)
    assert final in payloads
    leftovers = [path for path in target.parent.iterdir() if ".tmp" in path.name]
    assert leftovers == []


def test_tail_text_reads_only_the_end(tmp_path: Path) -> None:
    log = tmp_path / "big.log"
    with log.open("w", encoding="utf-8", newline="\n") as fh:
        for index in range(20000):
            fh.write(f"line-{index}\n")
    tail = tail_text(log, max_lines=5)
    assert tail.splitlines() == [f"line-{19995 + i}" for i in range(5)]


def test_http_url_scheme_allowlist(tmp_path: Path) -> None:
    with pytest.raises(LauncherError) as excinfo:
        http_get_bytes("file:///C:/Windows/win.ini")
    assert excinfo.value.code == "bad_url_scheme"
    with pytest.raises(LauncherError):
        validate_http_url("data:text/plain,hello")
    with pytest.raises(LauncherError):
        validate_http_url("nbss://localhost/index.html")


def test_extraction_budget_limits() -> None:
    budget = ExtractionBudget(max_total_bytes=100, max_file_bytes=60, max_entries=5)
    with pytest.raises(LauncherError):
        budget.permit("huge.bin", 61)
    budget.permit("ok.bin", 50)
    budget.consume("ok.bin", 50)
    with pytest.raises(LauncherError):
        budget.consume("ok.bin", 51)
    ratio = ExtractionBudget()
    with pytest.raises(LauncherError):
        ratio.permit("bomb.bin", 10 * 1024 * 1024, 1024)


def test_installer_hash_verification(tmp_path: Path) -> None:
    import hashlib

    from nbss.loaders import LoaderService

    paths = make_paths(tmp_path)
    config = ConfigManager(paths)
    service = LoaderService(paths, config, EventSink(), MojangService(paths))
    jar = tmp_path / "installer.jar"
    jar.write_bytes(b"installer-bytes")
    digest = hashlib.sha256(jar.read_bytes()).hexdigest()
    assert service._verify_installer_hash(jar, "sha256", digest)
    assert not service._verify_installer_hash(jar, "sha256", "0" * 64)
    sha1 = hashlib.sha1(jar.read_bytes()).hexdigest()
    assert service._verify_installer_hash(jar, "sha1", sha1)
    assert not service._verify_installer_hash(jar, "sha1", "0" * 40)


def test_mod_toggle_refresh_are_serialized(tmp_path: Path) -> None:
    import random

    paths = make_paths(tmp_path)
    config = ConfigManager(paths)
    service = ModrinthService(paths, config, EventSink())
    index: dict = {"version": 1, "mods": {}}
    names = []
    for index_no in range(5):
        name = f"mod-{index_no}.jar"
        (paths.mods_dir / name).write_bytes(b"jar")
        names.append(name)
        index["mods"][name] = {
            "file": name,
            "projectId": f"p{index_no}",
            "title": f"Mod {index_no}",
            "enabled": True,
        }
    atomic_write_json(paths.mods_dir / INDEX_NAME, index)

    rng = random.Random(67)
    errors: list[BaseException] = []

    def worker(seed: int) -> None:
        local = random.Random(seed)
        try:
            for _ in range(40):
                current = service.list_mods()["mods"]
                entry = local.choice(current)
                service.toggle(entry["file"], local.random() < 0.5)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(seed,)) for seed in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not errors
    result = service.list_mods()
    assert result["count"] == 5
    for entry in result["mods"]:
        on_disk = (paths.mods_dir / entry["file"]).is_file()
        assert on_disk
        assert entry["enabled"] == (not entry["file"].lower().endswith(".disabled"))
    raw = json.loads((paths.mods_dir / INDEX_NAME).read_text(encoding="utf-8"))
    assert len(raw["mods"]) == 5


def test_rpc_startup_falls_back_from_unusable_game_dir(tmp_path: Path) -> None:
    from nbss.rpc import RpcServer

    data_dir = tmp_path / "data"
    runtime_dir = tmp_path / "runtime"
    data_dir.mkdir()
    runtime_dir.mkdir()
    blocker = tmp_path / "blocked-game-dir"
    blocker.write_text("not a directory", encoding="utf-8")
    atomic_write_json(data_dir / "config.json", {"game_dir": str(blocker)})

    server = RpcServer(data_dir, runtime_dir)
    try:
        expected = (data_dir / "minecraft").resolve()
        assert server.paths.game_dir.resolve() == expected
        assert server.config.config["game_dir"] == str(expected)
        assert "回退" in server.service.startup_warning
    finally:
        server.service.shutdown()
        server._executor.shutdown(wait=False)


def test_open_path_rejects_unknown_kind(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    with pytest.raises(LauncherError) as excinfo:
        service.open_path("arbitrary")
    assert excinfo.value.code == "bad_path_kind"


def test_artifact_dest_rejects_traversal_and_absolute_paths(tmp_path: Path) -> None:
    paths = make_paths(tmp_path)
    mojang = MojangService(paths)

    safe = mojang.artifact_dest("com/example/demo/1.0/demo-1.0.jar")
    assert safe.is_relative_to(paths.libraries_dir)

    for bad in ("../escape.jar", "com/../../escape.jar", "C:/Windows/win.ini", "/absolute.jar"):
        with pytest.raises(LauncherError) as excinfo:
            mojang.artifact_dest(bad)
        assert excinfo.value.code == "bad_library_path"


def test_installer_refuses_when_no_sidecar_is_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = make_paths(tmp_path)
    config = ConfigManager(paths)
    service = LoaderService(paths, config, EventSink(), MojangService(paths))
    monkeypatch.setattr(service, "_remote_hash", lambda _url: ("", ""))

    def must_not_download(*_args: object, **_kwargs: object) -> dict:
        raise AssertionError("unverified installer must not be downloaded")

    with pytest.raises(LauncherError) as excinfo:
        service._download_installer(
            "neoforge",
            "1.21.11",
            "21.11.48",
            "task",
            must_not_download,
            lambda: False,
        )
    assert excinfo.value.code == "installer_unverified"


def test_build_csp_hashes_inline_script_and_style() -> None:
    import build

    html = "<head></head><style>body{color:red}</style><script>window.x=1</script>"
    output = build.inject_csp(html)
    assert "Content-Security-Policy" in output
    assert "script-src 'sha256-" in output
    assert "style-src 'sha256-" in output
    assert "default-src 'none'" in output
