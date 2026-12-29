"""Windows SMTC 媒体状态监听器（M1）。

优先读取 Apple Music 的播放状态，并通过本地高精度单调时钟对播放进度进行
线性插值与状态变化校准，解决官方客户端 SMTC timeline 不实时更新的问题。
"""

from __future__ import annotations

import asyncio
import datetime
import time
from dataclasses import dataclass
from typing import Callable, Optional

# 兼容 winrt (推荐，支持 Python 3.12+) 与 winsdk (旧版)
_SMTC_BACKEND: Optional[str] = None
try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )

    _SMTC_BACKEND = "winrt"
except ImportError:
    try:
        from winsdk.windows.media.control import (  # type: ignore[import-not-found]
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )

        _SMTC_BACKEND = "winsdk"
    except ImportError as exc:
        raise ImportError(
            "未找到 SMTC 绑定库。请安装：\n"
            "  pip install winrt-runtime winrt-Windows.Media.Control "
            "winrt-Windows.Foundation winrt-Windows.Foundation.Collections\n"
            "（建议使用 Python 3.13）"
        ) from exc


# Apple Music 在 Windows 上的常见 AppUserModelId 关键字
APPLE_MUSIC_KEYWORDS = ("applemusic", "appleinc.applemusic", "itunes")


@dataclass(frozen=True)
class TrackState:
    """当前媒体会话快照。"""

    source_app: str
    title: str
    artist: str
    album: str
    status: str  # "playing" | "paused" | "stopped" | "closed" | "unknown"
    position: float  # 当前插值后的播放进度（秒）
    duration: float  # 总时长（秒，未知时为 0.0）
    raw_position: float  # SMTC 原始上报的 position（秒）
    is_apple_music: bool
    timestamp: float  # time.monotonic()

    @property
    def track_key(self) -> tuple[str, str, str]:
        return (self.title, self.artist, self.album)

    @property
    def is_playing(self) -> bool:
        return self.status == "playing"


def format_time(seconds: float) -> str:
    """将秒数格式化为 mm:ss。"""
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _status_to_str(status: object) -> str:
    if status == PlaybackStatus.PLAYING:
        return "playing"
    if status == PlaybackStatus.PAUSED:
        return "paused"
    if status == PlaybackStatus.STOPPED:
        return "stopped"
    if status == PlaybackStatus.CLOSED:
        return "closed"
    return "unknown"


def _timedelta_to_seconds(td: Optional[datetime.timedelta]) -> float:
    if td is None:
        return 0.0
    try:
        return max(0.0, td.total_seconds())
    except Exception:
        return 0.0


def _is_apple_music_app(app_id: str) -> bool:
    normalized = app_id.lower().replace(" ", "")
    return any(keyword in normalized for keyword in APPLE_MUSIC_KEYWORDS)


class PositionInterpolator:
    """基于 time.monotonic() 的播放进度线性插值器。"""

    def __init__(self) -> None:
        self._track_key: Optional[tuple[str, str, str]] = None
        self._is_playing: bool = False
        self._anchor_pos: float = 0.0
        self._anchor_mono: float = time.monotonic()
        self._last_raw_pos: Optional[float] = None
        self._last_updated_ts: Optional[float] = None
        self._duration: float = 0.0

    def reset(self) -> None:
        self._track_key = None
        self._is_playing = False
        self._anchor_pos = 0.0
        self._anchor_mono = time.monotonic()
        self._last_raw_pos = None
        self._last_updated_ts = None
        self._duration = 0.0

    def update(
        self,
        track_key: tuple[str, str, str],
        is_playing: bool,
        raw_pos: float,
        duration: float,
        last_updated_time: Optional[datetime.datetime],
    ) -> float:
        """根据最新 SMTC 状态校准锚点，并返回当前平滑后的进度（秒）。"""
        now_mono = time.monotonic()
        updated_ts: Optional[float] = None
        if last_updated_time is not None:
            try:
                if last_updated_time.tzinfo is None:
                    last_updated_time = last_updated_time.replace(
                        tzinfo=datetime.timezone.utc
                    )
                updated_ts = last_updated_time.timestamp()
            except Exception:
                updated_ts = None

        track_changed = track_key != self._track_key
        status_changed = is_playing != self._is_playing
        raw_pos_changed = (
            self._last_raw_pos is None or abs(raw_pos - self._last_raw_pos) > 0.05
        )
        updated_ts_changed = (
            updated_ts is not None
            and self._last_updated_ts is not None
            and abs(updated_ts - self._last_updated_ts) > 0.05
        )

        # 切歌、播放/暂停切换、或 SMTC 推送了新的 timeline 时重新校准
        if track_changed or status_changed or raw_pos_changed or updated_ts_changed:
            calibrated_pos = raw_pos

            # 若正在播放且 SMTC 上报了较新的时间戳，补偿这段尚未推送的耗时
            if is_playing and updated_ts is not None:
                now_utc_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()
                lag = now_utc_ts - updated_ts
                # 仅在合理范围内做补偿，防止异常时钟导致跳变
                max_lag = duration if duration > 0 else 600.0
                if 0.0 <= lag <= max_lag:
                    calibrated_pos = raw_pos + lag

            self._track_key = track_key
            self._is_playing = is_playing
            self._anchor_pos = calibrated_pos
            self._anchor_mono = now_mono
            self._last_raw_pos = raw_pos
            self._last_updated_ts = updated_ts
            self._duration = duration
        else:
            # 时长有时会比标题晚一拍到位
            if duration > 0:
                self._duration = duration

        return self.current_position(now_mono)

    def current_position(self, now_mono: Optional[float] = None) -> float:
        """返回当前插值后的播放进度（秒），不触发 SMTC 读取。"""
        if now_mono is None:
            now_mono = time.monotonic()

        if self._is_playing:
            pos = self._anchor_pos + max(0.0, now_mono - self._anchor_mono)
        else:
            pos = self._anchor_pos

        if self._duration > 0:
            pos = min(pos, self._duration)
        return max(0.0, pos)


