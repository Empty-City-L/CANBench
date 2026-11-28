"""共用控件：卡片、指标块、表格模型、日志台、曲线与仪表盘。

所有控件都直接用 QPainter 绘制，不依赖图标字体与第三方图表库，
保证打包成单 exe 后外观一致。
"""
from __future__ import annotations

import csv
import math
import time
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Sequence

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QPointF, QRectF, QSize,
                            Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath,
                           QPen, QPolygonF, QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QPlainTextEdit, QSizePolicy, QStyle, QStyledItemDelegate,
                               QTableView, QVBoxLayout, QWidget)

from .. import theme


# ------------------------------------------------------------------ 基础
class Card(QFrame):
    """带标题栏的面板容器。"""

    def __init__(self, title: str = "", parent: Optional[QWidget] = None,
                 margins: tuple[int, int, int, int] = (12, 10, 12, 12)):
        super().__init__(parent)
        self.setObjectName("Card")
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(*margins)
        self._outer.setSpacing(8)
        self.header = QHBoxLayout()
        self.header.setSpacing(8)
        self._title = QLabel(title.upper() if title else "")
        self._title.setObjectName("CardTitle")
        if title:
            self.header.addWidget(self._title)
            self.header.addStretch(1)
            self._outer.addLayout(self.header)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        self._outer.addLayout(self.body, 1)

    def add_action(self, widget: QWidget) -> None:
        self.header.addWidget(widget)

    def set_title(self, text: str) -> None:
        self._title.setText(text.upper())


class Panel(QFrame):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Panel")


