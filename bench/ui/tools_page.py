"""工具台：CAN 位定时计算器、应用层解码演练、校验与帧构造。"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QSpinBox,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
                               QWidget)

from .. import theme
from . import widgets as W

CLOCKS = [("STM32 APB1 48 MHz", 48_000_000), ("ESP32-C3 80 MHz", 80_000_000),
          ("MCP2515 8 MHz", 8_000_000), ("SJA1000 16 MHz", 16_000_000),
          ("LPC 24 MHz", 24_000_000)]
TARGETS = [125_000, 250_000, 500_000, 800_000, 1_000_000, 50_000, 100_000]
SAMPLE_POINTS = [0.750, 0.800, 0.875, 0.900]


class ToolsPage(QWidget):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        head = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel("工具台")
        title.setObjectName("PageTitle")
        sub = QLabel("CAN 位定时求解 · 应用层协议速查 · 校验与帧构造")
        sub.setObjectName("PageSubtitle")
        tcol.addWidget(title)
        tcol.addWidget(sub)
        head.addLayout(tcol)
        head.addStretch(1)
        root.addLayout(head)

        tabs = QTabWidget()
        self.tabs = tabs
        tabs.addTab(self._timing_tab(), "位定时计算")
        tabs.addTab(self._decode_tab(), "协议解码")
        tabs.addTab(self._checksum_tab(), "帧与校验")
        root.addWidget(tabs, 1)

    # ---------------------------------------------------------- 位定时
    def _timing_tab(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        form = W.Card("参数")
        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        grid.setHorizontalSpacing(10)

        self.clock_cb = QComboBox()
        for label, hz in CLOCKS:
            self.clock_cb.addItem(label, hz)
        self.clock_cb.setEditable(True)
        self.target_cb = QComboBox()
        for hz in TARGETS:
            self.target_cb.addItem(f"{hz // 1000} kbps", hz)
        self.target_cb.setCurrentIndex(2)
        self.target_cb.setEditable(True)
        self.sp_cb = QComboBox()
        for sp in SAMPLE_POINTS:
            self.sp_cb.addItem(f"{sp * 100:.1f} %", sp)
        self.sp_cb.setCurrentIndex(2)

        rows = [("控制器时钟", self.clock_cb), ("目标波特率", self.target_cb),
                ("期望采样点", self.sp_cb)]
        for i, (cap, widget) in enumerate(rows):
            lab = QLabel(cap)
            lab.setObjectName("MetricLabel")
            grid.addWidget(lab, i * 2, 0)
            grid.addWidget(widget, i * 2 + 1, 0)

        self.btn_solve = QPushButton("求解")
        self.btn_solve.setProperty("variant", "primary")
        grid.addWidget(self.btn_solve, 6, 0)
        form.body.addLayout(grid)
        form.body.addStretch(1)
        lay.addWidget(form, 0)

        result = W.Card("候选位定时")
        self.timing_table = QTableWidget(0, 7)
        self.timing_table.setHorizontalHeaderLabels(
            ["BRP", "TSEG1", "TSEG2", "SJW", "实际速率", "误差 ppm", "采样点"])
        self.timing_table.verticalHeader().setVisible(False)
        self.timing_table.setShowGrid(False)
        self.timing_table.setAlternatingRowColors(True)
        self.timing_table.horizontalHeader().setStretchLastSection(True)
        self.timing_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.timing_table.setFont(theme.mono_font(9))
        result.body.addWidget(self.timing_table, 1)
        self.timing_hint = QLabel("选择时钟与目标速率后点击「求解」。")
        self.timing_hint.setObjectName("Hint")
        result.body.addWidget(self.timing_hint)
        lay.addWidget(result, 1)

        self.btn_solve.clicked.connect(self._solve_timing)
        self.clock_cb.currentIndexChanged.connect(self._solve_timing)
        self.target_cb.currentIndexChanged.connect(self._solve_timing)
        return page

    def _solve_timing(self) -> None:
        try:
            from ..bitrate import timing_candidates
        except Exception as exc:  # noqa: BLE001
            self.timing_hint.setText(f"位定时模块未就绪：{exc}")
            return
        clock_text = self.clock_cb.currentText()
        clock = self.clock_cb.currentData()
        if clock is None:
            digits = "".join(ch for ch in clock_text if ch.isdigit())
            clock = int(digits) if digits else 48_000_000
            if "MHz" in clock_text and clock < 1000:
                clock *= 1_000_000
        target = self.target_cb.currentData() or 500_000
        text = self.target_cb.currentText()
        if "kbps" in text:
            try:
                target = int(float(text.replace("kbps", "").strip()) * 1000)
            except ValueError:
                pass
        sp = self.sp_cb.currentData() or 0.875
        try:
            cands = timing_candidates(int(clock), int(target), sp, limit=12)
        except Exception as exc:  # noqa: BLE001
            self.timing_hint.setText(f"求解失败：{exc}")
            return
        self.timing_table.setRowCount(len(cands))
        for r, t in enumerate(cands):
            values = [str(t.prescaler), str(t.tseg1), str(t.tseg2), str(t.sjw),
                      f"{t.bitrate / 1000:.3f} k", f"{abs(t.bitrate - target) / target * 1e6:.0f}",
                      f"{t.sample_point * 100:.1f} %"]
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setTextAlignment(int(Qt.AlignmentFlag.AlignCenter))
                if r == 0:
                    item.setForeground(theme.QColor(theme.ACCENT_TOOL))
                self.timing_table.setItem(r, c, item)
        if cands:
            t = cands[0]
            self.timing_hint.setText(
                f"推荐：BRP={t.prescaler}  TSEG1={t.tseg1}  TSEG2={t.tseg2}  SJW={t.sjw}  "
                f"→ {t.bitrate / 1000:.3f} kbps @ {t.sample_point * 100:.1f}%")
        else:
            self.timing_hint.setText("该时钟下无可行分频组合，换时钟或速率。")

    # ---------------------------------------------------------- 解码
    def _decode_tab(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        left = W.Card("输入")
        left.setFixedWidth(320)
        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        self.dec_id = QLineEdit("601")
        self.dec_id.setObjectName("Mono")
        self.dec_data = QLineEdit("40 00 20 01 00 00 00 00")
        self.dec_data.setObjectName("Mono")
        self.dec_ext = QComboBox()
        self.dec_ext.addItems(["标准帧 11bit", "扩展帧 29bit"])
        for i, (cap, w) in enumerate([("帧 ID (HEX)", self.dec_id),
                                      ("数据 (HEX)", self.dec_data),
                                      ("帧类型", self.dec_ext)]):
            lab = QLabel(cap)
            lab.setObjectName("MetricLabel")
            grid.addWidget(lab, i * 2, 0)
            grid.addWidget(w, i * 2 + 1, 0)
        self.btn_decode = QPushButton("解码")
        self.btn_decode.setProperty("variant", "primary")
        grid.addWidget(self.btn_decode, 6, 0, 1, 2)
        left.body.addLayout(grid)
        note = W.small_label("支持 CANopen（SDO/PDO/NMT/EMCY/心跳）与 J1939（PGN、DM1 故障码）。")
        note.setWordWrap(True)
        left.body.addWidget(note)
        left.body.addStretch(1)
        lay.addWidget(left, 0, Qt.AlignmentFlag.AlignTop)

        right = W.Card("解码结果")
        self.dec_out = QPlainTextEdit()
        self.dec_out.setObjectName("Mono")
        self.dec_out.setReadOnly(True)
        self.dec_out.setFont(theme.mono_font(10))
        self.dec_out.setPlaceholderText("在上面填入帧 ID 与数据，点「解码」。\n"
                                        "例：601 / 40 00 20 01 00 00 00 00 → SDO 读请求\n"
                                        "例：18FEEE00（扩展帧）/ 23 2B FF FF FF FF FF FF → ET1")
        right.body.addWidget(self.dec_out, 1)
        lay.addWidget(right, 1)

        self.btn_decode.clicked.connect(self._decode)
        return page

    def _decode(self) -> None:
        try:
            from ..decoders import CANopenDecoder, J1939Decoder, guess_signals
        except Exception as exc:  # noqa: BLE001
            self.dec_out.setPlainText(f"解码模块未就绪：{exc}")
            return
        try:
            can_id = int(self.dec_id.text().strip().replace("0x", ""), 16)
            data = bytes.fromhex(self.dec_data.text().replace(",", " "))
        except ValueError:
            self.dec_out.setPlainText("ID 或数据格式错误。")
            return
        ext = self.dec_ext.currentIndex() == 1
        dec = J1939Decoder() if ext else CANopenDecoder()
        msg = dec.decode(can_id, data, ext)
        lines: List[str] = []
        if msg:
            lines.append(f"[{msg.protocol}] {msg.title}")
            for f in msg.fields:
                unit = f" {f.unit}" if f.unit else ""
                note = f"   ({f.note})" if f.note else ""
                lines.append(f"  {f.name:<18}{f.value}{unit}{note}")
        else:
            lines.append("该 ID 不匹配本协议的特征位，转为通用信号解读：")
            for f in guess_signals(data):
                unit = f" {f.unit}" if f.unit else ""
                lines.append(f"  {f.name:<18}{f.value}{unit}")
        self.dec_out.setPlainText("\n".join(lines))

    # ---------------------------------------------------------- 校验
    def _checksum_tab(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        left = W.Card("校验计算")
        left.setFixedWidth(320)
        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        self.cs_input = QLineEdit("01 03 00 00 00 01")
        self.cs_input.setObjectName("Mono")
        self.cs_type = QComboBox()
        self.cs_type.addItems(["CRC16 Modbus", "CRC16 CCITT-FALSE", "CRC8 (0x07)",
                               "XOR 8", "SUM8"])
        for i, (cap, w) in enumerate([("数据 (HEX)", self.cs_input), ("算法", self.cs_type)]):
            lab = QLabel(cap)
            lab.setObjectName("MetricLabel")
            grid.addWidget(lab, i * 2, 0)
            grid.addWidget(w, i * 2 + 1, 0)
        self.btn_calc = QPushButton("计算")
        self.btn_calc.setProperty("variant", "primary")
        grid.addWidget(self.btn_calc, 4, 0, 1, 2)
        left.body.addLayout(grid)
        left.body.addStretch(1)
        lay.addWidget(left, 0, Qt.AlignmentFlag.AlignTop)

        right = W.Card("结果")
        self.cs_out = QPlainTextEdit()
        self.cs_out.setObjectName("Mono")
        self.cs_out.setReadOnly(True)
        self.cs_out.setFont(theme.mono_font(10))
        right.body.addWidget(self.cs_out, 1)
        lay.addWidget(right, 1)

        self.btn_calc.clicked.connect(self._calc_checksum)
        return page

    def _calc_checksum(self) -> None:
        try:
            data = bytes.fromhex(self.cs_input.text().replace(",", " "))
        except ValueError:
            self.cs_out.setPlainText("HEX 格式错误。")
            return
        kind = self.cs_type.currentText()
        try:
            from ..codecs import checksum_named, crc16_ccitt, crc16_modbus, crc8
        except Exception:
            crc16_modbus = crc16_ccitt = crc8 = None  # type: ignore
        out = []
        if crc16_modbus:
            if kind.startswith("CRC16 Modbus"):
                v = crc16_modbus(data)
                out.append(f"CRC16 Modbus  0x{v:04X}  低字节在前: {v & 0xFF:02X} {v >> 8:02X}")
            elif kind.startswith("CRC16 CCITT"):
                v = crc16_ccitt(data)
                out.append(f"CRC16 CCITT   0x{v:04X}  高字节在前: {v >> 8:02X} {v & 0xFF:02X}")
            elif kind.startswith("CRC8"):
                out.append(f"CRC8          0x{crc8(data):02X}")
        if kind.startswith("XOR"):
            v = 0
            for b in data:
                v ^= b
            out.append(f"XOR8          0x{v:02X}")
        if kind.startswith("SUM"):
            out.append(f"SUM8          0x{sum(data) & 0xFF:02X}")
        if not out:
            out.append("无法计算，请检查 codecs 模块。")
        self.cs_out.setPlainText("\n".join(out))
