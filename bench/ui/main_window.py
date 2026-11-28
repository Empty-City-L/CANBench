"""主窗口：左侧通道导航 + 右侧页面堆栈 + 底部状态条。"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMainWindow, QStackedWidget,
                               QStatusBar, QVBoxLayout, QWidget)

from .. import theme
from . import widgets as W


# ------------------------------------------------------------------ 配置
def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home())) / "CanBench"
    base.mkdir(parents=True, exist_ok=True)
    return base / "config.json"


CONFIG_VERSION = 2


@dataclass
class AppConfig:
    config_version: int = CONFIG_VERSION
    can_port: str = ""
    can_baud: int = 115200
    can_protocol: str = "ecan_trans"   # 实机为 ECAN-S01 透明模式
    can_bitrate: int = 500
    ttl_port: str = ""
    ttl_baud: int = 115200
    rs232_port: str = ""
    rs232_baud: int = 115200
    rs485_port: str = ""
    rs485_baud: int = 9600
    can_tx_id: str = "123"
    can_tx_data: str = "11 22 33 44"
    can_presets: List[str] = field(default_factory=list)
    serial_tx_text: str = "AT\r\n"
    last_page: int = 0

    @classmethod
    def load(cls) -> "AppConfig":
        try:
            raw = json.loads(config_path().read_text("utf-8"))
        except Exception:
            return cls()
        cfg = cls()
        for k, v in raw.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)
        cls._migrate(cfg, int(raw.get("config_version", 1) or 1))
        return cfg

    @staticmethod
    def _migrate(cfg: "AppConfig", from_version: int) -> None:
        """旧配置文件里可能存着过时默认值，逐版修正。

        v1 的 CAN 默认协议是 slcan，但实机 CAN 口是 ECAN-S01（透明模式）。
        旧文件会把 slcan 带进来，导致打开端口后一帧都收不到——这里按版本号
        纠正一次，之后用户自己的选择会正常保存。
        """
        if from_version < 2 and cfg.can_protocol == "slcan":
            cfg.can_protocol = "ecan_trans"
            if not cfg.can_baud or cfg.can_baud == 115200:
                cfg.can_baud = 115200
        cfg.config_version = CONFIG_VERSION

    def save(self) -> None:
        try:
            config_path().write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False),
                                     "utf-8")
        except Exception:
            pass


# ------------------------------------------------------------------ 导航栏
class NavRail(QWidget):
    """自绘通道导航：色块 + 标题 + 副标题，选中项左侧亮条。"""

    changed = Signal(int)

    ITEMS: List[Tuple[str, str, str]] = [
        ("CAN", "分析台", theme.ACCENT_CAN),
        ("TTL", "3.3V 串口", theme.ACCENT_TTL),
        ("RS232", "标准电平", theme.ACCENT_232),
        ("RS485", "差分总线", theme.ACCENT_485),
        ("工具台", "位定时 · 解码", theme.ACCENT_TOOL),
    ]

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Rail")
        self.setFixedWidth(184)
        self._current = 0
        self._hover = -1
        self.setMouseTracking(True)
        self._top = 62
        self._row_h = 58

    def current(self) -> int:
        return self._current

    def set_current(self, idx: int, emit: bool = True) -> None:
        idx = max(0, min(idx, len(self.ITEMS) - 1))
        if idx == self._current and emit:
            return
        self._current = idx
        self.update()
        if emit:
            self.changed.emit(idx)

    def sizeHint(self) -> QSize:
        return QSize(184, 600)

    # ---- 交互 ----
    def _index_at(self, y: int) -> int:
        if y < self._top:
            return -1
        idx = (y - self._top) // self._row_h
        return idx if 0 <= idx < len(self.ITEMS) else -1

    def mouseMoveEvent(self, e) -> None:
        idx = self._index_at(int(e.position().y()))
        if idx != self._hover:
            self._hover = idx
            self.update()

    def leaveEvent(self, e) -> None:
        self._hover = -1
        self.update()

    def mousePressEvent(self, e) -> None:
        idx = self._index_at(int(e.position().y()))
        if idx >= 0:
            self.set_current(idx)
            self.changed.emit(idx)

    # ---- 绘制 ----
    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#0B0D10"))

        # 品牌区
        p.setPen(QColor(theme.TEXT))
        f = theme.ui_font(13)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.drawText(QRectF(18, 18, 160, 20), Qt.AlignmentFlag.AlignLeft, "CAN BENCH")
        p.setFont(theme.mono_font(8))
        p.setPen(QColor(theme.TEXT_FAINT))
        p.drawText(QRectF(18, 38, 170, 14), Qt.AlignmentFlag.AlignLeft,
                   "MD-UCDL · C3CAN 分析台")

        # 分隔线
        p.setPen(QColor(theme.LINE))
        p.drawLine(16, 56, self.width() - 16, 56)

        for i, (title, sub, accent) in enumerate(self.ITEMS):
            y = self._top + i * self._row_h
            rect = QRectF(8, y + 3, self.width() - 16, self._row_h - 8)
            selected = i == self._current
            if selected:
                bg = QColor(theme.BG_CARD)
                p.setBrush(bg)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(rect, 7, 7)
                p.setBrush(QColor(accent))
                p.drawRoundedRect(QRectF(rect.left(), rect.top() + 7, 2.5, rect.height() - 14),
                                  1.2, 1.2)
            elif i == self._hover:
                p.setBrush(QColor(theme.BG_HOVER))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(rect, 7, 7)

            # 色块
            sq = QRectF(rect.left() + 14, rect.top() + 15, 6, 6)
            p.setBrush(QColor(accent if selected else theme.TEXT_FAINT))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(sq)

            f = theme.ui_font(11)
            if selected:
                f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(QColor(theme.TEXT if selected else theme.TEXT_DIM))
            p.drawText(QRectF(rect.left() + 30, rect.top() + 9, rect.width() - 40, 18),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)

            p.setFont(theme.ui_font(9))
            p.setPen(QColor(theme.TEXT_MUTE if selected else theme.TEXT_FAINT))
            p.drawText(QRectF(rect.left() + 30, rect.top() + 27, rect.width() - 40, 16),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, sub)

        # 底部版本
        p.setFont(theme.mono_font(8))
        p.setPen(QColor(theme.TEXT_FAINT))
        p.drawText(QRectF(18, self.height() - 30, self.width() - 30, 16),
                   Qt.AlignmentFlag.AlignLeft, "v2.0 · 四通道")


# ------------------------------------------------------------------ 状态条
class StatusStrip(QWidget):
    """窗口底部细状态条：连接状态、计数、时间。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedHeight(28)
        self.setStyleSheet(f"background:{theme.BG_PANEL}; border-top:1px solid {theme.LINE};")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(10)
        self.dot = W.Dot()
        self.state = QLabel("未连接")
        self.state.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:11px;")
        self.detail = QLabel("")
        self.detail.setStyleSheet(
            f"color:{theme.TEXT_FAINT}; font-size:11px; font-family:'Cascadia Mono','Consolas';")
        self.right = QLabel("")
        self.right.setStyleSheet(
            f"color:{theme.TEXT_FAINT}; font-size:11px; font-family:'Cascadia Mono','Consolas';")
        lay.addWidget(self.dot)
        lay.addWidget(self.state)
        lay.addWidget(self.detail, 1)
        lay.addWidget(self.right)

    def set_state(self, text: str, color: str, detail: str = "") -> None:
        self.state.setText(text)
        self.state.setStyleSheet(f"color:{theme.TEXT}; font-size:11px;")
        self.dot.set_color(color)
        if detail:
            self.detail.setText(detail)

    def set_detail(self, text: str) -> None:
        self.detail.setText(text)

    def set_right(self, text: str) -> None:
        self.right.setText(text)


