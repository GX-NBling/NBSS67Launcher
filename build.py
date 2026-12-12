from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
RUNTIME = BUILD / "runtime"
ASSETS = ROOT / "shell" / "assets"
RELEASE = ROOT / "release"
APP_NAME = "NBSS67 Launcher.exe"
ICON_SIZE = 256


def _configure_stdio() -> None:
    """Keep emoji build logs from crashing on legacy Windows code pages."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, OSError, ValueError):
            pass


_configure_stdio()

RELEASE_FILES = (
    APP_NAME,
    "SHA256SUMS.txt",
    "README.md",
    "LICENSE",
    "NotoSansSC-OFL.txt",
    "Emoji-MIT.txt",
)


def log(message: str) -> None:
    print(f"\n=== {message} ===", flush=True)


def fail(message: str) -> None:
    print(f"\n[BUILD FAILED] {message}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def run(command: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    printable = " ".join(f'"{part}"' if " " in str(part) else str(part) for part in command)
    print(f"> {printable}", flush=True)
    result = subprocess.run([str(part) for part in command], cwd=str(cwd) if cwd else None, env=env)
    if result.returncode != 0:
        fail(f"命令失败（退出代码 {result.returncode}）：{printable}")


def find_tool(name: str, extra: list[Path] | None = None, env_var: str = "") -> Path | None:
    if env_var:
        explicit = os.environ.get(env_var, "").strip()
        if explicit:
            candidate = Path(explicit)
            if candidate.is_file():
                return candidate
            fail(f"{env_var} 指向的文件不存在：{explicit}")
    found = shutil.which(name)
    if found:
        return Path(found)
    for candidate in extra or []:
        if candidate.is_file():
            return candidate
    return None


def read_version() -> str:
    text = (ROOT / "core" / "nbss" / "__init__.py").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return "0.1.0"


def clean() -> None:
    log("清理旧的构建产物与 release 暂存目录")
    for path in (
        BUILD / "runtime",
        BUILD / "java-classes",
        BUILD / "pyinstaller",
        BUILD / "pyinstaller-work",
        BUILD / "nbss-core.spec",
    ):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    if RELEASE.exists():
        shutil.rmtree(RELEASE, ignore_errors=True)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    ASSETS.mkdir(parents=True, exist_ok=True)
    RELEASE.mkdir(parents=True, exist_ok=True)


def generate_icon() -> None:
    log("生成应用图标（蓝紫渐变 + ⛏️）")
    from PIL import Image, ImageDraw, ImageFont

    size = ICON_SIZE
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pixels = image.load()
    stops = [(0.0, (56, 97, 255)), (0.5, (109, 74, 255)), (1.0, (196, 74, 255))]
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            for index in range(len(stops) - 1):
                a, color_a = stops[index]
                b, color_b = stops[index + 1]
                if a <= t <= b:
                    k = (t - a) / (b - a) if b > a else 0
                    color = tuple(round(color_a[i] + (color_b[i] - color_a[i]) * k) for i in range(3))
                    break
            else:
                color = stops[-1][1]
            pixels[x, y] = (*color, 255)

    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle((6, 6, size - 7, size - 7), radius=58, fill=255)
    image.putalpha(mask)

    # ImageDraw 在 RGBA 模式下是直接替换像素，用半透明 fill 画装饰会挖穿渐变。
    # 因此描边与两个光斑先画到独立图层，再整体与底色合成。
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    overlay_draw = ImageDraw.Draw(overlay)
    overlay_draw.rounded_rectangle((7, 7, size - 8, size - 8), radius=57,
                                   outline=(210, 205, 255, 120), width=2)
    overlay_draw.ellipse((28, 22, 150, 144), fill=(255, 255, 255, 18))
    overlay_draw.ellipse((140, 150, 240, 250), fill=(255, 140, 255, 16))
    image = Image.alpha_composite(image, overlay)

    draw = ImageDraw.Draw(image)
    font_path = Path(r"C:\Windows\Fonts\seguiemj.ttf")
    if font_path.is_file():
        font = ImageFont.truetype(str(font_path), 150)
        text = "⛏️"
        try:
            box = draw.textbbox((0, 0), text, font=font, embedded_color=True)
        except TypeError:
            box = draw.textbbox((0, 0), text, font=font)
        width = box[2] - box[0]
        height = box[3] - box[1]
        origin = (size / 2 - width / 2 - box[0], size / 2 - height / 2 - box[1] + 3)
        # 彩色 emoji 不能通过 fill 着色，先把字形画到独立图层，
        # 再用它的 alpha 通道生成真正的深色投影，避免出现第二个半透明镐子。
        glyph = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ImageDraw.Draw(glyph).text(origin, text, font=font, embedded_color=True)
        shadow = Image.new("RGBA", (size, size), (10, 4, 30, 0))
        shadow.putalpha(glyph.getchannel("A").point(lambda alpha: alpha * 35 // 100))
        image.alpha_composite(shadow, dest=(3, 4))
        image.alpha_composite(glyph)
    else:
        draw.ellipse((82, 82, 174, 174), fill=(255, 255, 255, 230))

    (ASSETS / "icon.rgba").write_bytes(image.tobytes())
    image.save(
        ASSETS / "icon.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"icon.rgba={len(image.tobytes())} bytes", flush=True)


EMOJI_PATTERN = re.compile(
    r"(?:[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]"
    r"(?:\uFE0F|\uFE0E)?(?:\U0001F3FB-\U0001F3FF)?"
    r"(?:\u200D[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]"
    r"(?:\uFE0F)?(?:\U0001F3FB-\U0001F3FF)?)*)"
)


def inject_csp(html: str) -> str:
    """Attach a build-time CSP whose hashes match the inlined CSS/JS."""
    style = re.search(r"<style>(.*?)</style>", html, re.S)
    script = re.search(r"<script>(.*?)</script>", html, re.S)
    if not style or not script:
        fail("无法为内联 CSS/JavaScript 生成 CSP hash")
    style_hash = base64.b64encode(hashlib.sha256(style.group(1).encode("utf-8")).digest()).decode("ascii")
    script_hash = base64.b64encode(hashlib.sha256(script.group(1).encode("utf-8")).digest()).decode("ascii")
    policy = (
        "default-src 'none'; "
        f"script-src 'sha256-{script_hash}'; "
        f"style-src 'sha256-{style_hash}'; "
        "img-src data: https://cdn.modrinth.com; font-src data:; connect-src 'none'; "
        "base-uri 'none'; form-action 'none'"
    )
    meta = f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
    return html.replace("<head>", "<head>\n" + meta, 1)


def build_frontend() -> None:
    log("内联前端 HTML / CSS / JavaScript / Noto Sans / FluentUI Emoji")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "frontend" / "style.css").read_text(encoding="utf-8")
    script = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
    if "/*__STYLE__*/" not in html or "/*__SCRIPT__*/" not in html:
        fail("frontend/index.html 缺少内联占位符")
    if "/*__FONT_FACE__*/" not in css or "/*__EMOJI_CSS__*/" not in css:
        fail("frontend/style.css 缺少字体 / Emoji 占位符")
    if "</style" in css.lower():
        fail("frontend/style.css 中包含 </style>，无法安全内联")
    if "</script" in script.lower():
        fail("frontend/app.js 中包含 </script>，无法安全内联")

    asset_dir = ROOT / "frontend" / "assets"
    emoji_dir = asset_dir / "emoji"
    font_path = asset_dir / "NotoSansSC.woff2"
    map_path = emoji_dir / "map.json"
    if not font_path.is_file():
        fail("缺少 frontend/assets/NotoSansSC.woff2，请先运行 tools/prepare_ui_assets.py")
    if not map_path.is_file():
        fail("缺少 frontend/assets/emoji/map.json，请先运行 tools/prepare_ui_assets.py")

    emoji_map: dict[str, str] = json.loads(map_path.read_text(encoding="utf-8"))
    missing = sorted({match.group(0) for match in EMOJI_PATTERN.finditer(html + "\n" + css + "\n" + script)} - set(emoji_map))
    if missing:
        fail("以下 Emoji 没有 FluentUI 资源映射：" + " ".join(missing))

    font_data = base64.b64encode(font_path.read_bytes()).decode("ascii")
    font_face = (
        "@font-face{\n"
        "  font-family:'Noto Sans SC';\n"
        "  font-style:normal;\n"
        "  font-weight:100 900;\n"
        "  font-display:swap;\n"
        f"  src:url(data:font/woff2;base64,{font_data}) format('woff2');\n"
        "}\n"
    )

    rules: list[str] = []
    missing_files: list[str] = []
    for char, filename in emoji_map.items():
        svg_path = emoji_dir / filename
        if not svg_path.is_file():
            missing_files.append(f"{char} -> {filename}")
            continue
        svg = base64.b64encode(svg_path.read_bytes()).decode("ascii")
        quoted = json.dumps(char, ensure_ascii=False)
        rules.append(
            f".emoji[data-emoji={quoted}]{{background-image:url(\"data:image/svg+xml;base64,{svg}\");color:transparent}}"
        )
    if missing_files:
        fail("FluentUI Emoji SVG 缺失：" + ", ".join(missing_files[:8]))
    emoji_css = "\n".join(rules) + "\n"

    css = css.replace("/*__FONT_FACE__*/", font_face).replace("/*__EMOJI_CSS__*/", emoji_css)
    html = html.replace("/*__STYLE__*/", css).replace("/*__SCRIPT__*/", script)
    html = inject_csp(html)
    (ASSETS / "ui.html").write_text(html, encoding="utf-8")
    print(
        f"ui.html={len(html.encode('utf-8'))} bytes · emoji={len(rules)} · "
        f"font={font_path.stat().st_size / 1024 / 1024:.2f} MiB",
        flush=True,
    )


def build_fetcher() -> None:
    log("构建 Go 并发下载组件")
    go = find_tool(
        "go",
        [Path(r"C:\Program Files\Go\bin\go.exe")],
        env_var="NBSS67_GO",
    )
    if not go:
        fail("找不到 go，可在 PATH 中配置 Go 1.22+，或设置 NBSS67_GO 指向 go.exe")
    target = RUNTIME / "fetcher" / "nbss-fetch.exe"
    target.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CGO_ENABLED"] = "0"
    run([str(go), "build", "-trimpath", "-ldflags", "-s -w", "-o", str(target), "."],
        cwd=ROOT / "fetcher", env=env)
    print(f"nbss-fetch.exe={target.stat().st_size} bytes", flush=True)


def build_helper() -> None:
    log("构建 C++ Windows 进程/硬件助手")
    gxx = find_tool("g++", env_var="NBSS67_GXX")
    if not gxx:
        fail("找不到 g++（MinGW-w64），可在 PATH 中配置，或设置 NBSS67_GXX 指向 g++.exe")
    target = RUNTIME / "native" / "nbss-helper.exe"
    target.parent.mkdir(parents=True, exist_ok=True)
    run([
        str(gxx), "-O2", "-std=c++17", "-static", "-s", "-municode",
        str(ROOT / "native" / "nbss_helper.cpp"),
        "-o", str(target), "-ladvapi32",
    ])
    print(f"nbss-helper.exe={target.stat().st_size} bytes", flush=True)


def build_java() -> None:
    log("构建 Java 启动引导")
    javac = find_tool("javac", env_var="NBSS67_JAVAC")
    jar = find_tool("jar", env_var="NBSS67_JAR")
    if not javac or not jar:
        fail("找不到 javac/jar，请安装 JDK 21（或更新版本），或设置 NBSS67_JAVAC / NBSS67_JAR")
    classes = BUILD / "java-classes"
    classes.mkdir(parents=True, exist_ok=True)
    target = RUNTIME / "java" / "nbss-bootstrap.jar"
    target.parent.mkdir(parents=True, exist_ok=True)
    run([
        str(javac), "--release", "8", "-Xlint:-options", "-encoding", "UTF-8",
        "-d", str(classes), str(ROOT / "java-bootstrap" / "src" / "nbss" / "bootstrap" / "Main.java"),
    ])
    run([str(jar), "--create", "--file", str(target),
         "--main-class", "nbss.bootstrap.Main", "-C", str(classes), "."])
    print(f"nbss-bootstrap.jar={target.stat().st_size} bytes", flush=True)


def build_python_core() -> None:
    log("打包 Python 核心运行时（PyInstaller onedir）")
    dist = BUILD / "pyinstaller"
    work = BUILD / "pyinstaller-work"
    spec = BUILD / "nbss-core.spec"
    command = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onedir", "--console",
        "--name", "nbss-core",
        "--distpath", str(dist),
        "--workpath", str(work),
        "--specpath", str(BUILD),
        "--paths", str(ROOT / "core"),
        "--log-level", "WARN",
        str(ROOT / "core" / "nbss_main.py"),
    ]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    run(command, env=env)
    source = dist / "nbss-core"
    if not (source / "nbss-core.exe").is_file():
        fail("PyInstaller 没有生成 nbss-core.exe")
    target = RUNTIME / "python"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
    size = sum(path.stat().st_size for path in target.rglob("*") if path.is_file())
    print(f"python runtime={size / 1024 / 1024:.1f} MiB", flush=True)
    if spec.exists():
        spec.unlink()


def self_test_python() -> None:
    log("运行 Python 运行时自检")
    exe = RUNTIME / "python" / "nbss-core.exe"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [str(exe), "--self-test", "--runtime-dir", str(RUNTIME)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=120,
    )
    output = result.stdout.decode("utf-8", "replace")
    print(output, flush=True)
    if result.returncode != 0:
        fail("Python 运行时自检失败")


def build_payload() -> None:
    log("制作运行时 payload.zip")
    if not (RUNTIME / "python" / "nbss-core.exe").is_file():
        fail("运行时缺少 python/nbss-core.exe")
    for required in (
        RUNTIME / "fetcher" / "nbss-fetch.exe",
        RUNTIME / "native" / "nbss-helper.exe",
        RUNTIME / "java" / "nbss-bootstrap.jar",
    ):
        if not required.is_file():
            fail(f"运行时缺少组件：{required.relative_to(ROOT)}")
    payload = ASSETS / "payload.zip"
    count = 0
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(RUNTIME.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(RUNTIME).as_posix()
            archive.write(path, relative)
            count += 1
    digest = hashlib.sha256(payload.read_bytes()).hexdigest()
    (ASSETS / "payload_hash.txt").write_text(digest, encoding="ascii")
    info = BUILD / "payload-info.txt"
    info.write_text(
        f"files={count}\nsize={payload.stat().st_size}\nsha256={digest}\n",
        encoding="utf-8",
    )
    print(f"payload.zip={payload.stat().st_size / 1024 / 1024:.1f} MiB, {count} files", flush=True)
    print(f"sha256={digest}", flush=True)


def msvc_environment() -> dict[str, str]:
    env = os.environ.copy()
    candidates = [
        Path(os.environ.get("NBSS67_VCVARS", "")),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Auxiliary\Build\vcvars64.bat"),
    ]
    vcvars = next((path for path in candidates if str(path) and path.is_file()), None)
    if not vcvars and os.environ.get("NBSS67_VCVARS", "").strip():
        fail("NBSS67_VCVARS 指向的文件不存在：" + os.environ["NBSS67_VCVARS"])
    if not vcvars:
        print("未找到 vcvars64.bat，将直接使用当前环境中的 MSVC 工具链", flush=True)
        return env
    print(f"加载 MSVC 环境：{vcvars}", flush=True)
    env_file = BUILD / "vcvars-env.txt"
    batch_file = BUILD / "vcvars-env.bat"
    batch_file.write_text(
        "@echo off\r\n"
        f'call "{vcvars}" >nul\r\n'
        f'set > "{env_file}"\r\n',
        encoding="mbcs",
        newline="",
    )
    result = subprocess.run(["cmd", "/c", str(batch_file)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode != 0 or not env_file.is_file():
        fail("vcvars64.bat 初始化失败")
    for line in env_file.read_text(encoding="mbcs", errors="replace").splitlines():
        key, sep, value = line.partition("=")
        if sep and key:
            env[key] = value
    return env


def package_release(built: Path) -> None:
    log("生成干净发布目录 release/（exe + 校验和 + README + 许可证）")
    sources = {
        "README.md": ROOT / "README.md",
        "LICENSE": ROOT / "LICENSE",
        "NotoSansSC-OFL.txt": ROOT / "frontend" / "assets" / "NotoSansSC-OFL.txt",
        "Emoji-MIT.txt": ROOT / "frontend" / "assets" / "emoji" / "LICENSE.txt",
    }
    for name, source in sources.items():
        if not source.is_file():
            fail(f"发布所需文件缺失：{source.relative_to(ROOT)}")
    RELEASE.mkdir(parents=True, exist_ok=True)
    target = RELEASE / APP_NAME
    shutil.copy2(built, target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (RELEASE / "SHA256SUMS.txt").write_text(f"{digest}  {APP_NAME}\n", encoding="ascii")
    for name, source in sources.items():
        shutil.copy2(source, RELEASE / name)

    forbidden = {"data", "config.json", "logs", "saves", "minecraft", "java", "webview2"}
    entries = [path.name for path in RELEASE.iterdir()]
    leaked = sorted(forbidden.intersection(entries))
    if leaked:
        fail("发布目录包含禁止项：" + ", ".join(leaked))
    missing = sorted(set(RELEASE_FILES) - set(entries))
    unexpected = sorted(set(entries) - set(RELEASE_FILES))
    if missing:
        fail("发布目录缺少文件：" + ", ".join(missing))
    if unexpected:
        fail("发布目录包含未列入清单的文件：" + ", ".join(unexpected))
    print(f"release exe={target.stat().st_size / 1024 / 1024:.1f} MiB", flush=True)
    print(f"sha256={digest}", flush=True)


def build_shell() -> None:
    log("构建 Rust 外壳（单文件 exe）")
    cargo = find_tool("cargo", [Path.home() / ".cargo" / "bin" / "cargo.exe"], env_var="NBSS67_CARGO")
    if not cargo:
        fail("找不到 cargo，请安装 Rust 工具链，或设置 NBSS67_CARGO 指向 cargo.exe")
    env = msvc_environment()
    env["CARGO_TERM_COLOR"] = "always"
    run([str(cargo), "build", "--release", "--manifest-path", str(ROOT / "shell" / "Cargo.toml")], env=env)
    built = ROOT / "shell" / "target" / "release" / "nbss67-launcher.exe"
    if not built.is_file():
        fail("Rust 构建没有生成 nbss67-launcher.exe")
    package_release(built)


def main() -> None:
    started = time.perf_counter()
    version = read_version()
    print(f"NBSS67 Launcher build · version {version}", flush=True)
    clean()
    build_frontend()
    generate_icon()
    build_fetcher()
    build_helper()
    build_java()
    build_python_core()
    self_test_python()
    build_payload()
    build_shell()
    print(f"\n完成，用时 {time.perf_counter() - started:.1f}s", flush=True)
    print(f"发布输出：{RELEASE}", flush=True)


if __name__ == "__main__":
    main()
