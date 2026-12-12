# NBSS67 Launcher

一款用六种编程语言共同实现的 **Windows 免安装 Minecraft 启动器**。界面采用蓝紫渐变、内嵌 Noto Sans SC 字体与 FluentUI Emoji 图标，支持离线账号、原版游戏安装、Forge / Fabric / NeoForge 加载器、Modrinth 在线模组管理、Java 检测/下载与游戏进程监管。

> 当前版本：`0.1.1` · 测试环境：Windows 10 Pro for Workstations 26H2 (build 26300) · 本项目不附带任何 Mojang 游戏文件或 Java 运行时。

## 功能

- 🎮 **原版 Minecraft**：读取 Mojang 官方 `version_manifest_v2.json`，安装正式版/快照、客户端、依赖库、资源与 natives。
- 🧵 **模组加载器**：在线查询并安装 **Fabric、Forge、NeoForge**，自动合并 `inheritsFrom` 版本 JSON、补齐库与参数，支持安装后直接启动。
- 🧩 **Modrinth 模组工坊**：按目标游戏版本与加载器搜索、分页浏览、安装、递归安装必需依赖、启用/禁用、删除；已安装列表同步显示版本、大小与兼容性标记。
- 👤 **离线模式**：玩家名生成离线 UUID，不进行 Microsoft 登录，不上传账号信息。
- ☕ **Java 管理**：自动扫描注册表、PATH、常见安装目录与 `data/java`；缺少 Java 时提示用户，确认后才从 Adoptium 下载 Temurin JRE。
- 🚀 **启动与监管**：Java bootstrap 校验启动计划与 classpath 后启动游戏；C++ helper 用 Job Object 监管进程树，关闭启动器会结束游戏。
- 📜 **控制台**：实时显示启动器、bootstrap 与游戏日志，并解析 Minecraft 的 log4j XML 控制台输出；支持复制、清空、自动滚动与打开日志目录。
- 🧰 **版本库/设置**：版本浏览与搜索、安装/启动、加载器管理、游戏目录、内存、Java 模式、玩家名与自动下载开关。
- 🎨 **新界面**：主页、版本库、模组工坊、控制台、设置五个页面；Noto Sans SC 与 91 个 FluentUI Emoji SVG 在构建时以 data URI 内联，不依赖系统 emoji 字体。
- 📦 **免安装**：单文件 exe；运行时组件嵌入 exe，首次启动解压到 `data/runtime/<payload-hash>`；数据默认放在 exe 旁的 `data`。

## 六语言分工

| 语言 | 位置 | 职责 |
| --- | --- | --- |
| **Rust** | `shell/` | wry/tao 原生窗口、WebView2 宿主、`nbss://` 自定义协议加载 UI、payload 解压、Python 子进程与 stdio JSON IPC、单实例、窗口状态、文件/文件夹选择 |
| **JavaScript** | `frontend/` | 单页 UI、页面/任务/日志/设置、模组与加载器交互、mock 数据预览、通过 `window.ipc` 与 Rust 通信 |
| **Python** | `core/nbss/` | 核心业务：配置、Mojang 元数据、加载器安装、Modrinth 搜索/依赖/索引、安装计划、下载调度、Java 管理、启动计划、事件/RPC、自检；由 PyInstaller 打包进 exe |
| **Go** | `fetcher/` | 高并发下载、SHA-1/SHA-256 校验、断点/已有文件跳过、natives 解压 |
| **Java** | `java-bootstrap/` | 读取启动计划、校验 Java/classpath、启动 Minecraft、转发控制台输出 |
| **C++** | `native/nbss_helper.cpp` | Windows 硬件探测、Job Object 进程树监管 |

数据流：

```
Rust 外壳 / WebView2 (HTML + CSS + JS + 内嵌字体/Emoji)
        │  window.ipc.postMessage / evaluate_script
        ▼
Python 核心（PyInstaller onedir，嵌入 exe）
        ├── Go fetcher      （下载 / 校验 / natives）
        ├── Java bootstrap  （启动 Minecraft）
        └── C++ helper      （硬件 / 进程监管）
```

加载器安装流程：

