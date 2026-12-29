"""Apple Music 伴生歌词守护进程。

静默监听 AppleMusic.exe 是否运行：
- 检测到 Apple Music 启动：自动以无控制台模式拉起 main.py
- 检测到 Apple Music 关闭（连续确认 2 次）：自动关闭 main.py 及其托盘图标

用法：
  D:\\application\\python\\pythonw.exe watcher.py   # 后台静默运行
  py -3.13 watcher.py --debug                        # 命令行查看状态日志
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

PROJECT_DIR = Path(__file__).resolve().parent
MAIN_SCRIPT = PROJECT_DIR / "main.py"
TARGET_PROCESS = "applemusic.exe"
MUTEX_NAME = "Global\\AppleMusicLyricsWatcherMutex"

# Win32 Toolhelp32 常量（零子进程开销枚举进程）
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_CREATE_NO_WINDOW = 0x08000000
_ERROR_ALREADY_EXISTS = 183


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def is_process_running(exe_name: str = TARGET_PROCESS) -> bool:
    """使用 Win32 Toolhelp32 快照检查指定进程是否正在运行。"""
    target = exe_name.lower()
    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == _INVALID_HANDLE_VALUE:
        return False

    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return False
        while True:
            if entry.szExeFile.lower() == target:
                return True
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return False


def acquire_single_instance_mutex() -> Optional[int]:
    """确保同一时间只有一个 watcher 实例运行。"""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def get_pythonw_executable() -> str:
    venv_pythonw = PROJECT_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pythonw.exists():
        return str(venv_pythonw)
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.exists():
        return str(pythonw)
    return str(exe)


def run_watcher(poll_interval: float = 2.0, debug: bool = False) -> int:
    mutex = acquire_single_instance_mutex()
    if mutex is None:
        if debug:
            print("已有 watcher 实例在运行，退出。")
        return 0

    def log(msg: str) -> None:
        if debug:
            print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    python_exe = get_pythonw_executable()
    child: Optional[subprocess.Popen] = None
    missing_count = 0

    log(f"守护已启动，监听进程: {TARGET_PROCESS} | Python: {python_exe}")

    try:
        while True:
            am_running = is_process_running(TARGET_PROCESS)
            child_alive = child is not None and child.poll() is None

            if am_running:
                missing_count = 0
                if not child_alive:
                    log("检测到 Apple Music 运行，启动桌面歌词...")
                    child = subprocess.Popen(
                        [python_exe, str(MAIN_SCRIPT), "--apple-only"],
                        cwd=str(PROJECT_DIR),
                        creationflags=_CREATE_NO_WINDOW,
                        close_fds=True,
                    )
            else:
                if child_alive:
                    missing_count += 1
                    # 连续 2 次确认 Apple Music 不存在，避免短暂重启误关
                    if missing_count >= 2:
                        log("检测到 Apple Music 已关闭，正在退出桌面歌词...")
                        assert child is not None
                        child.terminate()
                        try:
                            child.wait(timeout=3.0)
                        except subprocess.TimeoutExpired:
                            child.kill()
                        child = None
                        missing_count = 0
                else:
                    child = None
                    missing_count = 0

            time.sleep(poll_interval)
    except KeyboardInterrupt:
        log("收到退出信号。")
    finally:
        if child is not None and child.poll() is None:
            log("正在清理桌面歌词子进程...")
            child.terminate()
            try:
                child.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                child.kill()
        ctypes.windll.kernel32.CloseHandle(mutex)

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Apple Music 歌词自动启停守护")
    parser.add_argument("--interval", type=float, default=2.0, help="检测间隔秒数")
    parser.add_argument("--debug", action="store_true", help="在终端输出日志")
    args = parser.parse_args()
    raise SystemExit(run_watcher(poll_interval=max(1.0, args.interval), debug=args.debug))


if __name__ == "__main__":
    main()