# ------------------------------------------------------------------ 主窗口
class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = AppConfig.load()
        self.setWindowTitle("CAN Bench — MD-UCDL / C3CAN 四通道调试台")
        self.setMinimumSize(1000, 620)
        self._fit_to_screen()

        from .can_page import CanPage
        from .serial_page import SerialPage
        from .tools_page import ToolsPage

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.nav = NavRail()
        root.addWidget(self.nav)

        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(0)

        self.stack = QStackedWidget()
        self.can_page = CanPage(self.cfg, self._status)
        self.ttl_page = SerialPage(self.cfg, "ttl", self._status)
        self.rs232_page = SerialPage(self.cfg, "rs232", self._status)
        self.rs485_page = SerialPage(self.cfg, "rs485", self._status)
        self.tools_page = ToolsPage()
        for page in (self.can_page, self.ttl_page, self.rs232_page, self.rs485_page,
                     self.tools_page):
            self.stack.addWidget(page)
        rlay.addWidget(self.stack, 1)

        self.status = StatusStrip()
        rlay.addWidget(self.status)
        root.addWidget(right, 1)
        self.setCentralWidget(central)

        self.nav.changed.connect(self._switch)
        self.nav.set_current(int(self.cfg.last_page or 0), emit=False)
        self._switch(int(self.cfg.last_page or 0))

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(1000)
        self._tick()

        self._install_shortcuts()

    def _fit_to_screen(self) -> None:
        """按可用桌面区域决定初始尺寸，避免高分屏缩放下窗口超出屏幕。"""
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        if avail is None:
            self.resize(1360, 860)
            return
        w = min(1440, int(avail.width() * 0.92))
        h = min(900, int(avail.height() * 0.9))
        self.resize(max(1000, w), max(620, h))
        self.move(avail.center().x() - self.width() // 2,
                  max(avail.top(), avail.center().y() - self.height() // 2))

    # ---- 页面切换 ----
    def _switch(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.build_qss(NavRail.ITEMS[idx][2]))
        self.nav.set_current(idx, emit=False)
        self.cfg.last_page = idx

    def _status(self, text: str, color: str, detail: str = "") -> None:
        self.status.set_state(text, color, detail)

    def _tick(self) -> None:
        self.status.set_right(time.strftime("%Y-%m-%d %H:%M:%S"))

    def _install_shortcuts(self) -> None:
        def bind(seq: str, fn) -> None:
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(fn)

        bind("Ctrl+1", lambda: self.nav.set_current(0))
        bind("Ctrl+2", lambda: self.nav.set_current(1))
        bind("Ctrl+3", lambda: self.nav.set_current(2))
        bind("Ctrl+4", lambda: self.nav.set_current(3))
        bind("Ctrl+5", lambda: self.nav.set_current(4))
        bind("Ctrl+L", self._clear_current)
        bind("F5", self._toggle_current)
        bind("Ctrl+O", self._open_current)

    def _current_page(self):
        return self.stack.currentWidget()

    def _clear_current(self) -> None:
        page = self._current_page()
        if hasattr(page, "action_clear"):
            page.action_clear()

    def _toggle_current(self) -> None:
        page = self._current_page()
        if hasattr(page, "action_pause"):
            page.action_pause()

    def _open_current(self) -> None:
        page = self._current_page()
        if hasattr(page, "action_toggle_link"):
            page.action_toggle_link()

    def closeEvent(self, event) -> None:
        for page in (self.can_page, self.ttl_page, self.rs232_page, self.rs485_page):
            try:
                page.shutdown()
            except Exception:
                pass
        self.cfg.save()
        super().closeEvent(event)
