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

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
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
        get_style = user32.GetWindowLongW
        set_style = user32.SetWindowLongW
        ex_style = get_style(hwnd, _GWL_EXSTYLE)
        if enable:
            ex_style |= _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        else:
            ex_style &= ~_WS_EX_TRANSPARENT
        set_style(hwnd, _GWL_EXSTYLE, ex_style)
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


class OutlinedLabel(QLabel):
    """带柔和阴影、描边与卡拉 OK 逐字羽化扫光 + 呼吸感的透明歌词标签。"""

    def __init__(
        self,
        text: str = "",
        color: str = "#FFFFFF",
        parent: Optional[QWidget] = None,
        enable_sweep: bool = False,
    ) -> None:
        super().__init__(text, parent)
        self._text_color = QColor(color)
        self._unplayed_color = QColor(255, 255, 255, 118)
        self._outline_color = QColor(0, 0, 0, 210)
        self._shadow_color = QColor(0, 0, 0, 145)
        self._enable_sweep = enable_sweep
        self._progress: float = -1.0  # < 0 表示关闭扫光，直接纯色绘制
        self._is_playing: bool = False
        self._breath_phase: float = 0.0
        self._fade_alpha: float = 1.0
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_progress(self, progress: float, is_playing: bool) -> None:
        self._progress = progress
        self._is_playing = is_playing
        self.update()

    def set_breath_phase(self, phase: float) -> None:
        self._breath_phase = phase
        if self._enable_sweep and 0.0 <= self._progress <= 1.0:
            self.update()

    def set_fade_alpha(self, alpha: float) -> None:
        self._fade_alpha = max(0.0, min(1.0, alpha))
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        text = self.text()
        if not text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if self._fade_alpha < 0.999:
            painter.setOpacity(self._fade_alpha)

        font = self.font()
        painter.setFont(font)
        fm = QFontMetrics(font)
        rect = self.contentsRect().adjusted(8, 3, -8, -3)

        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine)

        # 1) 柔和阴影 + 4 方向细描边（严格限制在控件矩形内，避免 Windows 分层窗口报错）
        painter.setPen(self._shadow_color)
        painter.drawText(rect.translated(1, 2), flags, elided)

        painter.setPen(QPen(self._outline_color, 1))
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            painter.drawText(rect.translated(dx, dy), flags, elided)

        # 2) 普通纯色模式（副行翻译 / 等待提示 / 暂停未开始）
        if not (self._enable_sweep and 0.0 <= self._progress <= 1.0):
            painter.setPen(self._text_color)
            painter.drawText(rect, flags, elided)
            painter.end()
            return

        # 3) 光波起伏：逐字亚像素缩放 + 轻微上浮 + 羽化渐变填充 + 呼吸光晕
        text_width = max(1, fm.horizontalAdvance(elided))
        text_left = rect.x() + (rect.width() - text_width) / 2.0
        text_height = fm.height()
        text_top = rect.y() + (rect.height() - text_height) / 2.0
        baseline_y = text_top + fm.ascent()
        center_y = rect.center().y()

        # 随时间轻微呼吸的波峰与羽化宽度（暂停时优雅定格）
        breath = 0.5 + 0.5 * math.sin(self._breath_phase) if self._is_playing else 0.35
        avg_char_w = max(10.0, text_width / max(1, len(elided)))
        sigma_px = max(18.0, avg_char_w * WAVE_SIGMA_CHARS)
        feather = min(text_width * 0.28, max(22.0, font.pointSizeF() * (1.45 + 0.55 * breath)))

        # 进度头：0% 在最左（全灰），100% 离开最右（全亮白）
        sweep_x = text_left + (text_width + feather) * self._progress
        wave_center_x = text_left + text_width * self._progress
        # 首尾柔和淡出波峰振幅，切句时自然浮起、收尾平稳回落
        edge_fade = math.sin(math.pi * max(0.0, min(1.0, self._progress)))
        amp = (WAVE_SCALE_AMP + 0.02 * (breath - 0.5)) * (0.45 + 0.55 * edge_fade)
        float_px = WAVE_FLOAT_PX * (0.35 + 0.65 * edge_fade)

        # 用前缀宽度精确算出每个字符的固定槽位，保留英文 kerning 且整行不抖动
        prefix_w = 0.0
        for idx, ch in enumerate(elided):
            next_w = float(fm.horizontalAdvance(elided[: idx + 1]))
            char_w = max(0.0, next_w - prefix_w)
            char_left = text_left + prefix_w
            char_cx = char_left + char_w * 0.5
            prefix_w = next_w

            if ch == " ":
                continue

            # 高斯钟形曲线计算当前字的缩放与上浮
            dist = char_cx - wave_center_x
            wave = math.exp(-(dist * dist) / (2.0 * sigma_px * sigma_px))
            scale = 1.0 + amp * wave
            lift = -float_px * wave

            # 计算当前字相对于光线前沿的亮白填充比例（0=全灰白，1=全亮白）
            t_fill = max(0.0, min(1.0, (sweep_x - char_cx) / max(1.0, feather)))
            # 平滑 smoothstep 曲线让明暗过渡更柔和
            t_fill = t_fill * t_fill * (3.0 - 2.0 * t_fill)

            painter.save()
            painter.translate(char_cx, center_y + lift)
            painter.scale(scale, scale)
            painter.translate(-char_cx, -center_y)

            draw_x = char_left
            # 底层阴影 + 4 方向描边随字同步缩放
            painter.setPen(self._shadow_color)
            painter.drawText(int(round(draw_x + 1)), int(round(baseline_y + 2)), ch)

            painter.setPen(QPen(self._outline_color, 1))
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                painter.drawText(int(round(draw_x + dx)), int(round(baseline_y + dy)), ch)

            # 波峰处柔和呼吸微光（仅在播放中且接近光线中心时出现）
            if self._is_playing and wave > 0.25 and 0.01 < self._progress < 0.99:
                glow_alpha = int((34 + 38 * breath) * wave)
                painter.setPen(QColor(255, 255, 255, glow_alpha))
                painter.drawText(int(round(draw_x)), int(round(baseline_y - 1)), ch)
                painter.drawText(int(round(draw_x)), int(round(baseline_y + 1)), ch)

            # 混合未唱灰白 (alpha 118) 与已唱纯亮白 (alpha 255)
            alpha = int(round(118 + (255 - 118) * t_fill))
            painter.setPen(QColor(255, 255, 255, alpha))
            painter.drawText(int(round(draw_x)), int(round(baseline_y)), ch)

            painter.restore()

        painter.end()


