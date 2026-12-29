"""M1 命令行测试脚本：实时打印 Apple Music 当前歌曲与每秒递增的播放进度。

用法：
  py -3.13 m1_test.py                 # 优先 Apple Music，无则回退当前媒体会话
  py -3.13 m1_test.py --apple-only    # 仅监听 Apple Music
  py -3.13 m1_test.py --list-sessions # 列出当前所有 SMTC 会话后退出
  py -3.13 m1_test.py --once          # 读取一次当前状态后退出
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from media_listener import SMTCListener, TrackState, format_time

# Windows 终端 UTF-8 输出保护
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def render_state(state: TrackState) -> str:
    tag = "Apple Music" if state.is_apple_music else state.source_app
    status_icon = {
        "playing": "播放中",
        "paused": "已暂停",
        "stopped": "已停止",
        "closed": "已关闭",
    }.get(state.status, state.status)
    duration_str = format_time(state.duration) if state.duration > 0 else "--:--"
    pos_str = format_time(state.position)
    album_part = f" | 专辑: {state.album}" if state.album else ""
    return (
        f"[{tag}] [{status_icon}] "
        f"{state.title} - {state.artist}{album_part} | "
        f"{pos_str} / {duration_str} "
        f"(插值: {state.position:6.2f}s, SMTC原始: {state.raw_position:6.2f}s)"
    )


async def run(args: argparse.Namespace) -> int:
    listener = SMTCListener(
        apple_music_only=args.apple_only,
        poll_interval=0.25,
    )
    print(f"SMTC 后端: {listener.backend}")

    if args.list_sessions:
        sessions = await listener.list_sessions()
        if not sessions:
            print("当前没有检测到任何 SMTC 媒体会话。")
        else:
            print("当前 SMTC 媒体会话：")
            for idx, (app_id, status) in enumerate(sessions, start=1):
                print(f"  {idx}. {app_id} ({status})")
        return 0

    if args.once:
        state = await listener.get_state()
        if state is None:
            print("未检测到正在运行的媒体会话。")
        else:
            print(render_state(state))
        return 0

    print("开始监听（每秒刷新一次，按 Ctrl+C 退出）...")
    last_track_key = None
    last_sec_printed = -1

    while True:
        state = await listener.get_state()
        if state is None:
            if last_track_key is not None:
                print("\n[等待中] 未检测到目标媒体会话...")
                last_track_key = None
                last_sec_printed = -1
        else:
            if state.track_key != last_track_key:
                last_track_key = state.track_key
                last_sec_printed = -1
                print(f"\n>>> 检测到曲目: {state.title} - {state.artist}")

            current_sec = int(state.position)
            if current_sec != last_sec_printed or not state.is_playing:
                # 暂停时仅在刚切换或初次显示时打印，避免刷屏
                if state.is_playing or current_sec != last_sec_printed:
                    print(render_state(state))
                    last_sec_printed = current_sec

        await asyncio.sleep(0.25)


def main() -> None:
    parser = argparse.ArgumentParser(description="Apple Music SMTC M1 命令行测试")
    parser.add_argument(
        "--apple-only",
        action="store_true",
        help="仅监听 Apple Music / iTunes 会话",
    )
    parser.add_argument(
        "--list-sessions",
        action="store_true",
        help="列出当前系统所有 SMTC 会话并退出",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="读取一次当前媒体状态并退出",
    )
    args = parser.parse_args()

    try:
        raise SystemExit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        print("\n已停止监听。")


if __name__ == "__main__":
    main()
