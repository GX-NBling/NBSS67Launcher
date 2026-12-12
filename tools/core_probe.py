from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "build" / "runtime" / "python" / "nbss-core.exe"
RUNTIME = ROOT / "build" / "runtime"
DATA = ROOT / "build" / "probe-data"
LOG = ROOT / "build" / "core-probe.log"

seq = 1
lock = threading.Lock()
responses: dict[int, dict] = {}
events: list[dict] = []
lines: list[str] = []


def reader(proc: subprocess.Popen[str]) -> None:
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip("\n")
        lines.append(line)
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and "id" in payload and "ok" in payload:
            with lock:
                responses[int(payload["id"])] = payload
        elif isinstance(payload, dict) and "event" in payload:
            events.append(payload)
            if payload.get("event") in ("state", "task", "toast", "java_installed", "core_exit"):
                print("EVENT", json.dumps(payload, ensure_ascii=False), flush=True)


def send(proc: subprocess.Popen[str], method: str, params: dict | None = None) -> int:
    global seq
    request_id = seq
    seq += 1
    payload = {"id": request_id, "method": method, "params": params or {}}
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    return request_id


def wait(request_id: int, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with lock:
            if request_id in responses:
                return responses[request_id]
        time.sleep(0.05)
    raise TimeoutError(f"request {request_id} timed out")


def main() -> int:
    if not CORE.is_file():
        print(f"missing: {CORE}（请先运行 python build.py）", flush=True)
        return 1
    DATA.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        [str(CORE), "--data-dir", str(DATA), "--runtime-dir", str(RUNTIME)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )
    assert proc.stderr is not None
    threading.Thread(target=lambda: [print("STDERR", line.rstrip(), flush=True) for line in proc.stderr], daemon=True).start()
    threading.Thread(target=reader, args=(proc,), daemon=True).start()
    time.sleep(0.6)

    init_id = send(proc, "init")
    init = wait(init_id, 60)
    print("INIT ok=%s java=%s selected=%s" % (
        init.get("ok"),
        len((init.get("result") or {}).get("java", {}).get("runtimes", [])),
        ((init.get("result") or {}).get("config") or {}).get("selected_version"),
    ), flush=True)

    start = time.time()
    launch_id = send(proc, "launch", {"version_id": "1.21.11", "username": "Probe", "memory_mb": 2048})
    try:
        result = wait(launch_id, 180)
        print("LAUNCH_RESPONSE", json.dumps(result, ensure_ascii=False), flush=True)
    except TimeoutError as exc:
        print("LAUNCH_TIMEOUT", exc, flush=True)
        result = {}

    running = False
    if result.get("ok"):
        deadline = time.time() + 20
        while time.time() < deadline:
            status_id = send(proc, "game_status")
            status = wait(status_id, 10)
            running = bool((status.get("result") or {}).get("running"))
            if running:
                break
            time.sleep(0.5)
        print("GAME_RUNNING", running, flush=True)
        time.sleep(15)
        print("GAME_LOG_LINES", sum(1 for e in events if e.get("event") == "log" and e.get("source") == "game"), flush=True)
        stop_id = send(proc, "stop_game")
        print("STOP", json.dumps(wait(stop_id, 30), ensure_ascii=False), flush=True)
        time.sleep(3)
    print("TOTAL_EVENTS", len(events), "ELAPSED", round(time.time() - start, 1), flush=True)
    print("STATE_EVENTS", json.dumps([e for e in events if e.get("event") == "state"], ensure_ascii=False), flush=True)
    print("GAME_LOGS", json.dumps([e.get("line") for e in events if e.get("event") == "log" and e.get("source") == "game"][:12], ensure_ascii=False), flush=True)
    try:
        shutdown_id = send(proc, "shutdown")
        wait(shutdown_id, 15)
    except Exception:
        pass
    time.sleep(0.5)
    if proc.poll() is None:
        proc.terminate()
    LOG.write_text("\n".join(lines), encoding="utf-8")
    print("WROTE", LOG, flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