- **Fabric**：读取官方 meta 的 loader profile，直接生成版本 JSON 并下载库。
- **Forge / NeoForge**：先取得 installer 的 `.sha256`/`.sha1`（官方或可用镜像）并完成下载前后校验，再在游戏目录执行 `--installClient`；NeoForge 在官方 Maven 不可达时可通过 BMCLAPI 预取依赖并以 `--offline` 运行 installer，但 installer 本体的 sidecar 仍必须可用，否则失败关闭。
- **启动**：按 `inheritsFrom` 继承父版本客户端 jar、资源与日志配置；子版本库按 `group:artifact[:classifier]` 去重，子项覆盖父项。

## 构建

### 环境要求

- Windows 10/11 x64，已安装 **Microsoft Edge WebView2 Runtime**（Windows 11 通常自带）。
- **Python 3.12+**，并安装：
  ```powershell
  python -m pip install -r requirements-build.txt
  ```
- **Rust stable 1.92+**（wry 0.58 / tao 0.38 / rfd 0.18 的要求）。
- **Visual Studio 2022 Build Tools**，包含“使用 C++ 的桌面开发”/MSVC。
- **Go 1.22+**。
- **MinGW-w64 g++**（用于编译 C++ helper）。
- **JDK 21**（`javac` / `jar`；bootstrap 使用 `--release 8` 编译，可运行在 Java 8+）。

`build.py` 会优先从 `PATH` 查找工具，并提供 `D:\Dev` 下的常见路径回退。可用 `NBSS67_VCVARS` 指定 `vcvars64.bat` 的路径。

### 一键构建

```powershell
python build.py
```

构建流程：

1. 内联 `frontend/index.html`、`style.css`、`app.js` 到 `shell/assets/ui.html`，并把 `frontend/assets/logo.png`、`frontend/assets/NotoSansSC.woff2` 与 FluentUI Emoji SVG 注入为 data URI；
2. 用 Pillow 把 `frontend/assets/logo.png` 缩放为 `icon.rgba` / `icon.ico`；
3. 构建 Go fetcher、C++ helper、Java bootstrap；
4. PyInstaller 打包 Python 核心（onedir），运行 Python 自检；
5. 压缩运行时为 `shell/assets/payload.zip` 并写入 SHA-256；
6. 用 MSVC 环境编译 Rust 外壳，并把发布文件整理到：
   ```text
   release/
     NBSS67 Launcher.exe
     SHA256SUMS.txt
     README.md
     LICENSE
     NotoSansSC-OFL.txt
     Emoji-MIT.txt
   ```

构建产物信息写入 `build/payload-info.txt`。每次构建会清理 `build/runtime/` 与旧 `release/`。

发布目录不包含 `data`、`config.json`、日志、存档、游戏文件或 JRE。exe 的 SHA-256 记录在 `release/SHA256SUMS.txt`。

### UI 资源维护

`frontend/assets/` 已包含构建所需 Logo、字体与 Emoji 文件，普通构建**不需要联网**。修改界面中使用的 emoji 后，可先安装开发依赖再运行：

```powershell
python -m pip install -r requirements-dev.txt
python tools/prepare_ui_assets.py
```

该脚本扫描前端源码，从 npm `fluentui-emoji@1.3.0` 提取 Modern 风格 SVG，并从本机 `C:\Windows\Fonts\NotoSansSC-VF.ttf` 生成子集化 WOFF2。字体与 Emoji 的许可证文本分别位于 `frontend/assets/NotoSansSC-OFL.txt` 和 `frontend/assets/emoji/LICENSE.txt`。

### 开发调试

设置环境变量 `NBSS67_REMOTE_DEBUG_PORT=9222` 后启动 exe，可为 WebView2 打开仅监听本机的 Chrome DevTools Protocol 端口，便于检查页面与 RPC 状态；正常使用无需设置。浏览器直接打开 `frontend/index.html` 时会启用 mock 数据预览。

### 持续集成

`.github/workflows/tests.yml` 在 `windows-latest` 上安装 `requirements-test.txt` 并运行 `pytest`，用于保护现有的 16 项回归测试。

## 运行与数据目录

直接运行：

```text
release\NBSS67 Launcher.exe
```

首次运行会把内嵌运行时释放到：

```text
data\runtime\<payload-sha256-前16位>\
  python\nbss-core.exe
  fetcher\nbss-fetch.exe
  native\nbss-helper.exe
  java\nbss-bootstrap.jar
```

默认目录：