class SMTCListener:
    """Windows SMTC 异步监听器。"""

    def __init__(
        self,
        apple_music_only: bool = False,
        poll_interval: float = 0.25,
    ) -> None:
        self.apple_music_only = apple_music_only
        self.poll_interval = poll_interval
        self._manager: Optional[SessionManager] = None
        self._interpolator = PositionInterpolator()
        self._last_state: Optional[TrackState] = None

    @property
    def backend(self) -> str:
        return _SMTC_BACKEND or "unknown"

    async def _ensure_manager(self) -> SessionManager:
        if self._manager is None:
            self._manager = await SessionManager.request_async()
        return self._manager

    def _pick_session(self, manager: SessionManager):
        """优先选择 Apple Music 会话；若未找到且不限制，则回退到当前会话。"""
        apple_sessions = []
        try:
            sessions = manager.get_sessions()
        except Exception:
            sessions = []

        for session in sessions:
            try:
                app_id = session.source_app_user_model_id or ""
            except Exception:
                app_id = ""
            if _is_apple_music_app(app_id):
                apple_sessions.append(session)

        if apple_sessions:
            # 若存在多个 Apple Music 会话，优先正在播放的
            for session in apple_sessions:
                try:
                    info = session.get_playback_info()
                    if info and info.playback_status == PlaybackStatus.PLAYING:
                        return session
                except Exception:
                    continue
            return apple_sessions[0]

        if self.apple_music_only:
            return None

        # 回退到系统当前焦点会话
        try:
            return manager.get_current_session()
        except Exception:
            return None

    async def get_state(self) -> Optional[TrackState]:
        """读取一次当前媒体状态并返回插值后的 TrackState。"""
        try:
            manager = await self._ensure_manager()
            session = self._pick_session(manager)
            if session is None:
                self._interpolator.reset()
                self._last_state = None
                return None

            app_id = session.source_app_user_model_id or "Unknown"
            is_am = _is_apple_music_app(app_id)

            media_props = await session.try_get_media_properties_async()
            title = (media_props.title or "").strip() if media_props else ""
            artist = (media_props.artist or "").strip() if media_props else ""
            album = (media_props.album_title or "").strip() if media_props else ""

            # Apple Music Windows 客户端常把 "歌手 — 专辑" 合并在 artist 字段中
            if not album and artist:
                for sep in (" — ", " – "):
                    if sep in artist:
                        parts = artist.split(sep, 1)
                        artist = parts[0].strip()
                        album = parts[1].strip()
                        break

            playback_info = session.get_playback_info()
            status_str = (
                _status_to_str(playback_info.playback_status)
                if playback_info
                else "unknown"
            )
            is_playing = status_str == "playing"

            timeline = session.get_timeline_properties()
            raw_pos = 0.0
            duration = 0.0
            last_updated = None
            if timeline is not None:
                raw_pos = _timedelta_to_seconds(timeline.position)
                start_sec = _timedelta_to_seconds(timeline.start_time)
                end_sec = _timedelta_to_seconds(timeline.end_time)
                if end_sec > start_sec:
                    duration = end_sec - start_sec
                last_updated = getattr(timeline, "last_updated_time", None)

            interp_pos = self._interpolator.update(
                track_key=(title, artist, album),
                is_playing=is_playing,
                raw_pos=raw_pos,
                duration=duration,
                last_updated_time=last_updated,
            )

            state = TrackState(
                source_app=app_id,
                title=title or "未知曲目",
                artist=artist or "未知歌手",
                album=album,
                status=status_str,
                position=interp_pos,
                duration=duration,
                raw_position=raw_pos,
                is_apple_music=is_am,
                timestamp=time.monotonic(),
            )
            self._last_state = state
            return state
        except Exception:
            # 会话失效或 COM 异常时重置 manager，下次轮询自动重连
            self._manager = None
            return self._last_state

    def get_interpolated_position(self) -> float:
        """高频读取当前平滑进度（无需再次访问 SMTC）。"""
        return self._interpolator.current_position()

    async def list_sessions(self) -> list[tuple[str, str]]:
        """列出当前所有 SMTC 会话的 (app_id, status)，便于调试。"""
        manager = await self._ensure_manager()
        result: list[tuple[str, str]] = []
        try:
            sessions = manager.get_sessions()
        except Exception:
            return result

        for session in sessions:
            try:
                app_id = session.source_app_user_model_id or "Unknown"
                info = session.get_playback_info()
                status = _status_to_str(info.playback_status) if info else "unknown"
                result.append((app_id, status))
            except Exception:
                continue
        return result

    async def watch(
        self,
        on_update: Callable[[Optional[TrackState]], None],
        stop_event: Optional[asyncio.Event] = None,
    ) -> None:
        """持续轮询并回调最新状态。"""
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            state = await self.get_state()
            on_update(state)
            await asyncio.sleep(self.poll_interval)
