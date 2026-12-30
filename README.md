# amdesktoplyrics

轻量级 **Apple Music（Windows）伴生桌面歌词挂件**，支持双行歌词（原文 + 中文翻译）、鼠标穿透、系统托盘控制、本地 `.lrc` 兜底，以及**随 Apple Music 自动启停**。

不重写播放器，仅通过 Windows SMTC 读取官方客户端的播放状态与进度。

---

## 快速开始（3 步安装）

> 环境要求：Windows 10 / 11 + Python 3.11–3.13（推荐 **Python 3.13**）

1. **下载或克隆本仓库**
   ```powershell
   git clone git@github.com:SunYifan-IrV/amdesktoplyrics.git
   cd amdesktoplyrics
   ```
2. **双击 `install.bat`**
   自动创建独立虚拟环境 `.venv` 并安装所需依赖（`winrt`、`httpx`、`python-dotenv`、`PySide6`）。
3. **启动方式（二选一）**
   - 双击 **`start.bat`**：立刻静默启动桌面歌词挂件。
   - 双击 **`enable_autostart.bat`**（推荐）：注册开机静默守护，**打开 Apple Music 自动显示歌词、关闭 Apple Music 自动退出**。
   - 如需关闭自动启停，双击 **`disable_autostart.bat`** 即可。

---

## 网页版 Apple Music 使用指南

- **直接双击 `start.bat`** 即可使用网页版（支持 Chrome / Edge / Firefox / Brave / Opera / Vivaldi 等现代浏览器）。
- 在 Edge / Chrome 中将 `https://music.apple.com` 安装为独立应用（PWA）也完全支持。
- 右键点击系统托盘图标，顶部会显示当前来源（例如 `来源：Edge (网页)` 或 `来源：Apple Music`），方便确认是否已连接到正确标签页。
- 如需避免其他浏览器音频标签页干扰，可暂时关闭其他有声网页，或在托盘菜单勾选 **「仅监听 Apple Music 桌面端」** 切回桌面端独占模式。
- > 注意：`enable_autostart.bat` 仅监控桌面客户端 `AppleMusic.exe`（不会监控浏览器进程，以免平时上网误弹歌词窗）。网页版用户请直接使用 `start.bat`。

---

## 核心功能

- **Windows SMTC 精准监听**：直接读取 Apple Music 的歌名、歌手、专辑、播放状态与进度，并使用 `time.monotonic()` 线性插值 + 状态变化校准，解决官方客户端进度不实时推送的问题。
- **多源同轴双语歌词**：
  1. 本地 `local_lyrics/` 目录（最高优先级，支持 `歌名 - 歌手.lrc`、`歌手 - 歌名.lrc`、`歌名.lrc`，同名 `.tr.lrc` 可附带中文翻译）。
  2. 本地 SQLite 缓存（`lyrics_cache.db`）。
  3. 启用翻译时统一优先 **网易云音乐 → QQ 音乐 → LRCLIB**（原词与翻译天然同轴对齐，避免异源混搭缺译或错行）；传 `--no-netease` 时优先走 LRCLIB。
- **可选 LLM 批量翻译**：复制 `.env.example` 为 `.env`，填入任意 OpenAI 兼容接口（OpenAI / DeepSeek / Qwen / Ollama 等）的 Key 后，无现成翻译时可一次性批量翻译整首歌并缓存到 SQLite。
- **PySide6 桌面透明悬浮窗**：无边框、置顶、背景透明、手动绘制阴影与描边（浅/深壁纸均清晰），支持拖动位置、调整字号、**鼠标穿透锁定**与系统托盘右键菜单。

---

## 交互说明

- **拖动位置**：未锁定时，按住歌词区域直接拖动到桌面任意位置（自动保存到 `config.json`）。
- **悬停控制条**：未锁定时，鼠标移到歌词上会出现快捷按钮：`A-` / `A+`（调整字号）、`译: 开/关`、`重匹配`、`锁定穿透`。
- **锁定 / 鼠标穿透**：点击「锁定穿透」或在系统托盘图标上右键勾选/双击即可切换。锁定时鼠标完全穿透，不影响底层窗口操作。
- **系统托盘右键菜单**：锁定/解锁、显示中文翻译、逐字扫光高亮、光波大小变化、无歌/暂停时自动隐藏、自动隐藏延迟（0/3/5/10/30 秒或自定义）、字体增大/减小、重新匹配歌词、用 LLM 批量翻译当前歌曲、仅监听 Apple Music 桌面端、退出。

---

## 项目结构（方便二次修改）

```text
amdesktoplyrics/
├── media_listener.py      # Windows SMTC 监听与进度插值
├── lyrics_provider.py     # 多源歌词拉取（本地 LRC / 网易云 / QQ / LRCLIB）与 SQLite 缓存
├── translator.py          # OpenAI 兼容接口整首批量翻译（读取 .env）
├── overlay_ui.py          # PySide6 透明置顶悬浮窗、鼠标穿透、系统托盘
├── main.py                # 主程序入口
├── watcher.py             # 随 Apple Music 自动启停的静默守护进程
├── setup_autostart.py     # 开机自启安装/卸载工具
├── install.bat            # 一键创建 .venv 并安装依赖
├── start.bat              # 一键静默启动挂件
├── enable_autostart.bat   # 一键开启自动启停
├── disable_autostart.bat  # 一键关闭自动启停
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

# 调试模式运行守护进程（查看日志）
py -3.13 watcher.py --debug
```

## License

[MIT License](LICENSE) © 2026 SunYifan-IrV
