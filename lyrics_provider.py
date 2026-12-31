"""歌词拉取、LRC 解析与本地 SQLite 缓存模块（M2/M3 多源回退版）。

数据源优先级：
1. 本地 local_lyrics/ 目录（最高优先级，支持 歌名 - 歌手.lrc / 歌名.lrc）
2. 本地 SQLite 缓存（除非强制重新匹配）
3. 在线多源回退：
   - 含日文假名/CJK 的曲目：优先 网易云音乐 → QQ 音乐 → LRCLIB（原词与翻译天然同轴对齐）
   - 其他曲目（欧美等）：优先 LRCLIB → 网易云音乐 → QQ 音乐
"""

from __future__ import annotations

import base64
import bisect
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import httpx

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_CACHE_PATH = PROJECT_DIR / "lyrics_cache.db"
LOCAL_LYRICS_DIR = PROJECT_DIR / "local_lyrics"
LRCLIB_BASE_URL = "https://lrclib.net/api"
USER_AGENT = "AppleMusicDesktopLyrics/0.3 (Windows SMTC Companion)"

_TIME_TAG_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")
_OFFSET_TAG_RE = re.compile(r"\[offset:\s*([+-]?\d+)\s*\]", re.IGNORECASE)
_META_TAG_RE = re.compile(r"^\[(?:ar|ti|al|by|length|re|ve):.*\]$", re.IGNORECASE)
_BRACKET_NOISE_RE = re.compile(
    r"\s*[\(\[（【][^)\]）】]*(?:deluxe|remaster|explicit|bonus|version|video|album|feat\.|ft\.|with\s)[^)\]）】]*[\)\]）】]",
    re.IGNORECASE,
)
_CJK_OR_KANA_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*]')


@dataclass
class LyricLine:
    """单行带时间轴歌词。"""

    time_sec: float
    text: str
    translation: str = ""


@dataclass
class LyricDocument:
    """一首歌的完整歌词文档。"""

    track_key: str
    title: str
    artist: str
    album: str
    duration: float
    source: str
    lines: list[LyricLine] = field(default_factory=list)
    synced_lrc: str = ""
    translation_lrc: str = ""
    translation_source: str = ""
    plain_lyrics: str = ""
    from_cache: bool = False

    def __post_init__(self) -> None:
        self._times: list[float] = [line.time_sec for line in self.lines]

    def rebuild_index(self) -> None:
        self.lines.sort(key=lambda item: item.time_sec)
        self._times = [line.time_sec for line in self.lines]

    def get_line_index(self, position_sec: float) -> int:
        """返回当前播放进度对应的歌词行索引；尚未到达第一句时返回 -1。"""
        if not self.lines:
            return -1
        return bisect.bisect_right(self._times, position_sec) - 1

    def get_line_at(self, position_sec: float) -> Optional[LyricLine]:
        idx = self.get_line_index(position_sec)
        if idx < 0:
            return None
        return self.lines[idx]


def make_track_key(title: str, artist: str) -> str:
    return f"{title.strip().lower()}|||{artist.strip().lower()}"


def clean_query_text(text: str) -> str:
    """去除 (Deluxe Video Album) / (feat. X) 等干扰词，提高搜索命中率。"""
    cleaned = _BRACKET_NOISE_RE.sub("", text).strip()
    return re.sub(r"\s+", " ", cleaned) or text.strip()


def _sanitize_filename(name: str) -> str:
    return _INVALID_FILENAME_RE.sub("_", name).strip()


def _is_cjk_or_japanese(title: str, artist: str) -> bool:
    return bool(_CJK_OR_KANA_RE.search(f"{title} {artist}"))


def parse_lrc(lrc_text: str) -> list[LyricLine]:
    """解析 LRC 文本为按时间排序的 LyricLine 列表。"""
    if not lrc_text:
        return []

    offset_sec = 0.0
    offset_match = _OFFSET_TAG_RE.search(lrc_text)
    if offset_match:
        try:
            offset_sec = int(offset_match.group(1)) / 1000.0
        except ValueError:
            offset_sec = 0.0

    lines: list[LyricLine] = []
    for raw_line in lrc_text.splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue

        matches = list(_TIME_TAG_RE.finditer(raw_line))
        if not matches:
            continue

        content = _TIME_TAG_RE.sub("", raw_line).strip()
        if not content or _META_TAG_RE.match(raw_line):
            continue

        for match in matches:
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            frac = match.group(3) or "0"
            if len(frac) == 1:
                millis = int(frac) * 100
            elif len(frac) == 2:
                millis = int(frac) * 10
            else:
                millis = int(frac[:3])

            ts = max(0.0, minutes * 60.0 + seconds + millis / 1000.0 + offset_sec)
            lines.append(LyricLine(time_sec=ts, text=content))

    lines.sort(key=lambda item: item.time_sec)
    return lines


