"""M2 命令行测试脚本：实时同步打印 Apple Music 当前播放歌词。

用法：
  py -3.13 m2_test.py              # 自动拉取 LRCLIB 歌词并同步打印当前句
  py -3.13 m2_test.py --netease    # 尝试从网易云补充中文翻译
  py -3.13 m2_test.py --refresh    # 忽略本地缓存重新拉取
  py -3.13 m2_test.py --apple-only # 仅监听 Apple Music
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Optional

from lyrics_provider import LyricDocument, LyricsProvider
from media_listener import SMTCListener, format_time

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


async def run(args: argparse.Namespace) -> int:
    listener = SMTCListener(
        apple_music_only=args.apple_only,
        poll_interval=0.2,
    )
    provider = LyricsProvider(
        enable_netease_translation=args.netease,
    )

    print(f"SMTC 后端: {listener.backend} | 网易云翻译补全: {'开启' if args.netease else '关闭'}")
    print("开始监听并同步歌词（按 Ctrl+C 退出）...")

    current_track_key = None
    current_doc: Optional[LyricDocument] = None
    last_line_idx = -999

    while True:
        state = await listener.get_state()
        if state is None:
            if current_track_key is not None:
                print("\n[等待中] 未检测到媒体会话...")
                current_track_key = None
                current_doc = None
                last_line_idx = -999
            await asyncio.sleep(0.5)
            continue

        if state.track_key != current_track_key:
            current_track_key = state.track_key
            last_line_idx = -999
            album_info = f" | 专辑: {state.album}" if state.album else ""
            print(f"\n>>> 正在播放: {state.title} - {state.artist}{album_info}")
            print("    正在搜索歌词...")

            # 在线程中执行 HTTP 拉取，避免阻塞 SMTC 监听
            current_doc = await asyncio.to_thread(
                provider.fetch,
                state.title,
                state.artist,
                state.album,
                state.duration,
                args.refresh,
            )

            if current_doc is None:
                print("    [未找到歌词]")
            elif current_doc.lines:
                cache_tag = "缓存命中" if current_doc.from_cache else "在线拉取"
                trans_tag = (
                    f" | 翻译: {current_doc.translation_source}"
                    if current_doc.translation_source
                    else ""
                )
                print(
                    f"    [已加载 {len(current_doc.lines)} 行 | "
                    f"{cache_tag} | 来源: {current_doc.source}{trans_tag}]"
                )
            else:
                print("    [仅找到纯文本歌词，无时间轴]")

        if current_doc is not None and current_doc.lines:
            idx = current_doc.get_line_index(state.position)
            if idx != last_line_idx:
                last_line_idx = idx
                pos_str = format_time(state.position)
                if idx < 0:
                    print(f"[{pos_str}] ♪ ...")
                else:
                    line = current_doc.lines[idx]
                    print(f"[{pos_str}] {line.text}")
                    if line.translation:
                        print(f"         {line.translation}")

        await asyncio.sleep(0.15)


def main() -> None:
    parser = argparse.ArgumentParser(description="Apple Music M2 歌词同步测试")
    parser.add_argument("--apple-only", action="store_true", help="仅监听 Apple Music")
    parser.add_argument("--netease", action="store_true", help="尝试从网易云补全中文翻译")
    parser.add_argument("--refresh", action="store_true", help="忽略本地缓存强制重新拉取")
    args = parser.parse_args()

    try:
        raise SystemExit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
