"""Prepare bundled UI assets (Noto Sans SC + Fluent UI Emoji SVGs).

Development-time helper, not part of the runtime build.  It reads the UI
sources to discover which emoji are used, extracts the matching Modern Fluent
UI Emoji SVGs from the official npm package, and creates a compact Noto Sans
SC WOFF2 subset.

Usage:
    python tools/prepare_ui_assets.py [--tarball PATH] [--font PATH]

The generated files live in frontend/assets and are shipped with the source,
so normal builds do not need network access.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import unicodedata
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
ASSETS = FRONTEND / "assets"
EMOJI_DIR = ASSETS / "emoji"
EMOJI_MAP = EMOJI_DIR / "map.json"

NPM_TARBALL = "https://registry.npmjs.org/fluentui-emoji/-/fluentui-emoji-1.3.0.tgz"
FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\NotoSansSC-VF.ttf"),
    Path(r"C:\Windows\Fonts\NotoSansSC-Regular.otf"),
    Path(r"C:\Windows\Fonts\NotoSansCJKsc-Regular.otf"),
]
# Emoji that may not appear in the three frontend files yet (empty states,
# loader badges, mods page) but should always be available.
EXTRA_EMOJI = [
    "🧵", "⚒️", "🔶", "🗑️", "🛠️", "⭐", "🔗", "🏷️", "🔔", "📥", "🧩",
    "🔁", "🟣", "🟠", "🟡", "🌐", "🧭", "🏆", "👾", "🪄", "🛰️", "📶",
    "🧪", "🧱", "🧰", "🗂️", "🛒", "🧨", "🧬", "🪐", "🔮", "🫧", "🪴",
    "🎨", "🎮", "📚", "🛡️", "⚔️", "🗡️", "🧿", "🔧", "📌", "🧷", "🪄",
]

OVERRIDES = {
    "🌍": "globe-showing-europe-africa.svg",
    "👆": "backhand-index-pointing-up-default.svg",
    "👋": "waving-hand-default.svg",
    "🧑": "person-default.svg",
    "🫡": "saluting-face.svg",
}

EMOJI_RE = re.compile(
    r"(?:[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]"
    r"(?:\uFE0F|\uFE0E)?(?:\U0001F3FB-\U0001F3FF)?"
    r"(?:\u200D[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]"
    r"(?:\uFE0F)?(?:\U0001F3FB-\U0001F3FF)?)*)"
)


def discover_emoji() -> set[str]:
    found: set[str] = set(EXTRA_EMOJI)
    for path in [FRONTEND / "index.html", FRONTEND / "app.js", FRONTEND / "style.css"]:
        text = path.read_text(encoding="utf-8")
        found.update(match.group(0) for match in EMOJI_RE.finditer(text))
    return found


def download(url: str, target: Path) -> None:
    print(f"downloading {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "NBSS67Launcher/0.1"})
    with urllib.request.urlopen(request, timeout=180) as response, target.open("wb") as handle:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            handle.write(chunk)


def emoji_name(char: str) -> str:
    try:
        import emoji  # type: ignore
    except ImportError as exc:
        raise SystemExit("请先安装开发依赖：python -m pip install -r requirements-dev.txt") from exc
    data = emoji.EMOJI_DATA.get(char) or emoji.EMOJI_DATA.get(char.replace("\ufe0f", ""))
    return (data or {}).get("en", "")


def slug_name(char: str) -> str:
    name = emoji_name(char)
    if name:
        return name.strip(":").replace("_", "-").lower()
    words = unicodedata.name(char.replace("\ufe0f", ""), "").lower().split()
    return "-".join(words)


def prepare_emoji(tarball: Path) -> None:
    EMOJI_DIR.mkdir(parents=True, exist_ok=True)
    needed = discover_emoji()
    with tarfile.open(tarball, "r:gz") as archive:
        available = {
            name.rsplit("/", 1)[-1]
            for name in archive.getnames()
            if name.startswith("package/icons/modern/") and name.endswith(".svg")
        }
        mapping: dict[str, str] = {}
        missing: list[str] = []
        for char in sorted(needed):
            slug = slug_name(char)
            candidates = [
                OVERRIDES.get(char, ""),
                f"{slug}.svg",
                f"{slug}-default.svg",
                f"{slug}-button.svg",
                f"{slug.replace('-button', '')}.svg",
            ]
            filename = next((candidate for candidate in candidates if candidate in available), "")
            if not filename:
                missing.append(f"{char!r} ({slug})")
                continue
            mapping[char] = filename
            member = f"package/icons/modern/{filename}"
            raw = archive.extractfile(member)
            if raw is None:
                missing.append(f"{char!r} ({filename})")
                continue
            (EMOJI_DIR / filename).write_bytes(raw.read())
        EMOJI_MAP.write_text(
            json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"emoji: {len(mapping)} mapped, {len(missing)} missing")
        for item in missing:
            print("  missing:", item)
        raw = archive.extractfile("package/LICENSE")
        if raw is not None:
            (EMOJI_DIR / "LICENSE.txt").write_bytes(raw.read())
        for unused in EMOJI_DIR.glob("*.svg"):
            if unused.name not in mapping.values():
                unused.unlink()


def subset_font(font: Path) -> None:
    output = ASSETS / "NotoSansSC.woff2"
    chars: set[str] = set(chr(i) for i in range(0x20, 0x7F))
    # GB2312 covers the common Simplified Chinese character set.
    for high in range(0xA1, 0xF8):
        for low in range(0xA1, 0xFF):
            try:
                chars.add(bytes([high, low]).decode("gb2312"))
            except UnicodeDecodeError:
                continue
    for start, end in [
        (0x00A0, 0x00FF), (0x2000, 0x206F), (0x20A0, 0x20CF),
        (0x2100, 0x214F), (0x2190, 0x21FF), (0x2200, 0x22FF),
        (0x25A0, 0x27BF), (0x2B00, 0x2BFF), (0x3000, 0x303F),
        (0xFF00, 0xFFEF),
    ]:
        chars.update(chr(i) for i in range(start, end + 1))
    # Include every non-ASCII character that appears in the UI sources.
    for path in [FRONTEND / "index.html", FRONTEND / "app.js", FRONTEND / "style.css"]:
        chars.update(ch for ch in path.read_text(encoding="utf-8") if ord(ch) > 0x7F)
    char_file = ASSETS / ".font-chars.txt"
    char_file.write_text("".join(sorted(chars)), encoding="utf-8")
    try:
        result = subprocess.run(
            [
                sys.executable, "-m", "fontTools.subset", str(font),
                f"--output-file={output}", "--flavor=woff2",
                f"--text-file={char_file}", "--layout-features=*", "--no-hinting",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise SystemExit(result.stderr or "font subset failed")
    finally:
        char_file.unlink(missing_ok=True)
    print(f"font: {output.name} = {output.stat().st_size / 1024 / 1024:.2f} MiB")
    license_file = ROOT / "tools" / "NotoSans-OFL.txt"
    if license_file.is_file():
        (ASSETS / "NotoSansSC-OFL.txt").write_bytes(license_file.read_bytes())
    else:
        (ASSETS / "NotoSansSC-OFL.txt").write_text(
            "Noto Sans SC is licensed under the SIL Open Font License, Version 1.1.\n"
            "https://openfontlicense.org/open-font-license-official-text/\n",
            encoding="utf-8",
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tarball", type=Path, default=None)
    parser.add_argument("--font", type=Path, default=None)
    args = parser.parse_args()
    ASSETS.mkdir(parents=True, exist_ok=True)

    tarball = args.tarball
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    if not tarball:
        temp_dir = tempfile.TemporaryDirectory(prefix="nbss-emoji-")
        tarball = Path(temp_dir.name) / "fluentui-emoji.tgz"
        download(NPM_TARBALL, tarball)
    prepare_emoji(tarball)

    font = args.font or next((path for path in FONT_CANDIDATES if path.is_file()), None)
    if not font:
        raise SystemExit("未找到 NotoSansSC 字体，请用 --font 指定")
    subset_font(font)
    if temp_dir:
        temp_dir.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