def merge_translations(
    lines: list[LyricLine],
    translation_lines: list[LyricLine],
    tolerance_sec: float = 0.8,
) -> list[LyricLine]:
    """按时间轴将翻译行对齐合并到原歌词行中。"""
    if not lines or not translation_lines:
        return lines

    trans_times = [item.time_sec for item in translation_lines]
    for line in lines:
        idx = bisect.bisect_left(trans_times, line.time_sec)
        best_idx = -1
        best_diff = tolerance_sec + 1.0
        for candidate in (idx - 1, idx, idx + 1):
            if 0 <= candidate < len(translation_lines):
                diff = abs(translation_lines[candidate].time_sec - line.time_sec)
                if diff <= tolerance_sec and diff < best_diff:
                    best_diff = diff
                    best_idx = candidate
        if best_idx >= 0:
            text = translation_lines[best_idx].text.strip()
            if text and text != "//":
                line.translation = text
    return lines


def _has_title_match(cand_title: str, target_title: str) -> bool:
    """判断候选歌曲名与目标歌曲名是否有基本相关性（避免完全无关的乱配）。"""
    ct = clean_query_text(cand_title).strip().lower()
    tt = clean_query_text(target_title).strip().lower()
    if not ct or not tt:
        return False
    # 去掉常见标点与空格后比较
    ct_norm = re.sub(r"[\s\-_—–.,!?！？，。:：'\"()\[\]（）【】]+", "", ct)
    tt_norm = re.sub(r"[\s\-_—–.,!?！？，。:：'\"()\[\]（）【】]+", "", tt)
    if not ct_norm or not tt_norm:
        return False
    if ct_norm == tt_norm:
        return True
    if ct_norm in tt_norm or tt_norm in ct_norm:
        return True
    return False


_MIN_MATCH_SCORE = 45.0


def _score_generic(
    cand_title: str,
    cand_artist: str,
    cand_duration: float,
    title: str,
    artist: str,
    duration: float,
) -> float:
    if not _has_title_match(cand_title, title):
        return -1e6

    score = 0.0
    ct = cand_title.strip().lower()
    ca = cand_artist.strip().lower()
    tt = title.strip().lower()
    ta = artist.strip().lower()

    if ct == tt:
        score += 50.0
    elif tt and (tt in ct or ct in tt):
        score += 25.0

    dur_diff: Optional[float] = None
    if duration > 0 and cand_duration > 0:
        dur_diff = abs(cand_duration - duration)
        if dur_diff <= 2.0:
            score += 30.0
        elif dur_diff <= 5.0:
            score += 20.0
        elif dur_diff <= 10.0:
            score += 10.0
        else:
            score -= min(30.0, dur_diff)

    if ca and ta and ta not in ("未知歌手", "unknown artist", "unknown"):
        if ca == ta:
            score += 40.0
        elif ta in ca or ca in ta:
            score += 20.0
        elif dur_diff is not None and dur_diff <= 5.0 and ct == tt:
            # 标题完全相同且时长高度吻合，通常是中日英歌手译名差异（如 Miyuki Nakajima vs 中島みゆき）
            score -= 15.0
        else:
            # 歌手完全不匹配且时长也不吻合时重扣分，防止不同歌手同名歌误匹配
            score -= 35.0
    return score


def _score_candidate(
    item: dict,
    title: str,
    artist: str,
    duration: float,
) -> float:
    """给 LRCLIB 搜索候选打分，越高越匹配。"""
    cand_dur = item.get("duration")
    dur_val = float(cand_dur) if isinstance(cand_dur, (int, float)) else 0.0
    score = _score_generic(
        str(item.get("trackName") or ""),
        str(item.get("artistName") or ""),
        dur_val,
        title,
        artist,
        duration,
    )
    if item.get("syncedLyrics"):
        score += 30.0
    elif item.get("plainLyrics"):
        score += 5.0
    return score