class Chip(QLabel):
    """状态胶囊：● 已连接。"""

    def __init__(self, text: str = "", color: str = theme.TEXT_DIM,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._dot = color
        self.set_text(text, color)
        f = self.font()
        f.setPointSize(9)
        self.setFont(f)

    def set_text(self, text: str, color: Optional[str] = None) -> None:
        if color:
            self._dot = color
        self.setText(f'<span style="color:{self._dot};">●</span> '
                     f'<span style="color:{theme.TEXT_DIM};">{text}</span>')
        self.setTextFormat(Qt.TextFormat.RichText)


class Metric(QWidget):
    """小指标块：上方说明、下方等宽数值。"""

    def __init__(self, label: str, value: str = "0", unit: str = "",
                 accent: Optional[str] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self.cap = QLabel(label)
        self.cap.setObjectName("MetricLabel")
        self.val = QLabel(value)
        self.val.setObjectName("MetricValue")
        self.unit = QLabel(unit)
        self.unit.setObjectName("MetricLabel")
        self.val.setStyleSheet(f"color:{accent or theme.TEXT};")
        row = QHBoxLayout()
        row.setSpacing(3)
        row.addWidget(self.val)
        row.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        lay.addWidget(self.cap)
        lay.addLayout(row)
        self.setMinimumWidth(78)

    def set_value(self, text: str, unit: Optional[str] = None) -> None:
        self.val.setText(text)
        if unit is not None:
            self.unit.setText(unit)


def hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(f"color:{theme.LINE}; background:{theme.LINE}; max-height:1px;")
    return line


class SectionLabel(QLabel):
    def __init__(self, text: str, parent: Optional[QWidget] = None):
        super().__init__(text.upper(), parent)
        self.setObjectName("CardTitle")


def small_label(text: str, dim: bool = True) -> QLabel:
    lab = QLabel(text)
    if dim:
        lab.setObjectName("Hint")
    return lab


# ------------------------------------------------------------------ 日志台
class LogConsole(QPlainTextEdit):
    """带等级着色的运行日志。最多保留 4000 行。"""

    COLORS = {
        "info": theme.TEXT_DIM,
        "ok": theme.OK,
        "warn": theme.WARN,
        "error": theme.ERR,
        "tx": theme.TEXT,
        "rx": theme.TEXT,
        "debug": theme.TEXT_FAINT,
    }

    def __init__(self, max_lines: int = 4000, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Mono")
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setMaximumBlockCount(max_lines)
        self.setFont(theme.mono_font(9))
        self.setStyleSheet(
            f"background:{theme.BG_CARD}; border:1px solid {theme.LINE};"
            f"border-radius:6px; padding:6px; color:{theme.TEXT_DIM};")

    def log(self, level: str, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        esc = (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        color = self.COLORS.get(level, theme.TEXT_DIM)
        self.appendHtml(
            f'<span style="color:{theme.TEXT_FAINT};">{stamp}</span> '
            f'<span style="color:{color};">{esc}</span>')
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())

    def plain(self, text: str) -> None:
        self.appendPlainText(text)


# ------------------------------------------------------------------ 表格
def fmt_ts(ts: float) -> str:
    """把秒级时间戳格式化为 HH:MM:SS.mmm。"""
    try:
        lt = time.localtime(ts)
        ms = int((ts - int(ts)) * 1000)
        return f"{time.strftime('%H:%M:%S', lt)}.{ms:03d}"
    except (OSError, OverflowError, ValueError):
        return f"{ts:.3f}"


@dataclass
class FrameRow:
    ts: float
    dir: str          # RX / TX
    kind: str         # STD / EXT / RTR / EXT-RTR
    can_id: str
    dlc: int
    data: str
    ascii: str
    count: int = 1
    raw: object = None


class FrameTableModel(QAbstractTableModel):
    """CAN 报文表模型：环形缓冲 + 过滤 + 重复帧合并。"""

    HEADERS = ("时间", "方向", "类型", "ID", "DLC", "数据", "ASCII", "计")
    COL_TS, COL_DIR, COL_KIND, COL_ID, COL_DLC, COL_DATA, COL_ASCII, COL_COUNT = range(8)

    def __init__(self, capacity: int = 50000, parent=None):
        super().__init__(parent)
        self._rows: List[FrameRow] = []
        self.capacity = capacity
        self.show_tx = True
        self.show_rx = True
        self.filter_ids: set[int] = set()
        self.search = ""
        self.merge = False
        self._merge_index: dict[str, int] = {}
        self.paused = False
        self.total = 0

    # ---- Qt 接口 ----
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_TS:
                return fmt_ts(row.ts)
            if col == self.COL_DIR:
                return row.dir
            if col == self.COL_KIND:
                return row.kind
            if col == self.COL_ID:
                return row.can_id
            if col == self.COL_DLC:
                return str(row.dlc)
            if col == self.COL_DATA:
                return row.data
            if col == self.COL_ASCII:
                return row.ascii
            if col == self.COL_COUNT:
                return str(row.count) if row.count > 1 else ""
        elif role == Qt.ItemDataRole.ForegroundRole:
            if col == self.COL_DIR:
                return QBrush(QColor(theme.TEXT if row.dir == "TX" else theme.TEXT_DIM))
            if col == self.COL_ID:
                return QBrush(QColor(theme.ACCENT_CAN if row.dir == "RX" else theme.TEXT_DIM))
            if col == self.COL_TS:
                return QBrush(QColor(theme.TEXT_FAINT))
            if col == self.COL_COUNT and row.count > 1:
                return QBrush(QColor(theme.WARN))
        elif role == Qt.ItemDataRole.TextAlignmentRole and col in (
                self.COL_DLC, self.COL_COUNT, self.COL_DIR):
            return int(Qt.AlignmentFlag.AlignCenter)
        return None

    # ---- 数据操作 ----
    def _passes(self, row: FrameRow, can_id: int) -> bool:
        if row.dir == "TX" and not self.show_tx:
            return False
        if row.dir == "RX" and not self.show_rx:
            return False
        if self.filter_ids and can_id not in self.filter_ids:
            return False
        if self.search:
            needle = self.search.upper()
            if needle not in row.can_id and needle not in row.data:
                return False
        return True

    def append_frame(self, frame) -> None:
        self.total += 1
        if self.paused:
            return
        if not self._passes_frame(frame):
            return
        row = FrameRow(frame.ts, "TX" if getattr(frame, "tx", False) else "RX",
                       frame.kind(), frame.id_str, frame.dlc, frame.data_hex(),
                       frame.ascii(), 1, frame)
        if self.merge:
            key = f"{row.dir}{row.kind}{row.can_id}{row.data}"
            idx = self._merge_index.get(key)
            if idx is not None and idx < len(self._rows):
                self._rows[idx].count += 1
                self._rows[idx].ts = row.ts
                self.dataChanged.emit(self.index(idx, 0),
                                      self.index(idx, len(self.HEADERS) - 1))
                return
            self._merge_index[key] = len(self._rows)
        self.beginInsertRows(QModelIndex(), len(self._rows), len(self._rows))
        self._rows.append(row)
        self.endInsertRows()
        if len(self._rows) > self.capacity:
            drop = len(self._rows) - self.capacity
            self.beginRemoveRows(QModelIndex(), 0, drop - 1)
            del self._rows[:drop]
            self.endRemoveRows()
            self._merge_index.clear()
            for i, r in enumerate(self._rows):
                self._merge_index[f"{r.dir}{r.kind}{r.can_id}{r.data}"] = i

    def _passes_frame(self, frame) -> bool:
        direction = "TX" if getattr(frame, "tx", False) else "RX"
        if direction == "TX" and not self.show_tx:
            return False
        if direction == "RX" and not self.show_rx:
            return False
        if self.filter_ids and frame.can_id not in self.filter_ids:
            return False
        if self.search:
            needle = self.search.upper()
            if needle not in frame.id_str and needle not in frame.data_hex():
                return False
        return True

    def clear(self) -> None:
        self.beginResetModel()
        self._rows.clear()
        self._merge_index.clear()
        self.total = 0
        self.endResetModel()

    def row_at(self, index: int) -> Optional[FrameRow]:
        return self._rows[index] if 0 <= index < len(self._rows) else None

    def refresh(self) -> None:
        self.beginResetModel()
        self._rows = [r for r in self._rows if self._passes(r, self._id_of(r))]
        self.endResetModel()

    def _id_of(self, row: FrameRow) -> int:
        raw = row.raw
        return getattr(raw, "can_id", 0) if raw is not None else int(row.can_id, 16)

    def export_csv(self, path: str) -> int:
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            wr = csv.writer(fh)
            wr.writerow(self.HEADERS)
            for r in self._rows:
                wr.writerow([f"{r.ts:.6f}", r.dir, r.kind, r.can_id, r.dlc,
                             r.data, r.ascii, r.count])
        return len(self._rows)

    def unique_ids(self) -> dict[int, int]:
        counts: dict[int, int] = {}
        for r in self._rows:
            cid = self._id_of(r)
            counts[cid] = counts.get(cid, 0) + r.count
        return counts


class FrameDelegate(QStyledItemDelegate):
    def paint(self, painter: QPainter, option, index) -> None:
        super().paint(painter, option, index)


class FrameTable(QTableView):
    """报文表视图，带自动滚动与复制。"""

    def __init__(self, model: FrameTableModel, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setModel(model)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setWordWrap(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(21)
        self.horizontalHeader().setHighlightSections(False)
        self.horizontalHeader().setStretchLastSection(False)
        self.setFont(theme.mono_font(9))
        widths = {0: 108, 1: 44, 2: 56, 3: 100, 4: 40, 5: 240, 6: 116, 7: 32}
        for col, w in widths.items():
            self.setColumnWidth(col, w)
        self.horizontalHeader().setSectionResizeMode(
            FrameTableModel.COL_DATA, QHeaderView.ResizeMode.Stretch)
        self.auto_scroll = True
        self.model().rowsInserted.connect(self._on_insert)

    def _on_insert(self, parent, first, last) -> None:
        if self.auto_scroll:
            self.scrollToBottom()

    def keyPressEvent(self, event) -> None:
        if event.matches(event.StandardKey.Copy):
            self.copy_selection()
            return
        super().keyPressEvent(event)

    def copy_selection(self) -> None:
        rows = sorted({i.row() for i in self.selectionModel().selectedRows()})
        lines = []
        for r in rows:
            lines.append("\t".join(str(self.model().index(r, c).data() or "")
                                   for c in range(self.model().columnCount())))
        if lines:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText("\n".join(lines))


# ------------------------------------------------------------------ 曲线
@dataclass
class Series:
    name: str
    color: str
    values: List[float]
    fill: bool = False


class LineChart(QWidget):
    """滚动曲线（自绘）。points 上限由容量控制。"""

    def __init__(self, capacity: int = 240, y_max: float = 100.0,
                 unit: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.capacity = capacity
        self.y_max = y_max
        self.unit = unit
        self.series: List[Series] = []
        self.setMinimumHeight(110)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def add_series(self, name: str, color: str, fill: bool = False) -> Series:
        s = Series(name, color, [0.0] * self.capacity, fill)
        self.series.append(s)
        return s

    def push(self, values: Sequence[float]) -> None:
        for s, v in zip(self.series, values):
            s.values.append(float(v))
            if len(s.values) > self.capacity:
                del s.values[:len(s.values) - self.capacity]
        self.update()

    def set_ymax(self, v: float) -> None:
        self.y_max = max(1e-6, v)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(6, 6, -6, -6)
        p.fillRect(self.rect(), QColor(theme.BG_CARD))
        inner = rect.adjusted(30, 4, -4, -16)
        # 网格
        p.setPen(QPen(QColor(theme.LINE), 1))
        for i in range(4):
            y = inner.top() + inner.height() * i / 3
            p.drawLine(QPointF(inner.left(), y), QPointF(inner.right(), y))
        p.setFont(theme.mono_font(8))
        p.setPen(QColor(theme.TEXT_FAINT))
        for i in range(4):
            y = inner.top() + inner.height() * i / 3
            val = self.y_max * (1 - i / 3)
            p.drawText(QRectF(rect.left(), y - 6, 28, 12),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{val:.0f}")
        # 曲线
        for s in self.series:
            if len(s.values) < 2:
                continue
            path = QPainterPath()
            n = len(s.values)
            for i, v in enumerate(s.values):
                x = inner.left() + inner.width() * i / (self.capacity - 1)
                y = inner.bottom() - inner.height() * min(v / self.y_max, 1.0)
                if i == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            if s.fill:
                fillpath = QPainterPath(path)
                fillpath.lineTo(inner.right(), inner.bottom())
                fillpath.lineTo(inner.left(), inner.bottom())
                fillpath.closeSubpath()
                col = QColor(s.color)
                col.setAlpha(38)
                p.fillPath(fillpath, QBrush(col))
            p.setPen(QPen(QColor(s.color), 1.6))
            p.drawPath(path)
        # 图例
        x = inner.left()
        p.setFont(theme.mono_font(8))
        for s in self.series:
            p.setPen(QPen(QColor(s.color), 2))
            p.drawLine(QPointF(x, rect.bottom() - 7), QPointF(x + 12, rect.bottom() - 7))
            p.setPen(QColor(theme.TEXT_MUTE))
            p.drawText(QPointF(x + 16, rect.bottom() - 3), s.name)
            x += 18 + QFontMetrics(p.font()).horizontalAdvance(s.name) + 12


class Gauge(QWidget):
    """半环仪表盘，用于总线负载。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.value = 0.0
        self.limit = 100.0
        self.caption = "总线负载"
        self.unit = "%"
        self.color = theme.ACCENT_CAN
        self.setMinimumSize(150, 96)

    def set_value(self, v: float, color: Optional[str] = None) -> None:
        self.value = max(0.0, min(v, self.limit))
        if color:
            self.color = color
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        margin = 10
        size = min(w, h * 1.9) - margin * 2
        rect = QRectF((w - size) / 2, margin, size, size)
        pen_w = 8
        p.setPen(QPen(QColor(theme.BG_INPUT), pen_w, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.FlatCap))
        p.drawArc(rect, 210 * 16, -240 * 16)
        ratio = self.value / self.limit if self.limit else 0
        span = int(-240 * 16 * ratio)
        p.setPen(QPen(QColor(self.color), pen_w, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, 210 * 16, span)
        p.setPen(QColor(theme.TEXT))
        f = theme.mono_font(16, True)
        p.setFont(f)
        p.drawText(QRectF(0, h * 0.32, w, h * 0.34),
                   Qt.AlignmentFlag.AlignCenter, f"{self.value:.0f}{self.unit}")
        p.setFont(theme.ui_font(8))
        p.setPen(QColor(theme.TEXT_MUTE))
        p.drawText(QRectF(0, h * 0.62, w, 16), Qt.AlignmentFlag.AlignCenter, self.caption)


# ------------------------------------------------------------------ 字节编辑
class ByteEditor(QWidget):
    """8 个字节格子的十六进制编辑器，带同步 hex 文本。"""

    changed = Signal(bytes)

    def __init__(self, length: int = 8, parent: Optional[QWidget] = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        from PySide6.QtWidgets import QLineEdit
        self.cells: List["QLineEdit"] = []
        for i in range(length):
            ed = QLineEdit("00")
            ed.setObjectName("Mono")
            ed.setMaxLength(2)
            ed.setFixedSize(32, 26)
            ed.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ed.setFont(theme.mono_font(9))
            ed.setStyleSheet(
                f"background:{theme.BG_INPUT}; border:1px solid {theme.LINE_STRONG};"
                f"border-radius:4px; padding:0px; margin:0px;"
                f"selection-background-color:{theme.ACCENT_CAN};")
            ed.textChanged.connect(self._emit)
            lay.addWidget(ed)
            self.cells.append(ed)
        lay.addStretch(1)

    def _emit(self) -> None:
        self.changed.emit(self.value())

    def value(self) -> bytes:
        out = bytearray()
        for ed in self.cells:
            t = ed.text().strip()
            if not t:
                out.append(0)
                continue
            try:
                out.append(int(t, 16) & 0xFF)
            except ValueError:
                out.append(0)
        return bytes(out)

    def set_bytes(self, data: bytes) -> None:
        for i, ed in enumerate(self.cells):
            ed.blockSignals(True)
            ed.setText(f"{data[i]:02X}" if i < len(data) else "00")
            ed.blockSignals(False)
        self.changed.emit(self.value())


# ------------------------------------------------------------------ 其它
class Dot(QWidget):
    """连接状态指示灯。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.color = theme.TEXT_FAINT
        self.setFixedSize(12, 12)

    def set_color(self, color: str) -> None:
        self.color = color
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        col = QColor(self.color)
        glow = QColor(col)
        glow.setAlpha(60)
        p.setBrush(glow)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(0, 0, 12, 12))
        p.setBrush(col)
        p.drawEllipse(QRectF(3, 3, 6, 6))


def stub_page(text: str) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lab = QLabel(text)
    lab.setStyleSheet(f"color:{theme.TEXT_MUTE};")
    lay.addWidget(lab)
    return w