| 路径 | 内容 |
| --- | --- |
| `data/config.json` | 玩家名、版本、内存、Java、窗口设置 |
| `data/minecraft/` | 标准 `.minecraft` 布局，可与其它启动器共享 |
| `data/minecraft/mods/` | 全局模组目录；`.nbss-mods.json` 记录来源、版本与启停状态 |
| `data/java/` | 启动器下载的 JRE |
| `data/cache/` | 版本清单、资源索引、启动计划等缓存 |
| `data/logs/` | `shell.log`、`core.log`、`core-stderr.log`、`game-*.log` |
| `data/webview2/` | WebView2 用户数据（缓存、Cookie 等） |
| `data/window.json` | 窗口大小与最大化状态 |

- 如果 exe 所在目录不可写，自动回退到 `%LOCALAPPDATA%\NBSS67Launcher`。
- 可用环境变量 `NBSS67_DATA_DIR` 显式指定数据目录。
- 删除 `data/` 即可恢复首次启动状态；删除整个目录即可卸载（无注册表项、无系统服务）。

## 版本、加载器与模组

- 支持范围：**原版 + Fabric / Forge / NeoForge + Modrinth 模组**；暂不支持 Quilt、OptiFine、CurseForge 与整合包导入。
- 加载器安装成功后会在版本目录写入 `nbss-install.json` 标记；主页与版本库可直接选择该版本启动。
- 模组统一安装到全局 `data/minecraft/mods/`，安装时按目标游戏版本与加载器向 Modrinth 请求匹配版本，并递归安装 `required` 依赖。
- 已安装模组可在线启用/禁用（`.jar` ↔ `.jar.disabled`）和删除；手动放入的 `.jar` 也会被识别为“本地文件”并显示兼容性标记。
- 全局模组目录意味着一套模组会服务所有版本；切换版本时请禁用不兼容模组，界面会以“⚠️ 目标不匹配”提示。
- **Minecraft 1.21.11 + Fabric 0.20.1 / Forge 61.2.5 / NeoForge 21.11.48** 曾在安装器强制哈希校验加入前完成安装与启动测试；Fabric + Sodium 0.8.15 在 Java 25 下可正常进入标题界面。严格校验后的复验边界见“测试记录”。
- 最新正式版 **26.3** 需要 **Java 25**；启动器不会在未经用户点击的情况下下载 JRE。本次测试复用了本机已有的 Temurin JRE 25，未额外下载，也未进行 26.3 安装测试。
- 离线账号的 Realms/账号属性请求会失败，控制台里出现 `Failed to fetch user properties`、`Failed to fetch Realms feature flags` 等日志属于离线模式的预期现象，不影响单人游戏。

## 安全与实现细节

- **Zip Slip 防护**：Rust 使用 `zip::read::ZipFile::enclosed_name()`；Python 解压 JRE 时校验目标路径必须位于临时目录内，并带有路径穿越自检。
- **进程树监管**：C++ helper 用 `CREATE_SUSPENDED` + Job Object `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 管理 Java bootstrap 与 Minecraft；关闭启动器会清理整个进程树。
- **单实例**：命名互斥量防止重复启动；再次运行会聚焦已有窗口。
- **无账号凭据**：仅保存玩家名；不保存 Microsoft 令牌或密码。
- **下载校验**：Go fetcher 支持 SHA-1/SHA-256，已存在的文件校验通过后跳过；安装标记 `nbss-install.json` 用于快速判断完整性。
- **本地 UI 协议**：4.4 MB 的 `ui.html` 通过 `nbss://` 自定义协议加载，避开 WebView2 `NavigateToString` 的约 2 MB 限制；协议仅提供内嵌页面，不暴露本地文件。
- **离线可预览 UI**：在普通浏览器中打开 `frontend/index.html` 时，如果没有 `window.ipc`，前端会启用 mock 数据，便于调整界面。

## 测试记录

2026-12-07 至 2026-12-12，在本机完成：