def _decode_b64(text: str) -> str:
    if not text:
        return ""
    try:
        return base64.b64decode(text).decode("utf-8", errors="ignore")
    except Exception:
        return ""


class LyricsCache:
    """轻量级 SQLite 歌词与翻译缓存。"""

    def __init__(self, db_path: Path = DEFAULT_CACHE_PATH) -> None:
        self.db_path = Path(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lyrics_cache (
                    track_key TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    album TEXT DEFAULT '',
                    duration REAL DEFAULT 0,
                    source TEXT DEFAULT '',
                    synced_lrc TEXT DEFAULT '',
                    plain_lyrics TEXT DEFAULT '',
                    translation_lrc TEXT DEFAULT '',
                    translation_source TEXT DEFAULT '',
                    translation_lines_json TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, track_key: str) -> Optional[LyricDocument]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM lyrics_cache WHERE track_key = ?", (track_key,)
            ).fetchone()
        if row is None:
            return None

        lines = parse_lrc(row["synced_lrc"] or "")
        trans_json = row["translation_lines_json"] or ""
        if trans_json:
            try:
                trans_list = json.loads(trans_json)
                if isinstance(trans_list, list) and len(trans_list) == len(lines):
                    for line, trans in zip(lines, trans_list):
                        line.translation = str(trans or "")
            except Exception:
                pass
        elif row["translation_lrc"]:
            merge_translations(lines, parse_lrc(row["translation_lrc"]))

        return LyricDocument(
            track_key=row["track_key"],
            title=row["title"],
            artist=row["artist"],
            album=row["album"] or "",
            duration=float(row["duration"] or 0.0),
            source=row["source"] or "cache",
            lines=lines,
            synced_lrc=row["synced_lrc"] or "",
            translation_lrc=row["translation_lrc"] or "",
            translation_source=row["translation_source"] or "",
            plain_lyrics=row["plain_lyrics"] or "",
            from_cache=True,
        )

    def save(self, doc: LyricDocument) -> None:
        trans_json = json.dumps(
            [line.translation for line in doc.lines],
            ensure_ascii=False,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO lyrics_cache (
                    track_key, title, artist, album, duration, source,
                    synced_lrc, plain_lyrics, translation_lrc,
                    translation_source, translation_lines_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(track_key) DO UPDATE SET
                    title = excluded.title,
                    artist = excluded.artist,
                    album = excluded.album,
                    duration = excluded.duration,
                    source = excluded.source,
                    synced_lrc = excluded.synced_lrc,
                    plain_lyrics = excluded.plain_lyrics,
                    translation_lrc = excluded.translation_lrc,
                    translation_source = excluded.translation_source,
                    translation_lines_json = excluded.translation_lines_json,
                    updated_at = excluded.updated_at
                """,
                (
                    doc.track_key,
                    doc.title,
                    doc.artist,
                    doc.album,
                    doc.duration,
                    doc.source,
                    doc.synced_lrc,
                    doc.plain_lyrics,
                    doc.translation_lrc,
                    doc.translation_source,
                    trans_json,
                    time.time(),
                ),
            )
            conn.commit()

    def save_translations(
        self,
        track_key: str,
        translations: list[str],
        source: str,
    ) -> None:
        trans_json = json.dumps(translations, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE lyrics_cache
                SET translation_lines_json = ?,
                    translation_source = ?,
                    updated_at = ?
                WHERE track_key = ?
                """,
                (trans_json, source, time.time(), track_key),
            )
            conn.commit()


class LyricsProvider:
    """多源歌词拉取器（本地 LRC + LRCLIB + 网易云 + QQ 音乐 + SQLite 缓存）。"""

    def __init__(
        self,
        cache_path: Path = DEFAULT_CACHE_PATH,
        local_dir: Path = LOCAL_LYRICS_DIR,
        timeout: float = 8.0,
        enable_netease_translation: bool = True,
        enable_qq_fallback: bool = True,
    ) -> None:
        self.cache = LyricsCache(cache_path)
        self.local_dir = Path(local_dir)
        self.local_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.enable_netease_translation = enable_netease_translation
        self.enable_qq_fallback = enable_qq_fallback

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )

    def fetch(
        self,
        title: str,
        artist: str,
        album: str = "",
        duration: float = 0.0,
        force_refresh: bool = False,
    ) -> Optional[LyricDocument]:
        """获取指定歌曲的歌词文档（优先本地 LRC，其次缓存，再在线多源回退）。"""
        # 0) 拦截浏览器占位符标题（如 "Firefox 正在播放媒体"），避免乱搜乱缓存
        lowered_title = (title or "").strip().lower()
        if (
            not lowered_title
            or "正在播放媒体" in lowered_title
            or "is playing media" in lowered_title
            or lowered_title in ("未知曲目", "unknown", "unknown title")
        ):
            return None

        # 1) 最高优先级：本地 local_lyrics/ 目录下的 .lrc 文件
        local_doc = self._load_local_lrc(title, artist, album, duration)
        if local_doc is not None:
            return local_doc

        key = make_track_key(title, artist)
        if not force_refresh:
            cached = self.cache.get(key)
            if cached is not None and (cached.lines or cached.plain_lyrics):
                return cached

        # 2) 启用翻译时优先网易云（原词与翻译天然同轴，避免 LRCLIB+网易云混搭导致缺译/错位）
        if self.enable_netease_translation:
            order = ("netease", "qq", "lrclib")
        else:
            order = ("lrclib", "qq")

        plain_fallback: Optional[LyricDocument] = None
        for source in order:
            doc: Optional[LyricDocument] = None
            if source == "lrclib":
                doc = self._fetch_from_lrclib(title, artist, album, duration)
            elif source == "netease" and self.enable_netease_translation:
                doc = self._fetch_from_netease(title, artist, album, duration)
            elif source == "qq" and self.enable_qq_fallback:
                doc = self._fetch_from_qq(title, artist, album, duration)

            if doc is None:
                continue
            if doc.lines:
                # 若 LRCLIB 命中但无翻译，尝试从网易云/QQ 补全翻译
                if self.enable_netease_translation and not any(
                    line.translation for line in doc.lines
                ):
                    tlyric = self._fetch_netease_translation_only(title, artist, duration)
                    if tlyric:
                        merge_translations(doc.lines, parse_lrc(tlyric))
                        if any(line.translation for line in doc.lines):
                            doc.translation_lrc = tlyric
                            doc.translation_source = "netease"
                self.cache.save(doc)
                return doc
            if plain_fallback is None and doc.plain_lyrics:
                plain_fallback = doc

        # 3) 方案 C 自动兜底：当标题搜不到（如 YouTube Music 只上报英文副标题），
        #    用 album + artist + duration 反查同专辑下时长最接近的曲目
        if album and duration > 0 and self.enable_netease_translation:
            album_doc = self._fetch_from_netease_by_album(
                title, artist, album, duration
            )
            if album_doc is not None and album_doc.lines:
                self.cache.save(album_doc)
                return album_doc

        if plain_fallback is not None:
            self.cache.save(plain_fallback)
        return plain_fallback

    def _load_local_lrc(
        self,
        title: str,
        artist: str,
        album: str,
        duration: float,
    ) -> Optional[LyricDocument]:
        if not self.local_dir.exists():
            return None

        safe_title = _sanitize_filename(title)
        safe_artist = _sanitize_filename(artist)
        candidates = [
            f"{safe_title} - {safe_artist}.lrc",
            f"{safe_artist} - {safe_title}.lrc",
            f"{safe_title}.lrc",
        ]
        for filename in candidates:
            path = self.local_dir / filename
            if path.is_file():
                try:
                    raw_lrc = path.read_text(encoding="utf-8-sig")
                except UnicodeDecodeError:
                    raw_lrc = path.read_text(encoding="gb18030", errors="ignore")
                lines = parse_lrc(raw_lrc)
                trans_lrc = ""
                trans_source = ""
                tr_path = path.with_suffix(".tr.lrc")
                if tr_path.is_file():
                    try:
                        trans_lrc = tr_path.read_text(encoding="utf-8-sig")
                    except UnicodeDecodeError:
                        trans_lrc = tr_path.read_text(encoding="gb18030", errors="ignore")
                    merge_translations(lines, parse_lrc(trans_lrc))
                    if any(line.translation for line in lines):
                        trans_source = "local"
                return LyricDocument(
                    track_key=make_track_key(title, artist),
                    title=title,
                    artist=artist,
                    album=album,
                    duration=duration,
                    source=f"local:{path.name}",
                    lines=lines,
                    synced_lrc=raw_lrc,
                    translation_lrc=trans_lrc,
                    translation_source=trans_source,
                    from_cache=False,
                )
        return None

    def _fetch_from_lrclib(
        self,
        title: str,
        artist: str,
        album: str,
        duration: float,
    ) -> Optional[LyricDocument]:
        clean_title = clean_query_text(title)
        clean_artist = clean_query_text(artist)
        clean_album = clean_query_text(album) if album else ""

        with self._client() as client:
            params: dict[str, str | int] = {
                "track_name": title,
                "artist_name": artist,
            }
            if album:
                params["album_name"] = album
            if duration > 0:
                params["duration"] = int(round(duration))

            try:
                resp = client.get(f"{LRCLIB_BASE_URL}/get", params=params)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and (
                        data.get("syncedLyrics") or data.get("plainLyrics")
                    ):
                        return self._build_doc(
                            title, artist, album, duration, data, source="lrclib:get"
                        )
            except Exception:
                pass

            queries = [{"track_name": title, "artist_name": artist}]
            if (clean_title, clean_artist) != (title, artist):
                queries.append({"track_name": clean_title, "artist_name": clean_artist})
            queries.append({"q": f"{clean_title} {clean_artist}".strip()})
            if clean_album:
                queries.append(
                    {
                        "track_name": clean_title,
                        "artist_name": clean_artist,
                        "album_name": clean_album,
                    }
                )

            best_item: Optional[dict] = None
            best_score = -1e9
            for q in queries:
                try:
                    resp = client.get(f"{LRCLIB_BASE_URL}/search", params=q)
                    if resp.status_code != 200:
                        continue
                    items = resp.json()
                    if not isinstance(items, list) or not items:
                        continue
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        if not (item.get("syncedLyrics") or item.get("plainLyrics")):
                            continue
                        score = _score_candidate(item, clean_title, clean_artist, duration)
                        if score >= _MIN_MATCH_SCORE and score > best_score:
                            best_score = score
                            best_item = item
                    if best_item is not None and best_item.get("syncedLyrics"):
                        break
                except Exception:
                    continue

            if best_item is not None:
                return self._build_doc(
                    title, artist, album, duration, best_item, source="lrclib:search"
                )
        return None

    def _build_doc(
        self,
        title: str,
        artist: str,
        album: str,
        duration: float,
        data: dict,
        source: str,
    ) -> LyricDocument:
        synced_lrc = str(data.get("syncedLyrics") or "")
        plain_lyrics = str(data.get("plainLyrics") or "")
        lines = parse_lrc(synced_lrc)
        return LyricDocument(
            track_key=make_track_key(title, artist),
            title=title,
            artist=artist,
            album=album,
            duration=duration or float(data.get("duration") or 0.0),
            source=source,
            lines=lines,
            synced_lrc=synced_lrc,
            plain_lyrics=plain_lyrics,
            from_cache=False,
        )

    def _netease_search_song_ids(
        self,
        client: httpx.Client,
        title: str,
        artist: str,
        duration: float,
    ) -> list[int]:
        clean_title = clean_query_text(title)
        clean_artist = clean_query_text(artist)
        queries = [f"{clean_title} {clean_artist}".strip()]
        if clean_title:
            queries.append(clean_title)

        scored: list[tuple[float, int]] = []
        alias_candidates: list[tuple[float, int]] = []  # 跨语种译名高置信度候选 (dur_diff, id)
        seen_ids: set[int] = set()
        for q_idx, q in enumerate(queries):
            try:
                resp = client.get(
                    "https://music.163.com/api/search/get",
                    params={"s": q, "type": 1, "limit": 6, "offset": 0},
                )
                if resp.status_code != 200:
                    continue
                songs = resp.json().get("result", {}).get("songs", [])
                for rank, song in enumerate(songs):
                    song_id = song.get("id")
                    if not song_id or song_id in seen_ids:
                        continue
                    seen_ids.add(int(song_id))
                    song_name = str(song.get("name") or "")
                    artists = song.get("artists") or []
                    artist_name = " ".join(str(a.get("name") or "") for a in artists)
                    dur_sec = float(song.get("duration") or 0.0) / 1000.0
                    score = _score_generic(
                        song_name, artist_name, dur_sec, clean_title, clean_artist, duration
                    )
                    if score >= _MIN_MATCH_SCORE:
                        scored.append((score, int(song_id)))
                    # 若用完整 "歌名+歌手" 搜索时网易云已通过别名把正确歌曲排在前 2 名，
                    # 且时长误差 <= 1.5s（如 Too Smart / Cheer Chen -> 太聪明 / 陈绮贞 0.2s），高置信度放行
                    elif (
                        q_idx == 0
                        and clean_artist
                        and clean_artist.lower() not in ("未知歌手", "unknown artist", "unknown")
                        and rank < 2
                        and duration > 0
                        and dur_sec > 0
                    ):
                        dur_diff = abs(dur_sec - duration)
                        if dur_diff <= 1.5:
                            alias_candidates.append((dur_diff, int(song_id)))
                if scored:
                    break
            except Exception:
                continue

        if scored:
            scored.sort(key=lambda pair: pair[0], reverse=True)
            return [song_id for _, song_id in scored[:3]]
        if alias_candidates:
            alias_candidates.sort(key=lambda pair: pair[0])
            return [song_id for _, song_id in alias_candidates[:2]]
        return []

    def _fetch_from_netease(
        self,
        title: str,
        artist: str,
        album: str,
        duration: float,
    ) -> Optional[LyricDocument]:
        """从网易云音乐拉取完整双语歌词（同轴 lrc + tlyric）。"""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://music.163.com/",
        }
        try:
            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                song_ids = self._netease_search_song_ids(client, title, artist, duration)
                for song_id in song_ids:
                    resp = client.get(
                        "https://music.163.com/api/song/lyric",
                        params={"id": song_id, "lv": 1, "tv": -1},
                    )
                    if resp.status_code != 200:
                        continue
                    payload = resp.json()
                    lrc = str(payload.get("lrc", {}).get("lyric", "") or "")
                    tlyric = str(payload.get("tlyric", {}).get("lyric", "") or "")
                    lines = parse_lrc(lrc)
                    if not lines:
                        continue
                    trans_source = ""
                    if tlyric:
                        merge_translations(lines, parse_lrc(tlyric))
                        if any(line.translation for line in lines):
                            trans_source = "netease"
                    return LyricDocument(
                        track_key=make_track_key(title, artist),
                        title=title,
                        artist=artist,
                        album=album,
                        duration=duration,
                        source="netease",
                        lines=lines,
                        synced_lrc=lrc,
                        translation_lrc=tlyric,
                        translation_source=trans_source,
                        from_cache=False,
                    )
        except Exception:
            return None
        return None

    def _fetch_from_netease_by_album(
        self,
        title: str,
        artist: str,
        album: str,
        duration: float,
        max_dur_diff: float = 2.8,
    ) -> Optional[LyricDocument]:
        """用 album + artist + duration 在网易云专辑曲目中反查真实歌曲并拉取歌词。"""
        clean_album = clean_query_text(album)
        clean_artist = clean_query_text(artist)
        if not clean_album or duration <= 0:
            return None

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://music.163.com/",
        }
        try:
            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                query = f"{clean_album} {clean_artist}".strip()
                resp = client.get(
                    "https://music.163.com/api/search/get",
                    params={"s": query, "type": 10, "limit": 5, "offset": 0},
                )
                if resp.status_code != 200:
                    return None
                albums = resp.json().get("result", {}).get("albums", [])
                if not albums:
                    return None

                target_artist = clean_artist.lower()
                candidate_ids: list[int] = []
                for alb in albums:
                    alb_id = alb.get("id")
                    alb_artist = str(alb.get("artist", {}).get("name") or "").lower()
                    if not alb_id:
                        continue
                    # 只看同歌手专辑，避免翻唱/合集误匹配
                    if (
                        target_artist
                        and target_artist not in ("未知歌手", "unknown artist", "unknown")
                        and alb_artist
                        and target_artist not in alb_artist
                        and alb_artist not in target_artist
                    ):
                        continue
                    candidate_ids.append(int(alb_id))

                best_song_id: Optional[int] = None
                best_diff = max_dur_diff + 1.0
                for alb_id in candidate_ids[:3]:
                    alb_resp = client.get(
                        f"https://music.163.com/api/v1/album/{alb_id}"
                    )
                    if alb_resp.status_code != 200:
                        continue
                    songs = alb_resp.json().get("songs", [])
                    for song in songs:
                        song_id = song.get("id")
                        dt_ms = song.get("dt") or song.get("duration") or 0
                        if not song_id or not dt_ms:
                            continue
                        dur_sec = float(dt_ms) / 1000.0
                        diff = abs(dur_sec - duration)
                        if diff <= max_dur_diff and diff < best_diff:
                            best_diff = diff
                            best_song_id = int(song_id)

                if best_song_id is None:
                    return None

                lyric_resp = client.get(
                    "https://music.163.com/api/song/lyric",
                    params={"id": best_song_id, "lv": 1, "tv": -1},
                )
                if lyric_resp.status_code != 200:
                    return None
                payload = lyric_resp.json()
                lrc = str(payload.get("lrc", {}).get("lyric", "") or "")
                tlyric = str(payload.get("tlyric", {}).get("lyric", "") or "")
                lines = parse_lrc(lrc)
                if not lines:
                    return None
                trans_source = ""
                if tlyric:
                    merge_translations(lines, parse_lrc(tlyric))
                    if any(line.translation for line in lines):
                        trans_source = "netease"
                return LyricDocument(
                    track_key=make_track_key(title, artist),
                    title=title,
                    artist=artist,
                    album=album,
                    duration=duration,
                    source="netease:album",
                    lines=lines,
                    synced_lrc=lrc,
                    translation_lrc=tlyric,
                    translation_source=trans_source,
                    from_cache=False,
                )
        except Exception:
            return None

    def _fetch_netease_translation_only(
        self, title: str, artist: str, duration: float
    ) -> str:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://music.163.com/",
        }
        try:
            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                song_ids = self._netease_search_song_ids(client, title, artist, duration)
                for song_id in song_ids:
                    resp = client.get(
                        "https://music.163.com/api/song/lyric",
                        params={"id": song_id, "lv": 1, "tv": -1},
                    )
                    if resp.status_code != 200:
                        continue
                    tlyric = str(resp.json().get("tlyric", {}).get("lyric", "") or "")
                    if tlyric.strip():
                        return tlyric
        except Exception:
            return ""
        return ""

    def _fetch_from_qq(
        self,
        title: str,
        artist: str,
        album: str,
        duration: float,
    ) -> Optional[LyricDocument]:
        """从 QQ 音乐拉取完整双语歌词（备用源）。"""
        clean_title = clean_query_text(title)
        clean_artist = clean_query_text(artist)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://y.qq.com/",
        }
        try:
            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                queries = [f"{clean_title} {clean_artist}".strip()]
                if clean_title:
                    queries.append(clean_title)

                scored: list[tuple[float, str]] = []
                seen_mids: set[str] = set()
                for q in queries:
                    resp = client.get(
                        "https://c.y.qq.com/soso/fcgi-bin/client_search_cp",
                        params={"w": q, "format": "json", "p": 1, "n": 6},
                    )
                    if resp.status_code != 200:
                        continue
                    songs = (
                        resp.json()
                        .get("data", {})
                        .get("song", {})
                        .get("list", [])
                    )
                    for song in songs:
                        mid = str(song.get("songmid") or "")
                        if not mid or mid in seen_mids:
                            continue
                        seen_mids.add(mid)
                        song_name = str(song.get("songname") or "")
                        singers = song.get("singer") or []
                        artist_name = " ".join(str(s.get("name") or "") for s in singers)
                        dur_sec = float(song.get("interval") or 0.0)
                        score = _score_generic(
                            song_name,
                            artist_name,
                            dur_sec,
                            clean_title,
                            clean_artist,
                            duration,
                        )
                        if score >= _MIN_MATCH_SCORE:
                            scored.append((score, mid))
                    if scored:
                        break

                scored.sort(key=lambda pair: pair[0], reverse=True)
                for _, mid in scored[:3]:
                    lyric_resp = client.get(
                        "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg",
                        params={
                            "songmid": mid,
                            "format": "json",
                            "nobase64": 0,
                        },
                    )
                    if lyric_resp.status_code != 200:
                        continue
                    payload = lyric_resp.json()
                    lrc = _decode_b64(str(payload.get("lyric") or ""))
                    tlyric = _decode_b64(str(payload.get("trans") or ""))
                    lines = parse_lrc(lrc)
                    if not lines:
                        continue
                    trans_source = ""
                    if tlyric:
                        merge_translations(lines, parse_lrc(tlyric))
                        if any(line.translation for line in lines):
                            trans_source = "qq"
                    return LyricDocument(
                        track_key=make_track_key(title, artist),
                        title=title,
                        artist=artist,
                        album=album,
                        duration=duration,
                        source="qq",
                        lines=lines,
                        synced_lrc=lrc,
                        translation_lrc=tlyric,
                        translation_source=trans_source,
                        from_cache=False,
                    )
        except Exception:
            return None
        return None
