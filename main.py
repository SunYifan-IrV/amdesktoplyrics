"""Apple Music 伴生桌面歌词挂件主入口（M3）。

用法：
  py -3.13 main.py                # 正常启动桌面悬浮歌词与系统托盘
  py -3.13 main.py --apple-only   # 仅监听 Apple Music
  py -3.13 main.py --no-netease   # 禁用网易云翻译补全（仅用 LRCLIB / LLM）
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
from typing import Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from lyrics_provider import LyricDocument, LyricsProvider
from media_listener import SMTCListener, TrackState, format_source_name
from overlay_ui import LyricsOverlay
from translator import BatchTranslator


class LyricsController(QObject):
    """在后台线程运行 SMTC 监听与歌词拉取，通过 Qt Signal 安全更新 UI。"""

    lyrics_updated = Signal(str, str)
    progress_updated = Signal(float, bool)
    interlude_updated = Signal(float, bool)
    source_updated = Signal(str)
    status_notified = Signal(str, str)

    def __init__(
        self,
        apple_music_only: bool = False,
        enable_netease: bool = True,
    ) -> None:
        super().__init__()
        self.listener = SMTCListener(
            apple_music_only=apple_music_only,
            poll_interval=0.2,
        )
        self.provider = LyricsProvider(
            enable_netease_translation=enable_netease,
        )
        self.translator = BatchTranslator()

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._current_track_key: Optional[tuple[str, str, str]] = None
        self._current_state: Optional[TrackState] = None
        self._current_doc: Optional[LyricDocument] = None
        self._last_displayed: tuple[str, str] = ("", "")
        self._last_source_label: str = ""
        self._lock = threading.Lock()
        self._fetching_key: Optional[tuple[str, str, str]] = None
        self._translating_key: Optional[str] = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _emit_lyrics(self, primary: str, secondary: str = "") -> None:
        pair = (primary, secondary)
        if pair != self._last_displayed:
            self._last_displayed = pair
            self.lyrics_updated.emit(primary, secondary)

    def _emit_source(self, label: str) -> None:
        if label != self._last_source_label:
            self._last_source_label = label
            self.source_updated.emit(label)

    def set_apple_music_only(self, enabled: bool) -> None:
        self.listener.apple_music_only = bool(enabled)
        mode = "仅桌面客户端" if enabled else "桌面端 + 网页版通用"
        self.status_notified.emit("监听模式已切换", f"当前模式：{mode}")

    def request_rematch(self) -> None:
        with self._lock:
            state = self._current_state
        if state is None:
            self.status_notified.emit("桌面歌词", "当前没有检测到正在播放的歌曲。")
            return
        self._start_fetch_thread(state, force_refresh=True)

    def request_llm_translate(self) -> None:
        if not self.translator.is_available:
            self.status_notified.emit("桌面歌词", "未检测到 .env 中的 LLM_API_KEY。")
            return
        with self._lock:
            doc = self._current_doc
        if doc is None or not doc.lines:
            self.status_notified.emit("桌面歌词", "当前歌曲没有可翻译的时间轴歌词。")
            return
        self._start_llm_translate_thread(doc)

    def _start_fetch_thread(self, state: TrackState, force_refresh: bool = False) -> None:
        if not force_refresh and self._fetching_key == state.track_key:
            return
        self._fetching_key = state.track_key

        def worker() -> None:
            try:
                doc = self.provider.fetch(
                    title=state.title,
                    artist=state.artist,
                    album=state.album,
                    duration=state.duration,
                    force_refresh=force_refresh,
                )
            finally:
                if self._fetching_key == state.track_key:
                    self._fetching_key = None

            with self._lock:
                # 若等待期间已切歌则丢弃过期结果
                if self._current_track_key != state.track_key:
                    return
                self._current_doc = doc

            if force_refresh:
                msg = (
                    f"已重新匹配《{state.title}》({len(doc.lines)} 行)"
                    if doc and doc.lines
                    else f"未找到《{state.title}》的同步歌词"
                )
                self.status_notified.emit("重新匹配完成", msg)

            # 若有歌词但无翻译且配置了 LLM，自动在后台补全一次批量翻译
            if (
                doc is not None
                and doc.lines
                and not any(line.translation for line in doc.lines)
                and self.translator.is_available
            ):
                self._start_llm_translate_thread(doc)

        threading.Thread(target=worker, daemon=True).start()

    def _start_llm_translate_thread(self, doc: LyricDocument) -> None:
        if self._translating_key == doc.track_key:
            return
        self._translating_key = doc.track_key

        def worker() -> None:
            try:
                texts = [line.text for line in doc.lines]
                translated = self.translator.translate_lines(
                    texts,
                    title=doc.title,
                    artist=doc.artist,
                )
                if not translated:
                    return
                for line, trans in zip(doc.lines, translated):
                    line.translation = trans
                doc.translation_source = f"llm:{self.translator.config.model}"
                self.provider.cache.save_translations(
                    doc.track_key,
                    translated,
                    source=doc.translation_source,
                )
                self.status_notified.emit(
                    "LLM 翻译完成",
                    f"《{doc.title}》已翻译并写入本地缓存",
                )
            finally:
                if self._translating_key == doc.track_key:
                    self._translating_key = None

        threading.Thread(target=worker, daemon=True).start()

    def _run_loop(self) -> None:
        asyncio.run(self._async_loop())

    async def _async_loop(self) -> None:
        while not self._stop_event.is_set():
            state = await self.listener.get_state()
            if state is None:
                with self._lock:
                    self._current_state = None
                    self._current_track_key = None
                    self._current_doc = None
                self._emit_source("")
                self._emit_lyrics("♪ 等待 Apple Music 播放...", "")
                self.interlude_updated.emit(-1.0, False)
                self.progress_updated.emit(-1.0, False)
                await asyncio.sleep(0.5)
                continue

            self._emit_source(format_source_name(state.source_app))

            if state.is_placeholder:
                with self._lock:
                    self._current_track_key = state.track_key
                    self._current_doc = None
                self._emit_lyrics(
                    "当前浏览器未上报歌曲信息",
                    "请检查网页版 Apple Music 或换用 Chrome / Edge / 桌面版",
                )
                self.interlude_updated.emit(-1.0, False)
                self.progress_updated.emit(-1.0, False)
                await asyncio.sleep(0.5)
                continue

            track_changed = False
            with self._lock:
                self._current_state = state
                if state.track_key != self._current_track_key:
                    self._current_track_key = state.track_key
                    self._current_doc = None
                    track_changed = True
                doc = self._current_doc

            if track_changed:
                self._emit_lyrics(f"♪ {state.title}", state.artist)
                self.interlude_updated.emit(-1.0, False)
                self.progress_updated.emit(-1.0, False)
                self._start_fetch_thread(state, force_refresh=False)
            elif doc is not None and doc.lines:
                idx = doc.get_line_index(state.position)
                if idx < 0:
                    first_ts = doc.lines[0].time_sec
                    if first_ts >= 4.0:
                        self._emit_lyrics("", state.artist)
                        self.progress_updated.emit(-1.0, False)
                        intro_prog = max(0.0, min(1.0, state.position / first_ts))
                        self.interlude_updated.emit(intro_prog, state.is_playing)
                    else:
                        self._emit_lyrics(f"♪ {state.title}", state.artist)
                        self.interlude_updated.emit(-1.0, False)
                        self.progress_updated.emit(-1.0, False)
                else:
                    line = doc.lines[idx]
                    # 估算当前句的人声演唱时长（避免间奏/结尾拖太久）
                    if idx + 1 < len(doc.lines):
                        gap = max(0.8, doc.lines[idx + 1].time_sec - line.time_sec)
                        next_ts = doc.lines[idx + 1].time_sec
                    elif state.duration > line.time_sec:
                        gap = max(0.8, state.duration - line.time_sec)
                        next_ts = state.duration
                    else:
                        gap = 4.0
                        next_ts = line.time_sec + gap

                    est_dur = max(1.5, len(line.text.strip()) * 0.32)
                    effective_dur = min(gap, max(2.2, est_dur))
                    interlude_start = line.time_sec + effective_dur + 0.6

                    # 长间奏（句间空隙 >= 5s 且唱完后剩余时间 >= 2s）：显示三点呼吸倒计时
                    if (
                        idx + 1 < len(doc.lines)
                        and gap >= 5.0
                        and (next_ts - interlude_start) >= 2.0
                        and state.position >= interlude_start
                    ):
                        interlude_prog = max(
                            0.0,
                            min(
                                1.0,
                                (state.position - interlude_start)
                                / (next_ts - interlude_start),
                            ),
                        )
                        self._emit_lyrics("", "")
                        self.progress_updated.emit(-1.0, False)
                        self.interlude_updated.emit(interlude_prog, state.is_playing)
                    else:
                        self.interlude_updated.emit(-1.0, False)
                        self._emit_lyrics(line.text, line.translation)
                        progress = max(
                            0.0,
                            min(1.0, (state.position - line.time_sec) / effective_dur),
                        )
                        self.progress_updated.emit(progress, state.is_playing)
            elif doc is not None and not doc.lines:
                self._emit_lyrics(f"{state.title} - {state.artist}", "（纯文本歌词，无时间轴）")
                self.interlude_updated.emit(-1.0, False)
                self.progress_updated.emit(-1.0, False)

            await asyncio.sleep(0.05)


def main() -> int:
    parser = argparse.ArgumentParser(description="Apple Music 伴生桌面歌词挂件")
    parser.add_argument("--apple-only", action="store_true", help="仅监听 Apple Music")
    parser.add_argument("--no-netease", action="store_true", help="禁用网易云翻译补全")
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    controller = LyricsController(
        apple_music_only=args.apple_only,
        enable_netease=not args.no_netease,
    )
    overlay = LyricsOverlay(
        llm_available=controller.translator.is_available,
        apple_music_only=args.apple_only,
    )

    controller.lyrics_updated.connect(overlay.set_lyrics)
    controller.progress_updated.connect(overlay.set_lyric_progress)
    controller.interlude_updated.connect(overlay.set_interlude_progress)
    controller.source_updated.connect(overlay.set_source_label)
    controller.status_notified.connect(overlay.show_tray_message)
    overlay.rematch_requested.connect(controller.request_rematch)
    overlay.llm_translate_requested.connect(controller.request_llm_translate)
    overlay.apple_only_toggled.connect(controller.set_apple_music_only)
    overlay.quit_requested.connect(app.quit)

    app.aboutToQuit.connect(controller.stop)

    overlay.show()
    controller.start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