- Python 源码 `compileall` 通过；PyInstaller 运行时自检 **34 项全部通过**（配置、Java 版本解析、规则、内存、zip 嵌套/扁平/路径穿越、加载器合并、模组文件名安全、游戏输出读取、组件存在性与硬件探测）。
- pytest 回归套件 **16 项全部通过**（配置目录事务与回滚、启动目录回退、模组并发、原子写并发、日志尾部读取、URL scheme、解压预算、安装器哈希与 sidecar 缺失拒绝、库路径 containment、路径枚举、CSP 哈希）。
- 全流程 `python build.py` 成功；`release/` 仅包含 exe、`SHA256SUMS.txt`、`README.md`、`LICENSE` 与两份字体/Emoji 许可证；CSP 内联脚本/样式哈希复算一致。
- Chrome headless 对 1180×760 与 960×620 做布局与交互检查：无横向溢出、无控制台错误；键盘可打开版本详情、选择 Java；模态框具备名称、焦点陷阱与关闭后焦点恢复；删除确认文案无 HTML 标签注入。
- 通过 `NBSS67_REMOTE_DEBUG_PORT` 对 `release/NBSS67 Launcher.exe` 做真实 WebView2 复核：页面在 `http://nbss.localhost/index.html` 正常加载（自定义协议导航未被 allowlist 误拦），60 个版本渲染；键盘 Enter 打开 26.3 详情，Java 行 Enter 选择，内存滑块方向键将 `aria-valuetext` 更新为 GB，导航 `aria-current` 正确；模态框有名称、焦点陷阱、背景 `inert`、Escape 关闭；控制台无错误。渲染截图采样：启动按钮主标签 ≥5.4:1、副标签 ≥4.6:1、`--dim` 文本 ≥6.1:1。
- 最终 `ui.html` 为 4,418,366 字节；`release/NBSS67 Launcher.exe` 的 WebView2 冷启动两次：DOMContentLoaded 196ms、load 740–780ms、首次内容绘制 1.35s / 3.47s；重载 DOMContentLoaded 188–248ms、load 237–301ms、首次内容绘制 0.54–0.64s（本机 Edge 159，未覆盖低端机；首次绘制波动主要来自 WebView2 冷启动）。
- Go fetcher `go vet` 通过，构建成功；manifest 下载任务冒烟测试成功。
- C++ helper 构建成功，`probe` 返回正确硬件 JSON。
- Java bootstrap `javac --release 8` 编译成功。
- Rust 外壳 `cargo build --release` 成功；单文件 exe 启动、单实例聚焦、首次释放运行时正常。
- **加载器**：Fabric 0.20.1、Forge 61.2.5、NeoForge 21.11.48 曾在安装器强制哈希校验加入前完成安装并启动到标题界面；Forge 官方 `.sha256` 已核对。加入严格校验后，Forge/NeoForge 安装器必须取得官方 `.sha1/.sha256`；本机无法直连 `maven.neoforged.net`，NeoForge 严格校验路径未做端到端复验（BMCLAPI 当前不镜像该 sidecar）。
- **模组**：Modrinth 搜索与分页正常；Sodium 安装、Iris 递归安装（同时安装 Sodium 依赖，共 2 个文件）、启用/禁用、删除均通过 UI 与磁盘状态核对；删除后索引同步。
- **启动/停止**：Fabric 1.21.11 + Sodium 0.8.15 使用 Java 25 启动到标题界面，控制台显示加载器与模组列表；通过 UI 停止后进程退出、按钮与统计恢复；离线 401/Realms 警告符合预期。
- **UI**：真实 exe 与浏览器 mock 均验证五个页面；1180×760 与 960×620 布局正常；Noto Sans SC 加载成功，91 个 emoji 映射全部命中。
- **未进行 26.3 安装测试；未在本次构建中下载新的 JRE。**

## 已知限制

- 仅支持 Windows x64；依赖系统 WebView2 Runtime。
- 仅离线账号；不能加入开启正版验证的服务器，Realms 不可用。
- 暂不支持 Quilt、OptiFine、CurseForge 与整合包；模组来源仅 Modrinth。
- 模组使用全局目录，切换版本时需手动禁用不兼容项。
- 未测试所有历史版本/快照；不同版本的 Java 需求以 Mojang 元数据为准。
- Forge/NeoForge 安装依赖官方 installer、Maven/BMCLAPI 与可用的 `.sha1/.sha256` sidecar；BMCLAPI 当前不镜像 NeoForge installer 的 sidecar，官方 Maven 不可达时会以 `installer_unverified` 拒绝执行，网络受限时也可能出现 429 或超时。
- Java 下载仅在用户确认后进行；下载失败时可在设置中手动指定 `java.exe`。
- 首次安装游戏需要下载数百 MB；启动器不会在后台偷偷下载，只有点击安装/启动并确认后才开始。
- 没有自动更新器；更新时替换 exe 即可，`data` 会保留。
- 构建产物未做代码签名，首次运行可能触发 Windows SmartScreen；请核对文件来源与 SHA-256。

## 第三方组件与许可

