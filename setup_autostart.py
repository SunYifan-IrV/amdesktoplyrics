"""一键安装 / 卸载开机静默自启。

默认模式（推荐）：开机静默常驻运行 main.py（通用支持桌面端 + 网页版，
配合“无歌/暂停时自动隐藏”体验最佳，且有单实例锁绝不双开）。

可选 --watch-app 模式：开机运行 watcher.py，仅随 AppleMusic.exe 自动启停。

用法：
  py -3.13 setup_autostart.py install              # 通用常驻模式（推荐）
  py -3.13 setup_autostart.py install --watch-app  # 仅跟随 AppleMusic.exe 启停
  py -3.13 setup_autostart.py uninstall            # 移除开机自启
  py -3.13 setup_autostart.py status               # 查看状态
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
WATCHER_SCRIPT = PROJECT_DIR / "watcher.py"
STARTUP_DIR = (
    Path(os.environ.get("APPDATA", ""))
    / "Microsoft"
    / "Windows"
    / "Start Menu"
    / "Programs"
    / "Startup"
)
VBS_PATH = STARTUP_DIR / "AppleMusicLyricsWatcher.vbs"


def get_pythonw() -> Path:
    venv_pythonw = PROJECT_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pythonw.exists():
        return venv_pythonw
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return pythonw if pythonw.exists() else exe


def install(watch_app: bool = False) -> None:
    STARTUP_DIR.mkdir(parents=True, exist_ok=True)
    pythonw = get_pythonw()
    target_script = WATCHER_SCRIPT if watch_app else (PROJECT_DIR / "main.py")
    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.CurrentDirectory = "{PROJECT_DIR}"\n'
        f'WshShell.Run """{pythonw}"" ""{target_script}""", 0, False\n'
    )
    VBS_PATH.write_text(vbs_content, encoding="utf-8")
    mode_desc = (
        "仅跟随 AppleMusic.exe 自动启停"
        if watch_app
        else "通用常驻托盘模式（有歌自动浮现，无歌/暂停自动隐藏）"
    )
    print(f"已安装开机自启：{VBS_PATH}")
    print(f"当前模式：{mode_desc}")

    # 立刻后台静默启动
    subprocess.Popen(
        [str(pythonw), str(target_script)],
        cwd=str(PROJECT_DIR),
        creationflags=0x08000000,
        close_fds=True,
    )
    print("已在后台静默启动（无黑框，且内置单实例锁防止双开）。")


def uninstall() -> None:
    if VBS_PATH.exists():
        VBS_PATH.unlink()
        print(f"已移除开机自启：{VBS_PATH}")
    else:
        print("当前未安装开机自启。")


def status() -> None:
    if VBS_PATH.exists():
        print(f"开机自启状态：已启用 ({VBS_PATH})")
    else:
        print("开机自启状态：未启用")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("install", "uninstall", "status"):
        print(__doc__)
        raise SystemExit(1)

    cmd = sys.argv[1]
    if cmd == "install":
        install(watch_app="--watch-app" in sys.argv[2:])
    elif cmd == "uninstall":
        uninstall()
    else:
        status()


if __name__ == "__main__":
    main()
