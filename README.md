# amdesktoplyrics

轻量级 **Apple Music（Windows）伴生桌面歌词挂件**，支持双行歌词（原文 + 中文翻译）、逐字扫光高亮与光波起伏、前奏/间奏三点呼吸倒计时、无歌/暂停自动隐藏、鼠标穿透、系统托盘控制、本地 `.lrc` 兜底以及浏览器网页版支持。

不重写播放器，仅通过 Windows SMTC 读取播放状态与进度。

---

## 快速开始（3 步安装）

> 环境要求：Windows 10 / 11 + Python 3.11–3.13（推荐 **Python 3.13**）

1. **下载或克隆本仓库**
   ```powershell
   git clone git@github.com:SunYifan-IrV/amdesktoplyrics.git
   cd amdesktoplyrics
   ```
2. **双击 `install.bat`**
   自动创建独立虚拟环境 `.venv` 并安装依赖（`winrt`、`httpx`、`python-dotenv`、`PySide6`）。
3. **启动方式（二选一）**
   - 双击 **`start.bat`**：立即静默启动桌面歌词挂件（内置单实例互斥锁，防止重复启动）。
   - 双击 **`enable_autostart.bat`**（推荐）：注册开机静默常驻，配合「无歌/暂停时自动隐藏」实现无感使用；如需关闭开机自启，双击 **`disable_autostart.bat`** 即可。
   - 如希望仅随 `AppleMusic.exe` 进程自动启停，可执行：
     ```powershell
     py -3.13 setup_autostart.py install --watch-app
     ```

---

## 核心功能

- **Windows SMTC 监听与进度插值**：
  - 自动读取歌名、歌手、专辑、播放状态与进度，使用 `time.monotonic()` 线性插值并在状态变化时校准。
  - 同时支持 **Apple Music 桌面客户端** 与 **浏览器网页端**（Chrome / Edge / Firefox / Brave / Opera / Vivaldi / Arc），正在播放的桌面端优先，桌面端暂停时自动由正在播放的浏览器接管。
- **多源同轴双语歌词与缓存**：
  1. 本地 `local_lyrics/` 目录（最高优先级，支持 `歌名 - 歌手.lrc`、`歌手 - 歌名.lrc`、`歌名.lrc`，同名 `.tr.lrc` 可附带中文翻译）。
  2. 本地 SQLite 缓存（`lyrics_cache.db`）。
  3. 启用翻译时按 **网易云音乐 → QQ 音乐 → LRCLIB** 顺序拉取同源双语歌词；使用 `--no-netease` 时优先走 LRCLIB。
- **可选 LLM 批量翻译**：
  - 复制 `.env.example` 为 `.env`，填入任意 OpenAI 兼容接口（OpenAI / DeepSeek / Qwen / Ollama 等）的 Key 后，无现成翻译时可一次性批量翻译整首歌并缓存到 SQLite。
- **桌面悬浮歌词与动效（PySide6）**：
  - 无边框、置顶、背景透明，采用柔和扩散阴影与矢量 `QPainterPath` 60 FPS 渲染。
  - **逐字扫光高亮**：灰白底色到纯亮白的平滑羽化填充，带柔和前沿呼吸微光（可在托盘独立开关）。
  - **光波大小变化**：随扫光前沿呈高斯波峰平滑微放大与轻盈上浮，暂停时优雅定格（可在托盘独立开关）。
  - **前奏 / 间奏三点呼吸倒计时**：前奏先展示歌名与歌手，长前奏/间奏期间三点稳重慢呼吸，最后 3 秒从右往左按节拍顿挫消失。
  - **无歌 / 暂停自动隐藏**：仅在播放且匹配到歌词时柔和淡入显示，暂停、无歌或非音乐内容达到设定延迟后自动淡出隐藏。
  - **精准悬停与拖动**：未锁定时仅紧贴当前歌词文字触发悬停（含 `150ms` 防误触延迟），支持拖动位置与自动记忆配置。
  - **鼠标穿透锁定**：支持 Win32 原生 `WS_EX_TRANSPARENT` 鼠标穿透，锁定后完全不影响底层窗口操作。

---

## 网页版 Apple Music 使用指南

- 直接双击 **`start.bat`**（或使用默认通用常驻开机自启）即可支持网页版。
- 在 Edge / Chrome 中将 `https://music.apple.com` 安装为独立应用（PWA）同样支持。
- 右键点击系统托盘图标，顶部可查看当前监听来源（如 `来源：Apple Music`、`来源：Chrome (网页)`），并可随时勾选 **「仅监听 Apple Music 桌面端」** 切换模式。

---

## 交互与托盘菜单

- **拖动位置**：未锁定时，按住歌词文字拖动到桌面任意位置（自动保存到 `config.json`）。
- **悬停控制条**：鼠标停留在歌词上时显示快捷按钮：`A-` / `A+`（调整字号）、`译: 开/关`、`重匹配`、`锁定穿透`。
- **系统托盘右键菜单**：
  - 当前来源提示
  - 仅监听 Apple Music 桌面端
  - 锁定 / 鼠标穿透
  - 显示中文翻译
  - 逐字扫光高亮
  - 光波大小变化
  - 无歌 / 暂停时自动隐藏
  - 自动隐藏延迟（`0` / `3` / `5` / `10` / `30` 秒或 **自定义...**）
  - 歌词时间微调（提前 / 延后 `0.5s` / `1.0s` 或重置）
  - 字体增大 / 字体减小
  - 重新匹配歌词
  - 用 LLM 批量翻译当前歌曲
  - 退出

---

## 项目结构

```text
amdesktoplyrics/
├── media_listener.py      # Windows SMTC 监听、多会话优先级与进度插值
├── lyrics_provider.py     # 多源歌词拉取（本地 LRC / 网易云 / QQ / LRCLIB）与 SQLite 缓存
├── translator.py          # OpenAI 兼容接口整首批量翻译（读取 .env）
├── overlay_ui.py          # PySide6 透明悬浮窗、60 FPS 动效、自动隐藏与系统托盘
├── main.py                # 主程序入口（单实例互斥锁）
├── watcher.py             # 可选：随 AppleMusic.exe 启停的静默守护进程
├── setup_autostart.py     # 开机自启安装/卸载工具
├── install.bat            # 一键创建 .venv 并安装依赖
├── start.bat              # 一键静默启动挂件
├── enable_autostart.bat   # 一键开启开机自启
├── disable_autostart.bat  # 一键关闭开机自启
├── local_lyrics/          # 放置自定义本地 .lrc 歌词文件
├── m1_test.py             # SMTC 监听命令行测试脚本
├── m2_test.py             # 歌词同步命令行测试脚本
├── .env.example           # LLM API 配置示例
├── requirements.txt
└── LICENSE                # MIT License
```

---

## 命令行调试

```powershell
# 实时查看 SMTC 状态与进度插值
py -3.13 m1_test.py

# 终端同步打印当前歌词与翻译
py -3.13 m2_test.py

# 前台运行挂件（可加 --apple-only / --no-netease）
py -3.13 main.py

# 调试模式运行守护进程
py -3.13 watcher.py --debug
```

## License

[MIT License](LICENSE) © 2026 SunYifan-IrV
