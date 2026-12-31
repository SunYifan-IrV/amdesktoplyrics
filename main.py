"""Apple Music 伴生桌面歌词挂件主入口（M3）。

用法：
  py -3.13 main.py                # 正常启动桌面悬浮歌词与系统托盘
  py -3.13 main.py --apple-only   # 仅监听 Apple Music
  py -3.13 main.py --no-netease   # 禁用网易云翻译补全（仅用 LRCLIB / LLM）
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import re
import sys
import threading
import time
from typing import Optional

_MAIN_MUTEX_NAME = "Global\\AppleMusicDesktopLyricsMainMutex"
_ERROR_ALREADY_EXISTS = 183


def _acquire_main_mutex() -> Optional[int]:
    """确保同一时间只有一个桌面歌词主进程运行，防止双开重叠。"""
    if sys.platform != "win32":
        return 1
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, _MAIN_MUTEX_NAME)
        if not handle:
            return None
        if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None
        return int(handle)
    except Exception:
        return 1


def _release_main_mutex(handle: Optional[int]) -> None:
    if sys.platform != "win32" or not handle or handle == 1:
        return
    try:
        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from lyrics_provider import LyricDocument, LyricsProvider
from media_listener import SMTCListener, TrackState, format_source_name
from overlay_ui import LyricsOverlay
from translator import BatchTranslator

# 前奏 / 间奏倒计时参数
INTRO_TITLE_HOLD_SEC = 3.5     # 从头播放时先展示歌名/歌手的时长
INTRO_MIN_DURATION_SEC = 5.0   # 短于此前奏不出圆点，直接展示歌名
INTERLUDE_MIN_GAP_SEC = 5.0    # 句间空白至少 5s 才考虑显示间奏圆点
INTERLUDE_TAIL_HOLD_SEC = 1.2  # 上一句唱完后多留 1.2s 余韵
COUNTDOWN_SEC = 3.0            # 最后 3 秒每秒熄灭 1 个点

_CREDIT_LINE_RE = re.compile(
    r"^\s*(?:"
    r"作词|作詞|作曲|编曲|編曲|制作|製作|制作人|製作人|"
    r"混音|母带|录音|錄音|监制|監製|统筹|統籌|企划|企劃|"
    r"和声|和聲|吉他|贝斯|貝斯|鼓|键盘|鍵盤|弦乐|弦樂|配唱|"
    r"lyricist|lyrics?\s*by|composer|composed\s*by|"
    r"arranger|arranged\s*by|producer|produced\s*by|mixed\s*by|mastered\s*by"
    r")\s*[:：∶]",
    re.IGNORECASE,
)


def is_credit_line(text: str) -> bool:
    """识别网易云等来源开头的 作词/作曲/编曲 元数据行。"""
    return bool(_CREDIT_LINE_RE.match(text or ""))


def find_first_vocal_index(lines: list) -> int:
    """跳过开头的 作词/作曲/编曲 行，返回第一句真正歌词的索引。"""
    limit = min(len(lines), 10)
    for i in range(limit):
        if not is_credit_line(lines[i].text):
            return i
    return 0


def countdown_progress(remaining_sec: float, countdown_sec: float = COUNTDOWN_SEC) -> float:
    """remaining > 3s 时返回 0.0（三点全亮呼吸）；最后 3s 内线性映射到 [0.0, 1.0]。"""
    if remaining_sec >= countdown_sec:
        return 0.0
    if remaining_sec <= 0.0:
        return 1.0
    return (countdown_sec - remaining_sec) / countdown_sec


class LyricsController(QObject):
    """在后台线程运行 SMTC 监听与歌词拉取，通过 Qt Signal 安全更新 UI。"""

    lyrics_updated = Signal(str, str)
    progress_updated = Signal(float, bool)
    interlude_updated = Signal(float, bool)
    visibility_suggested = Signal(bool)
    source_updated = Signal(str)
    status_notified = Signal(str, str)

    def __init__(
        self,
        apple_music_only: bool = False,
        enable_netease: bool = True,
        auto_hide_delay: float = 5.0,
        lyric_offset: float = 0.0,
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
        self._auto_hide_delay: float = max(0.0, float(auto_hide_delay))
        self._lyric_offset: float = max(-10.0, min(10.0, float(lyric_offset)))
        self._inactive_since: Optional[float] = None
        self._last_visibility: Optional[bool] = None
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

    def set_auto_hide_delay(self, seconds: float) -> None:
        self._auto_hide_delay = max(0.0, float(seconds))

    def set_lyric_offset(self, offset_sec: float) -> None:
        self._lyric_offset = max(-10.0, min(10.0, float(offset_sec)))

    def _update_visibility(self, is_active: bool) -> None:
        now = time.monotonic()
        if is_active:
            self._inactive_since = None
            target = True
        else:
            if self._inactive_since is None:
                self._inactive_since = now
            target = (now - self._inactive_since) < self._auto_hide_delay

        if target != self._last_visibility:
            self._last_visibility = target
            self.visibility_suggested.emit(target)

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
                self._update_visibility(False)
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
                self._update_visibility(False)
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

            is_active_music = bool(
                state.is_playing
                and not state.is_placeholder
                and doc is not None
                and bool(doc.lines)
            )
            self._update_visibility(is_active_music)

            if track_changed:
                self._emit_lyrics(f"♪ {state.title}", state.artist)
                self.interlude_updated.emit(-1.0, False)
                self.progress_updated.emit(-1.0, False)
                self._start_fetch_thread(state, force_refresh=False)
            elif doc is not None and doc.lines:
                # 叠加用户歌词时间微调（正数=提前显示，负数=延后显示）
                effective_pos = max(0.0, state.position + self._lyric_offset)
                idx = doc.get_line_index(effective_pos)
                first_vocal_idx = find_first_vocal_index(doc.lines)
                first_vocal_ts = doc.lines[first_vocal_idx].time_sec

                if idx < first_vocal_idx:
                    remaining = first_vocal_ts - effective_pos
                    # 前奏很短时不强行闪圆点，直接展示歌名/歌手
                    if first_vocal_ts < INTRO_MIN_DURATION_SEC:
                        self._emit_lyrics(f"♪ {state.title}", state.artist)
                        self.interlude_updated.emit(-1.0, False)
                        self.progress_updated.emit(-1.0, False)
                    # 从头播放前 3.5s 先稳稳展示歌名/歌手；若用户拖动跳过前奏开头则直接进圆点
                    elif effective_pos < INTRO_TITLE_HOLD_SEC:
                        self._emit_lyrics(f"♪ {state.title}", state.artist)
                        self.interlude_updated.emit(-1.0, False)
                        self.progress_updated.emit(-1.0, False)
                    else:
                        self._emit_lyrics("", state.artist)
                        self.progress_updated.emit(-1.0, False)
                        intro_prog = countdown_progress(remaining)
                        self.interlude_updated.emit(intro_prog, state.is_playing)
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
                    interlude_start = line.time_sec + effective_dur + INTERLUDE_TAIL_HOLD_SEC

                    # 长间奏：上一句多留 1.2s 余韵后显示三点，最后 3s 逐点熄灭
                    if (
                        idx + 1 < len(doc.lines)
                        and gap >= INTERLUDE_MIN_GAP_SEC
                        and (next_ts - interlude_start) >= COUNTDOWN_SEC
                        and effective_pos >= interlude_start
                    ):
                        interlude_prog = countdown_progress(next_ts - effective_pos)
                        self._emit_lyrics("", "")
                        self.progress_updated.emit(-1.0, False)
                        self.interlude_updated.emit(interlude_prog, state.is_playing)
                    else:
                        self.interlude_updated.emit(-1.0, False)
                        self._emit_lyrics(line.text, line.translation)
                        progress = max(
                            0.0,
                            min(1.0, (effective_pos - line.time_sec) / effective_dur),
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

    mutex = _acquire_main_mutex()
    if mutex is None:
        return 0

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    overlay = LyricsOverlay(
        llm_available=False,
        apple_music_only=args.apple_only,
    )
    controller = LyricsController(
        apple_music_only=args.apple_only,
        enable_netease=not args.no_netease,
        auto_hide_delay=overlay.auto_hide_delay,
        lyric_offset=overlay.lyric_offset,
    )
    overlay.action_llm.setEnabled(controller.translator.is_available)
    if controller.translator.is_available:
        overlay.action_llm.setText("用 LLM 批量翻译当前歌曲")

    controller.lyrics_updated.connect(overlay.set_lyrics)
    controller.progress_updated.connect(overlay.set_lyric_progress)
    controller.interlude_updated.connect(overlay.set_interlude_progress)
    controller.visibility_suggested.connect(overlay.set_media_visible)
    controller.source_updated.connect(overlay.set_source_label)
    controller.status_notified.connect(overlay.show_tray_message)
    overlay.rematch_requested.connect(controller.request_rematch)
    overlay.llm_translate_requested.connect(controller.request_llm_translate)
    overlay.apple_only_toggled.connect(controller.set_apple_music_only)
    overlay.auto_hide_delay_changed.connect(controller.set_auto_hide_delay)
    overlay.lyric_offset_changed.connect(controller.set_lyric_offset)
    overlay.quit_requested.connect(app.quit)

    app.aboutToQuit.connect(controller.stop)

    # 开启自动隐藏时启动直接静默待命在托盘，等真正播歌且匹配到歌词再自动浮现
    if not overlay._auto_hide:
        overlay.show()
    else:
        overlay.hide()
    controller.start()
    try:
        return app.exec()
    finally:
        _release_main_mutex(mutex)


if __name__ == "__main__":
    raise SystemExit(main())