class LyricsOverlay(QWidget):
    """桌面歌词悬浮窗主窗口。"""

    rematch_requested = Signal()
    llm_translate_requested = Signal()
    translation_toggled = Signal(bool)
    apple_only_toggled = Signal(bool)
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
        self._apple_music_only: bool = bool(apple_music_only)
        self._font_size: int = max(14, min(48, int(self._config.get("font_size", 24))))
        self._llm_available = llm_available
        self._drag_offset: Optional[QPoint] = None
        self._hovered: bool = False

        self._setup_window()
        self._setup_ui()
        self._setup_tray()
        self._setup_breath_timer()
        self._apply_font_size()
        self._apply_position()
        self.set_locked(self._locked, save=False)

    def _setup_breath_timer(self) -> None:
        self._anim_start = time.monotonic()
        self._secondary_fade_start: float = 0.0
        self._breath_timer = QTimer(self)
        self._breath_timer.setInterval(33)  # ~30 FPS 丝滑呼吸感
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

        menu.addSeparator()

        action_font_up = QAction("字体增大 (+2)", self)
        action_font_up.triggered.connect(lambda: self.adjust_font_size(2))
        menu.addAction(action_font_up)

        action_font_down = QAction("字体减小 (-2)", self)
        action_font_down.triggered.connect(lambda: self.adjust_font_size(-2))
        menu.addAction(action_font_down)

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

    def set_locked(self, locked: bool, save: bool = True) -> None:
        self._locked = bool(locked)
        self.action_lock.setChecked(self._locked)
        if self._locked:
            self.toolbar.setVisible(False)
            self._hovered = False

        # Qt 属性 + Win32 原生样式双重保证鼠标穿透生效
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self._locked)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, self._locked)
        self.show()
        QTimer.singleShot(
            30, lambda: _set_windows_click_through(int(self.winId()), self._locked)
        )

        if save:
            self._config["locked"] = self._locked
            save_ui_config(self._config)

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

    def show_tray_message(self, title: str, message: str) -> None:
        self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 2500)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        # 仅在未锁定且悬停时绘制极淡的背景框，方便拖动定位
        if self._hovered and not self._locked:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(18, 18, 22, 110))
            painter.setPen(QPen(QColor(255, 255, 255, 60), 1))
            painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 12, 12)
            painter.end()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        if not self._locked:
            self._hovered = True
            self.toolbar.setVisible(True)
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if not self._locked:
            self._hovered = False
            self.toolbar.setVisible(False)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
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
