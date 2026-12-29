"""一键安装 / 卸载开机静默自启（监听 Apple Music 自动启停歌词）。

用法：
  py -3.13 setup_autostart.py install    # 添加开机自启并立即后台启动守护
  py -3.13 setup_autostart.py uninstall  # 移除开机自启
  py -3.13 setup_autostart.py status     # 查看状态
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


def install() -> None:
    STARTUP_DIR.mkdir(parents=True, exist_ok=True)
    pythonw = get_pythonw()
    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.CurrentDirectory = "{PROJECT_DIR}"\n'
        f'WshShell.Run """{pythonw}"" ""{WATCHER_SCRIPT}""", 0, False\n'
    )
    VBS_PATH.write_text(vbs_content, encoding="utf-8")
    print(f"已安装开机自启：{VBS_PATH}")

    # 立刻后台静默启动一次守护
    subprocess.Popen(
        [str(pythonw), str(WATCHER_SCRIPT)],
        cwd=str(PROJECT_DIR),
        creationflags=0x08000000,
        close_fds=True,
    )
    print("已在后台启动守护进程（无黑框）。以后打开/关闭 Apple Music 会自动启停桌面歌词。")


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
        install()
    elif cmd == "uninstall":
        uninstall()
    else:
        status()


if __name__ == "__main__":
    main()
