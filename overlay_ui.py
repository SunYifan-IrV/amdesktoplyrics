"""PySide6 桌面透明悬浮歌词窗与系统托盘控制（M3）。

特性：
- 无边框、置顶、背景全透明
- 双行歌词显示：原文（主行）+ 中文翻译（副行），带清晰文字阴影/描边
- 未锁定时支持鼠标拖动、悬停显示轻量控制栏（锁定、字号 +/-、重新匹配、翻译开关）
- 锁定时启用 Windows 原生鼠标穿透（WS_EX_TRANSPARENT | WS_EX_LAYERED）
- 系统托盘图标与右键菜单
- 自动保存窗口位置、字号、翻译开关等设置到 config.json
"""

from __future__ import annotations

import ctypes
import json
import math
import sys
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"

# 光波起伏动画参数（可按喜好直接微调）
WAVE_SCALE_AMP = 0.12     # 光线中心最大放大比例（0.12 = 112%）
WAVE_SIGMA_CHARS = 2.2    # 波浪影响半径（单位：约多少个字宽）
WAVE_FLOAT_PX = 2.0       # 光线中心轻微上浮像素

# Windows API 常量（用于可靠的鼠标穿透）
_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020


def _set_windows_click_through(hwnd: int, enable: bool) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if enable:
            ex_style |= _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        else:
            ex_style &= ~_WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, ex_style)
        # 刷新非客户区/扩展样式，确保 Windows 立即生效（SWP_NOMOVE|NOSIZE|NOZORDER|FRAMECHANGED）
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0027)
    except Exception:
        pass