本项目的源代码以 **MIT License** 发布，完整文本见 [LICENSE](LICENSE)。发布二进制时请一并保留 `LICENSE`、`README.md` 与下方第三方许可证文本。

本项目不附带 Minecraft 游戏文件、Mojang 资产或 Java 运行时；安装时从 Mojang 官方源下载，Java 由用户确认后从 Adoptium 下载。

主要依赖：

- **UI 资源**：Noto Sans SC（SIL Open Font License 1.1，许可证见 `frontend/assets/NotoSansSC-OFL.txt`）；FluentUI Emoji SVG（MIT License，版权归 Microsoft，许可证见 `frontend/assets/emoji/LICENSE.txt`）。
- **Rust**：wry（MIT / Apache-2.0）、tao（MIT / Apache-2.0）、serde_json（MIT / Apache-2.0）、zip（MIT）、rfd（MIT）、windows-sys（MIT / Apache-2.0）、winres（MIT）。
- **Python**：CPython（PSF License）、PyInstaller（GPL-2.0-or-later，含 bootloader exception）、Pillow（HPND License）。
- **Go**：Go 标准库（BSD-3-Clause）。
- **Java**：Adoptium Temurin（GPL-2.0 with Classpath Exception）；本项目的 bootstrap 源码不包含第三方 Java 库。
- **C++**：MinGW-w64 运行库（permissive licenses）。
- **Microsoft WebView2 Runtime**：由 Microsoft 提供，受其许可条款约束。
- **Minecraft / Modrinth**：游戏客户端、资源与 libraries 版权归 Mojang / Microsoft 所有，使用时需遵守 Minecraft EULA；模组版权归各自作者所有，安装即从 Modrinth 获取。

发布二进制时请保留本说明，并自行复核各依赖的许可证文本。

## 目录结构

```text
NBSS67Launcherv9178/
├─ build.py                  # 一键构建
├─ LICENSE                   # MIT 许可证
├─ requirements-build.txt    # 构建依赖
├─ requirements-test.txt     # 测试依赖
├─ requirements-dev.txt      # 开发工具依赖（含 UI 资源生成）
├─ .github/workflows/        # GitHub Actions（Python 回归测试）
├─ frontend/                 # HTML / CSS / JS UI
│  └─ assets/                # Logo、Noto Sans SC、FluentUI Emoji 与许可证
├─ shell/                    # Rust + wry 外壳
│  ├─ src/main.rs
│  ├─ build.rs
│  └─ assets/                # 构建时生成的 ui.html / payload / 图标（不入库）
├─ core/nbss/                # Python 核心
├─ fetcher/                  # Go 下载器
├─ native/                   # C++ helper
├─ java-bootstrap/           # Java 启动引导
├─ tests/                    # pytest 回归套件
├─ tools/
│  ├─ core_probe.py          # 无 UI 的核心 RPC 冒烟测试
│  └─ prepare_ui_assets.py   # 字体子集与 FluentUI Emoji 资源生成
├─ build/                    # 中间产物（可删除）
└─ release/                  # 干净发布目录（exe + 校验和 + README + 许可证）
```

## 常见问题

**Q：为什么控制台有 401 / Realms 错误？**  
A：离线账号没有 Microsoft 令牌，Mojang 的账号属性/Realms 接口会返回未授权。这是预期现象，不影响单人游戏。

**Q：提示 Java 版本不足怎么办？**  
A：在弹窗中点击“下载 Java 25/21”，或在“设置 → Java 运行时”手动指定 `java.exe`。下载源为 Adoptium；启动器不会在未经点击的情况下下载 JRE。

**Q：如何与其它启动器共享游戏文件？**  
A：在设置中把游戏目录指向已有的 `.minecraft`。安装标记与启动器缓存仍保存在 `data` 中。

**Q：为什么切换版本后模组没有自动变化？**  
A：模组位于全局 `mods/` 目录。请在模组工坊切换目标环境，禁用不兼容模组后再启动；带“⚠️ 目标不匹配”标记的模组建议禁用。

**Q：提示 WebView2 无法创建界面怎么办？**  
A：安装 Microsoft Edge WebView2 Runtime 后重试。启动器不会自行安装系统组件。

**Q：为什么 exe 只有十几 MB，运行后 data 变大？**  
A：exe 内嵌的是压缩后的运行时（Python/Go/C++/Java 组件），首次启动会解压；游戏资源与模组在安装时下载，因此 data 会显著增大。