def create_tray_icon() -> QIcon:
    """用 QPainter 绘制简洁的音符托盘图标，无需外部图片文件。"""
    size = 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # 圆角深粉/玫瑰红背景（呼应 Apple Music 视觉）
    painter.setBrush(QColor("#FA2D48"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)

    # 白色音符
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawEllipse(16, 36, 14, 11)
    painter.drawEllipse(34, 32, 14, 11)
    painter.drawRect(27, 17, 4, 24)
    painter.drawRect(45, 13, 4, 24)
    path = QPainterPath()
    path.moveTo(27, 17)
    path.lineTo(49, 13)
    path.lineTo(49, 19)
    path.lineTo(27, 23)
    path.closeSubpath()
    painter.drawPath(path)

    painter.end()
    return QIcon(pixmap)


def load_ui_config() -> dict:
    defaults = {
        "x": None,
        "y": None,
        "font_size": 24,
        "show_translation": True,
        "enable_sweep": True,
        "enable_wave_scale": True,
        "auto_hide": True,
        "auto_hide_delay": 5.0,
        "lyric_offset": 0.0,
        "locked": False,
    }
    if not CONFIG_PATH.exists():
        return defaults
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update(data)
    except Exception:
        pass
    return defaults


def save_ui_config(config: dict) -> None:
    try:
        CONFIG_PATH.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def _make_soft_shadow_image(
    size_w: int,
    size_h: int,
    full_path: QPainterPath,
    opacity: float = 0.52,
    blur_scale: int = 3,
) -> QImage:
    """用离屏降采样+双线性升采样生成柔和扩散阴影（零硬黑边、零额外依赖、极快）。"""
    img = QImage(max(1, size_w), max(1, size_h), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(opacity)
    p.fillPath(full_path, QColor(0, 0, 0, 255))
    p.end()

    # 两次双线性降采样→升采样形成柔和扩散光晕，类似 CSS text-shadow: 0 4px 16px rgba(0,0,0,.45)
    small_w = max(1, size_w // blur_scale)
    small_h = max(1, size_h // blur_scale)
    blurred = img.scaled(
        small_w,
        small_h,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    ).scaled(
        size_w,
        size_h,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    # 轻微二次柔化让边缘更干净通透
    small_w2 = max(1, size_w // max(2, blur_scale - 1))
    small_h2 = max(1, size_h // max(2, blur_scale - 1))
    blurred = blurred.scaled(
        small_w2,
        small_h2,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    ).scaled(
        size_w,
        size_h,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    return blurred


class OutlinedLabel(QLabel):
    """参考 Apple Music / LyricGlow / AMLL 设计的歌词标签：
    - 切句时预缓存矢量 QPainterPath 与柔和扩散阴影（无丑陋硬黑边）
    - 每帧以纯浮点变换 fillPath()，彻底消除 DirectWrite 整数像素抖动与卡顿
    - 支持 60 FPS 逐字羽化填充、光波缩放、轻微上浮与呼吸微光
    """

    def __init__(
        self,
        text: str = "",
        color: str = "#FFFFFF",
        parent: Optional[QWidget] = None,
        enable_sweep: bool = False,
    ) -> None:
        super().__init__(text, parent)
        self._text_color = QColor(color)
        self._enable_sweep = enable_sweep
        self._sweep_enabled: bool = True
        self._wave_scale_enabled: bool = True
        self._progress: float = -1.0  # < 0 表示关闭扫光，直接纯色绘制
        self._interlude_progress: float = -1.0  # >= 0 表示前奏/间奏三点呼吸倒计时
        self._is_playing: bool = False
        self._breath_phase: float = 0.0
        self._fade_alpha: float = 1.0

        # 缓存状态（仅在文本、字号或尺寸变化时重建）
        self._cache_key: Optional[tuple[str, str, float, int, int]] = None
        self._elided: str = ""
        self._text_left: float = 0.0
        self._text_width: float = 1.0
        self._center_y: float = 0.0
        self._full_path: QPainterPath = QPainterPath()
        self._glyph_items: list[tuple[float, QPainterPath]] = []  # (char_cx, path)
        self._shadow_img: Optional[QImage] = None

        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def _invalidate_cache(self) -> None:
        self._cache_key = None

    def setText(self, text: str) -> None:  # type: ignore[override]
        if self.text() != text:
            super().setText(text)
            self._invalidate_cache()

    def setFont(self, font: QFont) -> None:  # type: ignore[override]
        super().setFont(font)
        self._invalidate_cache()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._invalidate_cache()

    def get_text_hit_rect(self) -> QRectF:
        """返回紧贴歌词文字（或三点倒计时）的命中矩形（局部坐标），空内容返回空矩形。"""
        if self._enable_sweep and 0.0 <= self._interlude_progress <= 1.0:
            rect = QRectF(self.contentsRect())
            base_r = max(4.4, min(11.0, self.font().pointSizeF() * 0.24))
            spacing = base_r * 3.9
            half_w = spacing + base_r + 14.0
            half_h = base_r + 12.0
            cx, cy = rect.center().x(), rect.center().y()
            return QRectF(cx - half_w, cy - half_h, half_w * 2.0, half_h * 2.0)

        if not self.text():
            return QRectF()
        self._ensure_cache()
        if not self._elided:
            return QRectF()
        fm = QFontMetricsF(self.font())
        half_h = fm.height() * 0.5 + 6.0
        return QRectF(
            self._text_left - 10.0,
            self._center_y - half_h,
            self._text_width + 20.0,
            half_h * 2.0,
        )

    def set_progress(self, progress: float, is_playing: bool) -> None:
        if abs(progress - self._progress) > 0.0005 or is_playing != self._is_playing:
            self._progress = progress
            self._is_playing = is_playing
            self.update()

    def set_interlude_progress(self, progress: float, is_playing: bool) -> None:
        if (
            abs(progress - self._interlude_progress) > 0.0005
            or is_playing != self._is_playing
        ):
            self._interlude_progress = progress
            self._is_playing = is_playing
            self.update()

    def set_sweep_enabled(self, enabled: bool) -> None:
        self._sweep_enabled = bool(enabled)
        self.update()

    def set_wave_scale_enabled(self, enabled: bool) -> None:
        self._wave_scale_enabled = bool(enabled)
        self.update()

    def set_breath_phase(self, phase: float) -> None:
        self._breath_phase = phase
        if (
            self._enable_sweep
            and self._is_playing
            and (
                (self._sweep_enabled and 0.0 <= self._progress <= 1.0)
                or 0.0 <= self._interlude_progress <= 1.0
            )
        ):
            self.update()

    def set_fade_alpha(self, alpha: float) -> None:
        self._fade_alpha = max(0.0, min(1.0, alpha))
        self.update()

    def _ensure_cache(self) -> None:
        text = self.text()
        font = self.font()
        w = max(1, self.width())
        h = max(1, self.height())
        key = (text, font.family(), float(font.pointSizeF()), w, h)
        if key == self._cache_key:
            return
        self._cache_key = key

        self._glyph_items = []
        self._full_path = QPainterPath()
        self._shadow_img = None
        if not text:
            self._elided = ""
            return

        fm = QFontMetricsF(font)
        rect = QRectF(self.contentsRect()).adjusted(12.0, 4.0, -12.0, -4.0)
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        text_width = max(1.0, fm.horizontalAdvance(elided))
        text_left = rect.x() + (rect.width() - text_width) / 2.0
        baseline_y = rect.y() + (rect.height() - fm.height()) / 2.0 + fm.ascent()
        center_y = rect.center().y()

        self._elided = elided
        self._text_left = text_left
        self._text_width = text_width
        self._center_y = center_y

        # 一次性构建整行与逐字矢量路径（彻底避免每帧 DirectWrite 布局与像素抖动）
        self._full_path.addText(QPointF(text_left, baseline_y), font, elided)

        prefix_w = 0.0
        for idx, ch in enumerate(elided):
            next_w = fm.horizontalAdvance(elided[: idx + 1])
            char_w = max(0.0, next_w - prefix_w)
            char_left = text_left + prefix_w
            char_cx = char_left + char_w * 0.5
            prefix_w = next_w

            if ch == " ":
                continue
            glyph_path = QPainterPath()
            glyph_path.addText(QPointF(char_left, baseline_y), font, ch)
            self._glyph_items.append((char_cx, glyph_path))

        # 预生成柔和扩散阴影（零硬黑边）
        self._shadow_img = _make_soft_shadow_image(
            w,
            h,
            self._full_path,
            opacity=0.58 if self._enable_sweep else 0.50,
            blur_scale=3,
        )

    def _paint_interlude_dots(self, painter: QPainter) -> None:
        """绘制稳重的前奏/间奏三点倒计时：慢呼吸、无晃动、最后 3 秒从右往左顿挫消失。"""
        rect = QRectF(self.contentsRect())
        cx = rect.center().x()
        cy = rect.center().y()
        base_r = max(4.4, min(11.0, self.font().pointSizeF() * 0.24))
        spacing = base_r * 3.9
        progress = max(0.0, min(1.0, self._interlude_progress))

        # 稳重的整体慢呼吸（约 5.3s 一周期，不上下晃动）
        if self._is_playing:
            breath = 0.5 + 0.5 * math.sin(self._breath_phase * 0.42)
        else:
            breath = 0.5

        for i in range(3):
            # 从右往左依次消失：i=2 (最右) 先消失，i=0 (最左) 最后消失
            order = 2 - i
            seg_start = order / 3.0
            seg_end = (order + 1) / 3.0

            if progress <= seg_start:
                fade_out = 0.0
            elif progress >= seg_end:
                fade_out = 1.0
            else:
                # 在每秒前 22% 内干脆收束消失，后 78% 稳稳停顿，形成明确的 3-2-1 节拍顿挫感
                local_t = (progress - seg_start) / (seg_end - seg_start)
                if local_t >= 0.22:
                    fade_out = 1.0
                else:
                    t = local_t / 0.22
                    # ease-in cubic：起势干脆，收尾利落
                    fade_out = t * t * t

            remain = 1.0 - fade_out
            if remain <= 0.01:
                continue

            # 最后 3 秒进入倒计时节奏后，其余留下的点稳住亮度不再继续呼吸干扰
            if progress > 0.0:
                dot_scale = 0.45 + 0.55 * remain
                alpha = int(round(242 * remain))
                glow_factor = 0.14 * remain
            else:
                dot_scale = 0.97 + 0.06 * breath
                alpha = int(round(202 + 46 * breath))
                glow_factor = 0.10 + 0.10 * breath

            r = base_r * dot_scale
            dx = (i - 1) * spacing
            dot_center = QPointF(cx + dx, cy)

            # 柔和扩散阴影（零硬黑边）
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, int(round(alpha * 0.26))))
            painter.drawEllipse(dot_center + QPointF(0.0, 2.2), r * 1.35, r * 1.35)

            # 克制的柔光
            painter.setBrush(QColor(255, 255, 255, int(round(alpha * glow_factor))))
            painter.drawEllipse(dot_center, r * 1.42, r * 1.42)

            # 主圆点
            painter.setBrush(QColor(255, 255, 255, alpha))
            painter.drawEllipse(dot_center, r, r)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        # 前奏/间奏三点呼吸倒计时模式
        if self._enable_sweep and 0.0 <= self._interlude_progress <= 1.0:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._paint_interlude_dots(painter)
            painter.end()
            return

        text = self.text()
        if not text:
            return
        self._ensure_cache()
        if not self._elided:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if self._fade_alpha < 0.999:
            painter.setOpacity(self._fade_alpha)

        # 1) 柔和扩散投影（类似 Apple Music / LyricGlow 的通透浮动感）
        if self._shadow_img is not None:
            painter.drawImage(QPointF(0.0, 2.5), self._shadow_img)

        # 2) 普通纯色模式（副行中文翻译 / 等待提示 / 占位符提示 / 用户关闭扫光）
        if not (self._enable_sweep and self._sweep_enabled and 0.0 <= self._progress <= 1.0):
            painter.fillPath(self._full_path, self._text_color)
            painter.end()
            return

        # 3) 亚像素光波起伏 + 羽化渐变填充 + 柔和呼吸微光
        text_left = self._text_left
        text_width = self._text_width
        center_y = self._center_y
        font = self.font()

        breath = 0.5 + 0.5 * math.sin(self._breath_phase) if self._is_playing else 0.35
        avg_char_w = max(10.0, text_width / max(1, len(self._elided)))
        sigma_px = max(20.0, avg_char_w * WAVE_SIGMA_CHARS)
        feather = min(text_width * 0.30, max(24.0, font.pointSizeF() * (1.5 + 0.5 * breath)))

        sweep_x = text_left + (text_width + feather) * self._progress
        wave_center_x = text_left + text_width * self._progress
        edge_fade = math.sin(math.pi * max(0.0, min(1.0, self._progress)))
        amp = (WAVE_SCALE_AMP + 0.02 * (breath - 0.5)) * (0.45 + 0.55 * edge_fade)
        float_px = WAVE_FLOAT_PX * (0.35 + 0.65 * edge_fade)

        inv_2sigma2 = 1.0 / (2.0 * sigma_px * sigma_px)
        inv_feather = 1.0 / max(1.0, feather)
        is_mid_playing = self._is_playing and 0.01 < self._progress < 0.99
        glow_base = 30.0 + 36.0 * breath

        for char_cx, glyph_path in self._glyph_items:
            dist = char_cx - wave_center_x
            wave = math.exp(-(dist * dist) * inv_2sigma2)

            t_fill = (sweep_x - char_cx) * inv_feather
            if t_fill < 0.0:
                t_fill = 0.0
            elif t_fill > 1.0:
                t_fill = 1.0
            t_fill = t_fill * t_fill * (3.0 - 2.0 * t_fill)

            painter.save()
            if self._wave_scale_enabled:
                scale = 1.0 + amp * wave
                lift = -float_px * wave
                painter.translate(char_cx, center_y + lift)
                painter.scale(scale, scale)
                painter.translate(-char_cx, -center_y)

            # 极柔和前沿白光呼吸（用低透明半粗描边产生真实光晕，无硬黑边）
            if is_mid_playing and wave > 0.22:
                glow_pen = QPen(QColor(255, 255, 255, int(glow_base * wave)), 2.4)
                glow_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.strokePath(glyph_path, glow_pen)

            # 灰白未唱 (alpha 118) -> 纯亮白已唱 (alpha 255)
            alpha = int(118 + 137 * t_fill)
            painter.fillPath(glyph_path, QColor(255, 255, 255, alpha))

            painter.restore()

        painter.end()


class LyricsOverlay(QWidget):
    """桌面歌词悬浮窗主窗口。"""

    rematch_requested = Signal()
    llm_translate_requested = Signal()
    translation_toggled = Signal(bool)
    apple_only_toggled = Signal(bool)
    auto_hide_delay_changed = Signal(float)
    lyric_offset_changed = Signal(float)
    quit_requested = Signal()

    def __init__(
        self,
        llm_available: bool = False,
        apple_music_only: bool = False,
    ) -> None:
        super().__init__()
        self._config = load_ui_config()
        self._locked: bool = bool(self._config.get("locked", False))
        self._show_translation: bool = bool(self._config.get("show_translation", True))
        self._enable_sweep: bool = bool(self._config.get("enable_sweep", True))
        self._enable_wave_scale: bool = bool(self._config.get("enable_wave_scale", True))
        self._auto_hide: bool = bool(self._config.get("auto_hide", True))
        try:
            self._auto_hide_delay: float = max(0.0, float(self._config.get("auto_hide_delay", 5.0)))
        except (TypeError, ValueError):
            self._auto_hide_delay = 5.0
        try:
            self._lyric_offset: float = float(self._config.get("lyric_offset", 0.0))
        except (TypeError, ValueError):
            self._lyric_offset = 0.0
        self._media_should_show: bool = True
        self._fade_target: float = 1.0
        self._fade_anim_start: float = 0.0
        self._fade_from: float = 1.0
        self._fade_duration: float = 0.22
        self._fade_active: bool = False
        self._apple_music_only: bool = bool(apple_music_only)
        self._font_size: int = max(14, min(48, int(self._config.get("font_size", 24))))
        self._llm_available = llm_available
        self._drag_offset: Optional[QPoint] = None
        self._hovered: bool = False
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(150)  # 150ms 防鼠标快速划过误触
        self._hover_timer.timeout.connect(self._activate_hover)

        self._setup_window()
        self._setup_ui()
        self._setup_tray()
        self._setup_breath_timer()
        self._apply_font_size()
        self._apply_position()
        self.set_locked(self._locked, save=False, reveal_if_unlocked=False)

    def _setup_breath_timer(self) -> None:
        self._anim_start = time.monotonic()
        self._secondary_fade_start: float = 0.0
        self._breath_timer = QTimer(self)
        self._breath_timer.setInterval(16)  # ~60 FPS 丝滑光波起伏与呼吸
        self._breath_timer.timeout.connect(self._on_breath_tick)
        self._breath_timer.start()

    def _on_breath_tick(self) -> None:
        now = time.monotonic()
        phase = (now - self._anim_start) * 2.8
        self.primary_label.set_breath_phase(phase)

        # 副行翻译切句时柔和淡入（160ms）
        if self._secondary_fade_start > 0.0:
            elapsed = now - self._secondary_fade_start
            if elapsed >= 0.16:
                self._secondary_fade_start = 0.0
                self.secondary_label.set_fade_alpha(1.0)
            else:
                self.secondary_label.set_fade_alpha(0.35 + 0.65 * (elapsed / 0.16))

        # 悬浮窗自动显隐淡入/淡出
        if self._fade_active:
            t = min(1.0, (now - self._fade_anim_start) / max(0.05, self._fade_duration))
            # smoothstep
            t = t * t * (3.0 - 2.0 * t)
            opacity = self._fade_from + (self._fade_target - self._fade_from) * t
            self.setWindowOpacity(opacity)
            if t >= 1.0:
                self._fade_active = False
                if self._fade_target <= 0.001:
                    self.hide()
                else:
                    self.setWindowOpacity(1.0)

    def _setup_window(self) -> None:
        self.setWindowTitle("Apple Music 桌面歌词")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(620)
        self.resize(900, 130)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 8, 14, 10)
        root.setSpacing(4)

        # 悬停控制栏（未锁定时显示）
        self.toolbar = QWidget(self)
        self.toolbar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        tb_layout = QHBoxLayout(self.toolbar)
        tb_layout.setContentsMargins(0, 0, 0, 2)
        tb_layout.setSpacing(6)
        tb_layout.addStretch()

        btn_style = (
            "QPushButton {"
            "  background-color: rgba(25, 25, 28, 185);"
            "  color: #FFFFFF;"
            "  border: 1px solid rgba(255, 255, 255, 65);"
            "  border-radius: 6px;"
            "  padding: 3px 9px;"
            "  font-size: 12px;"
            "}"
            "QPushButton:hover {"
            "  background-color: rgba(250, 45, 72, 220);"
            "}"
        )

        self.btn_font_down = QPushButton("A-", self.toolbar)
        self.btn_font_down.setStyleSheet(btn_style)
        self.btn_font_down.setToolTip("减小字号")
        self.btn_font_down.clicked.connect(lambda: self.adjust_font_size(-2))

        self.btn_font_up = QPushButton("A+", self.toolbar)
        self.btn_font_up.setStyleSheet(btn_style)
        self.btn_font_up.setToolTip("增大字号")
        self.btn_font_up.clicked.connect(lambda: self.adjust_font_size(2))

        self.btn_trans = QPushButton(
            "译: 开" if self._show_translation else "译: 关", self.toolbar
        )
        self.btn_trans.setStyleSheet(btn_style)
        self.btn_trans.setToolTip("显示/隐藏中文翻译")
        self.btn_trans.clicked.connect(self.toggle_translation)

        self.btn_rematch = QPushButton("重匹配", self.toolbar)
        self.btn_rematch.setStyleSheet(btn_style)
        self.btn_rematch.setToolTip("重新匹配当前歌曲歌词")
        self.btn_rematch.clicked.connect(self.rematch_requested.emit)

        self.btn_lock = QPushButton("锁定穿透", self.toolbar)
        self.btn_lock.setStyleSheet(btn_style)
        self.btn_lock.setToolTip("锁定位置并开启鼠标穿透（可在托盘右键解锁）")
        self.btn_lock.clicked.connect(lambda: self.set_locked(True))

        for btn in (
            self.btn_font_down,
            self.btn_font_up,
            self.btn_trans,
            self.btn_rematch,
            self.btn_lock,
        ):
            tb_layout.addWidget(btn)
        tb_layout.addStretch()

        self.toolbar.setVisible(False)
        root.addWidget(self.toolbar)

        # 主歌词（原文，启用逐字羽化扫光与呼吸感）
        self.primary_label = OutlinedLabel(
            "♪ 等待 Apple Music 播放...", "#FFFFFF", self, enable_sweep=True
        )
        self.primary_label.set_sweep_enabled(self._enable_sweep)
        self.primary_label.set_wave_scale_enabled(self._enable_wave_scale)
        self.primary_label.setMinimumHeight(42)
        root.addWidget(self.primary_label)

        # 副歌词（中文翻译）
        self.secondary_label = OutlinedLabel("", "#F5F5F7", self, enable_sweep=False)
        self.secondary_label.setMinimumHeight(30)
        self.secondary_label.setVisible(self._show_translation)
        root.addWidget(self.secondary_label)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(create_tray_icon(), self)
        self.tray.setToolTip("Apple Music 桌面歌词")

        menu = QMenu()
        self.action_source = QAction("来源：等待播放...", self)
        self.action_source.setEnabled(False)
        menu.addAction(self.action_source)

        self.action_apple_only = QAction("仅监听 Apple Music 桌面端", self)
        self.action_apple_only.setCheckable(True)
        self.action_apple_only.setChecked(self._apple_music_only)
        self.action_apple_only.triggered.connect(self._on_apple_only_toggled)
        menu.addAction(self.action_apple_only)

        menu.addSeparator()

        self.action_lock = QAction("锁定 / 鼠标穿透", self)
        self.action_lock.setCheckable(True)
        self.action_lock.setChecked(self._locked)
        self.action_lock.triggered.connect(lambda checked: self.set_locked(checked))
        menu.addAction(self.action_lock)

        self.action_trans = QAction("显示中文翻译", self)
        self.action_trans.setCheckable(True)
        self.action_trans.setChecked(self._show_translation)
        self.action_trans.triggered.connect(self._set_show_translation)
        menu.addAction(self.action_trans)

        self.action_sweep = QAction("逐字扫光高亮", self)
        self.action_sweep.setCheckable(True)
        self.action_sweep.setChecked(self._enable_sweep)
        self.action_sweep.triggered.connect(self._set_sweep_enabled)
        menu.addAction(self.action_sweep)

        self.action_wave = QAction("光波大小变化", self)
        self.action_wave.setCheckable(True)
        self.action_wave.setChecked(self._enable_wave_scale)
        self.action_wave.setEnabled(self._enable_sweep)
        self.action_wave.triggered.connect(self._set_wave_scale_enabled)
        menu.addAction(self.action_wave)

        menu.addSeparator()

        self.action_auto_hide = QAction("无歌/暂停时自动隐藏", self)
        self.action_auto_hide.setCheckable(True)
        self.action_auto_hide.setChecked(self._auto_hide)
        self.action_auto_hide.triggered.connect(self._set_auto_hide)
        menu.addAction(self.action_auto_hide)

        self.delay_menu = QMenu("自动隐藏延迟", menu)
        self._delay_group = QActionGroup(self)
        self._delay_group.setExclusive(True)
        self._delay_actions: dict[float, QAction] = {}
        for sec, label in (
            (0.0, "立即 (0 秒)"),
            (3.0, "3 秒"),
            (5.0, "5 秒"),
            (10.0, "10 秒"),
            (30.0, "30 秒"),
        ):
            act = QAction(label, self)
            act.setCheckable(True)
            act.setChecked(abs(self._auto_hide_delay - sec) < 0.01)
            act.triggered.connect(lambda _c=False, s=sec: self._set_auto_hide_delay(s))
            self._delay_group.addAction(act)
            self.delay_menu.addAction(act)
            self._delay_actions[sec] = act

        self.delay_menu.addSeparator()
        self.action_custom_delay = QAction("自定义...", self)
        self.action_custom_delay.triggered.connect(self._prompt_custom_delay)
        self.delay_menu.addAction(self.action_custom_delay)
        self.delay_menu.setEnabled(self._auto_hide)
        self._update_delay_menu_label()
        menu.addMenu(self.delay_menu)

        menu.addSeparator()

        action_font_up = QAction("字体增大 (+2)", self)
        action_font_up.triggered.connect(lambda: self.adjust_font_size(2))
        menu.addAction(action_font_up)

        action_font_down = QAction("字体减小 (-2)", self)
        action_font_down.triggered.connect(lambda: self.adjust_font_size(-2))
        menu.addAction(action_font_down)

        self.offset_menu = QMenu("歌词时间微调", menu)
        for delta, label in (
            (1.0, "提前 1.0 秒"),
            (0.5, "提前 0.5 秒"),
            (-0.5, "延后 0.5 秒"),
            (-1.0, "延后 1.0 秒"),
        ):
            act = QAction(label, self)
            act.triggered.connect(lambda _c=False, d=delta: self._adjust_lyric_offset(d))
            self.offset_menu.addAction(act)
        self.offset_menu.addSeparator()
        act_reset_offset = QAction("重置 (0.0 秒)", self)
        act_reset_offset.triggered.connect(lambda: self._set_lyric_offset(0.0))
        self.offset_menu.addAction(act_reset_offset)
        self._update_offset_menu_label()
        menu.addMenu(self.offset_menu)

        menu.addSeparator()

        action_rematch = QAction("重新匹配歌词", self)
        action_rematch.triggered.connect(self.rematch_requested.emit)
        menu.addAction(action_rematch)

        self.action_llm = QAction("用 LLM 批量翻译当前歌曲", self)
        self.action_llm.setEnabled(self._llm_available)
        if not self._llm_available:
            self.action_llm.setText("用 LLM 批量翻译（未配置 .env）")
        self.action_llm.triggered.connect(self.llm_translate_requested.emit)
        menu.addAction(self.action_llm)

        menu.addSeparator()

        action_quit = QAction("退出", self)
        action_quit.triggered.connect(self.quit_requested.emit)
        menu.addAction(action_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.set_locked(not self._locked)

    def _on_apple_only_toggled(self, checked: bool) -> None:
        self._apple_music_only = bool(checked)
        self.apple_only_toggled.emit(self._apple_music_only)

    def set_source_label(self, label: str) -> None:
        text = f"来源：{label}" if label else "来源：等待播放..."
        self.action_source.setText(text)
        self.tray.setToolTip(f"Apple Music 桌面歌词（{text}）")

    def _apply_font_size(self) -> None:
        primary_font = QFont("Microsoft YaHei UI", self._font_size, QFont.Weight.Bold)
        secondary_font = QFont(
            "Microsoft YaHei UI",
            max(12, int(self._font_size * 0.72)),
            QFont.Weight.DemiBold,
        )
        self.primary_label.setFont(primary_font)
        self.secondary_label.setFont(secondary_font)
        # 多预留一点上下缓冲，避免光线波峰放大 12% + 上浮 2px 时裁切或越界
        self.primary_label.setMinimumHeight(self._font_size + 28)
        self.secondary_label.setMinimumHeight(max(24, int(self._font_size * 0.72) + 14))
        self.primary_label.update()
        self.secondary_label.update()

    def _apply_position(self) -> None:
        x = self._config.get("x")
        y = self._config.get("y")
        if isinstance(x, int) and isinstance(y, int):
            self.move(x, y)
            return

        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            pos_x = geo.x() + (geo.width() - self.width()) // 2
            pos_y = geo.y() + geo.height() - self.height() - 40
            self.move(pos_x, pos_y)

    def adjust_font_size(self, delta: int) -> None:
        self._font_size = max(14, min(48, self._font_size + delta))
        self._apply_font_size()
        self._config["font_size"] = self._font_size
        save_ui_config(self._config)

    def toggle_translation(self) -> None:
        self._set_show_translation(not self._show_translation)

    def _set_show_translation(self, show: bool) -> None:
        self._show_translation = bool(show)
        self.secondary_label.setVisible(self._show_translation)
        self.btn_trans.setText("译: 开" if self._show_translation else "译: 关")
        self.action_trans.setChecked(self._show_translation)
        self._config["show_translation"] = self._show_translation
        save_ui_config(self._config)
        self.translation_toggled.emit(self._show_translation)

    def _set_sweep_enabled(self, enabled: bool) -> None:
        self._enable_sweep = bool(enabled)
        self.primary_label.set_sweep_enabled(self._enable_sweep)
        self.action_sweep.setChecked(self._enable_sweep)
        self.action_wave.setEnabled(self._enable_sweep)
        self._config["enable_sweep"] = self._enable_sweep
        save_ui_config(self._config)

    def _set_wave_scale_enabled(self, enabled: bool) -> None:
        self._enable_wave_scale = bool(enabled)
        self.primary_label.set_wave_scale_enabled(self._enable_wave_scale)
        self.action_wave.setChecked(self._enable_wave_scale)
        self._config["enable_wave_scale"] = self._enable_wave_scale
        save_ui_config(self._config)

    @property
    def auto_hide_delay(self) -> float:
        return self._auto_hide_delay

    @property
    def lyric_offset(self) -> float:
        return self._lyric_offset

    def _update_offset_menu_label(self) -> None:
        val = self._lyric_offset
        if abs(val) < 0.01:
            desc = "0.0s"
        elif val > 0:
            desc = f"提前 {val:.1f}s"
        else:
            desc = f"延后 {-val:.1f}s"
        self.offset_menu.setTitle(f"歌词时间微调（{desc}）")

    def _adjust_lyric_offset(self, delta: float) -> None:
        self._set_lyric_offset(round(self._lyric_offset + delta, 1))

    def _set_lyric_offset(self, value: float) -> None:
        self._lyric_offset = max(-10.0, min(10.0, float(value)))
        self._config["lyric_offset"] = self._lyric_offset
        save_ui_config(self._config)
        self._update_offset_menu_label()
        self.lyric_offset_changed.emit(self._lyric_offset)

    def _update_delay_menu_label(self) -> None:
        val = self._auto_hide_delay
        num_str = f"{int(val)}" if abs(val - round(val)) < 0.01 else f"{val:.1f}"
        self.delay_menu.setTitle(f"自动隐藏延迟（{num_str} 秒）")

    def _set_auto_hide(self, enabled: bool) -> None:
        self._auto_hide = bool(enabled)
        self.action_auto_hide.setChecked(self._auto_hide)
        self.delay_menu.setEnabled(self._auto_hide)
        self._config["auto_hide"] = self._auto_hide
        save_ui_config(self._config)
        self.set_media_visible(self._media_should_show)

    def _set_auto_hide_delay(self, seconds: float) -> None:
        self._auto_hide_delay = max(0.0, float(seconds))
        self._config["auto_hide_delay"] = self._auto_hide_delay
        save_ui_config(self._config)
        matched = False
        for sec, act in self._delay_actions.items():
            is_match = abs(self._auto_hide_delay - sec) < 0.01
            act.setChecked(is_match)
            if is_match:
                matched = True
        self.action_custom_delay.setText(
            "自定义..."
            if matched
            else f"自定义...（当前 {self._auto_hide_delay:g} 秒）"
        )
        self._update_delay_menu_label()
        self.auto_hide_delay_changed.emit(self._auto_hide_delay)

    def _prompt_custom_delay(self) -> None:
        val, ok = QInputDialog.getDouble(
            None,
            "自动隐藏延迟",
            "暂停或无歌后等待多少秒隐藏歌词窗：",
            value=self._auto_hide_delay,
            minValue=0.0,
            maxValue=300.0,
            decimals=1,
        )
        if ok:
            self._set_auto_hide_delay(val)

    def set_media_visible(self, visible: bool) -> None:
        self._media_should_show = bool(visible)
        should_show = True
        if self._auto_hide:
            # 未锁定且鼠标正在悬停拖动/操作时，暂时保持可见
            if self._hovered and not self._locked:
                should_show = True
            else:
                should_show = self._media_should_show

        if should_show:
            self._fade_active = False
            self._fade_target = 1.0
            self.setWindowOpacity(1.0)
            if not self.isVisible():
                self.show()
                QTimer.singleShot(
                    30, lambda: _set_windows_click_through(int(self.winId()), self._locked)
                )
            self.update()
        else:
            if not self.isVisible():
                return
            self._hovered = False
            self.toolbar.setVisible(False)
            self._fade_from = self.windowOpacity()
            self._fade_target = 0.0
            self._fade_duration = 0.25
            self._fade_anim_start = time.monotonic()
            self._fade_active = True

    def set_locked(
        self,
        locked: bool,
        save: bool = True,
        reveal_if_unlocked: bool = True,
    ) -> None:
        self._locked = bool(locked)
        self.action_lock.setChecked(self._locked)
        if self._locked:
            self.toolbar.setVisible(False)
            self._hovered = False

        # 只使用 Win32 WS_EX_TRANSPARENT 切换鼠标穿透，避免 setWindowFlag 重建 HWND 导致丢位置/样式卡死
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self._locked)
        if self.isVisible():
            _set_windows_click_through(int(self.winId()), self._locked)
            QTimer.singleShot(
                30, lambda: _set_windows_click_through(int(self.winId()), self._locked)
            )

        if save:
            self._config["locked"] = self._locked
            save_ui_config(self._config)

        # 如果之前因自动隐藏而隐藏了，用户手动解锁时立即浮现方便拖动定位
        if reveal_if_unlocked and not self._locked and not self.isVisible():
            self.setWindowOpacity(1.0)
            self.show()
            _set_windows_click_through(int(self.winId()), False)

        self.update()

    def set_lyrics(self, primary: str, secondary: str = "") -> None:
        if self.primary_label.text() != primary:
            self.primary_label.setText(primary)
            self.primary_label.update()
        if self.secondary_label.text() != secondary:
            self.secondary_label.setText(secondary)
            if secondary:
                self._secondary_fade_start = time.monotonic()
                self.secondary_label.set_fade_alpha(0.35)
            else:
                self._secondary_fade_start = 0.0
                self.secondary_label.set_fade_alpha(1.0)
            self.secondary_label.update()
        self.secondary_label.setVisible(self._show_translation and bool(secondary))

    def set_lyric_progress(self, progress: float, is_playing: bool) -> None:
        self.primary_label.set_progress(progress, is_playing)

    def set_interlude_progress(self, progress: float, is_playing: bool) -> None:
        self.primary_label.set_interlude_progress(progress, is_playing)

    def show_tray_message(self, title: str, message: str) -> None:
        self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 2500)

    def _activate_hover(self) -> None:
        if not self._locked and self.underMouse():
            self._hovered = True
            self.toolbar.setVisible(True)
            self.update()

    def _compute_tight_hit_rect(self) -> QRectF:
        """合并主/副歌词的真实文字命中矩形（窗口坐标）。"""
        hit = QRectF()
        for label in (self.primary_label, self.secondary_label):
            if not label.isVisible():
                continue
            r = label.get_text_hit_rect()
            if r.isEmpty():
                continue
            top_left = QPointF(label.mapTo(self, r.topLeft().toPoint()))
            mapped = QRectF(top_left, r.size())
            hit = mapped if hit.isEmpty() else hit.united(mapped)
        return hit

    def paintEvent(self, event) -> None:  # type: ignore[override]
        # 未锁定时：
        # - 已激活悬停：画整个控制框，方便鼠标上移点 A- / A+ / 锁定穿透
        # - 未激活悬停：只在真实歌词文字紧贴的小矩形画 alpha=2 命中层，周围空白完全穿透零误触
        if not self._locked:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self._hovered:
                painter.setBrush(QColor(18, 18, 22, 125))
                painter.setPen(QPen(QColor(255, 255, 255, 70), 1))
                painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 12, 12)
            else:
                tight = self._compute_tight_hit_rect()
                if not tight.isEmpty():
                    painter.setBrush(QColor(0, 0, 0, 2))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(tight.intersected(QRectF(self.rect())), 10, 10)
            painter.end()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        if not self._locked:
            self._hover_timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hover_timer.stop()
        if not self._locked:
            self._hovered = False
            self.toolbar.setVisible(False)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._hover_timer.stop()
            self._hovered = True
            self.toolbar.setVisible(True)
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if (
            not self._locked
            and self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None:
            self._drag_offset = None
            pos = self.pos()
            self._config["x"] = pos.x()
            self._config["y"] = pos.y()
            save_ui_config(self._config)
        super().mouseReleaseEvent(event)
