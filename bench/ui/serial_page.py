"""串口通道页面：TTL(3.3V) / RS232 / RS485 共用一套界面，参数与提示按通道区分。

三条通道的差别只在电气层与默认参数：界面统一提供
    参数（波特率/数据位/校验/停止位/分帧方式）
    监视（HEX / 文本、时间戳、发送回显、自动滚动、落盘）
    发送（文本或 HEX、自动结尾、循环、三种快捷指令）
    控制线（DTR / RTS / 复位脉冲 / BREAK）
    统计（收发字节、包数、1 秒窗口速率）
"""
from __future__ import annotations

import time
from typing import List, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                               QSpinBox, QSplitter, QTabWidget, QVBoxLayout, QWidget)

from .. import theme
from ..canbus import enumerate_ports
from . import widgets as W
from .scan_worker import AsyncTask

BAUDRATES = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400,
             460800, 921600, 1000000, 2000000]
PARITIES = [("无校验 N", "N"), ("偶校验 E", "E"), ("奇校验 O", "O"),
            ("标记 M", "M"), ("空格 S", "S")]
STOPBITS = [("1", 1.0), ("1.5", 1.5), ("2", 2.0)]
FRAMING = [("文本行（按行显示）", "line"), ("原始字节流", "raw"),
           ("定界帧 HEAD…TAIL", "frame"), ("Modbus RTU", "modbus")]
ENDINGS = [("无结尾", b""), ("CRLF", b"\r\n"), ("LF", b"\n"), ("CR", b"\r"),
           ("NUL", b"\x00")]

CHANNEL_META = {
    "ttl": {
        "title": "TTL 串口 · 3.3V UART",
        "sub": "直连单片机 TX/RX/GND，交叉接线，逻辑电平 3.3V（勿接 5V）",
        "accent": theme.ACCENT_TTL,
        "hint": "接线：USB-TTL 的 TXD → MCU RXD，RXD → MCU TXD，GND 共地。"
                "3.3V 电平勿与 5V 器件直连；DTR/RTS 可做自动复位或进入 Bootloader。",
        "baud": 115200,
    },
    "rs232": {
        "title": "RS232 · 标准电平串口",
        "sub": "±3~15V 电平，交叉接 2/3/5 脚，可与工控设备、老式仪器直连",
        "accent": theme.ACCENT_232,
        "hint": "DB9：2=RXD、3=TXD、5=GND（9 针对 9 针的线缆需交叉 TX/RX）。"
                "无硬件流控时 RTS/CTS 悬空即可；线长建议 ≤15 m。",
        "baud": 9600,
    },
    "rs485": {
        "title": "RS485 · 差分工业总线",
        "sub": "A/B 差分半双工，需共地、终端电阻 120Ω，多台设备可共用一条总线",
        "accent": theme.ACCENT_485,
        "hint": "接线：485A 接对方 A(+)，485B 接对方 B(−)，建议共地并两端各加 120Ω。"
                "半双工收发切换由适配器自动完成；轮询式 Modbus 用「Modbus RTU」分帧并按帧发送。",
        "baud": 9600,
    },
}


class LinkBridge(QObject):
    """后台线程回调 → Qt 信号。"""

    packet = Signal(object, float)
    raw = Signal(object, float)
    log = Signal(str, str)
    closed = Signal(str)


class SerialPage(QWidget):
    def __init__(self, cfg, channel: str, status_cb, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.cfg = cfg
        self.channel = channel
        self.meta = CHANNEL_META[channel]
        self.status_cb = status_cb
        self.link = None
        self.demo = None
        self._open_task = None
        self._paused = False
        self._repeat_on = False
        self._repeat_timer: Optional[QTimer] = None
        self._rx_bytes = 0
        self._tx_bytes = 0
        self._rx_packets = 0
        self._rate_window: List[float] = []
        self._last_rx = 0.0
        self._log_fh = None

        self.bridge = LinkBridge()
        self.bridge.packet.connect(self._on_packet)
        self.bridge.log.connect(self._on_log)
        self.bridge.closed.connect(self._on_closed)

        self._build()
        self.refresh_ports()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(200)

    # ------------------------------------------------------------ 界面
    def _cap(self, text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("MetricLabel")
        return lab

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel(self.meta["title"])
        title.setObjectName("PageTitle")
        sub = QLabel(self.meta["sub"])
        sub.setObjectName("PageSubtitle")
        tcol.addWidget(title)
        tcol.addWidget(sub)
        head.addLayout(tcol)
        head.addStretch(1)
        self.chk_demo = QCheckBox("演示数据")
        self.chk_demo.setToolTip("没有硬件时模拟设备周期上报，可与发送联动")
        head.addWidget(self.chk_demo)
        self.chip = W.Chip("未连接", theme.TEXT_FAINT)
        head.addWidget(self.chip)
        root.addLayout(head)

        # 参数条
        conn = W.Card(margins=(12, 9, 12, 10))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        self.port_cb = QComboBox()
        self.port_cb.setMinimumWidth(190)
        self.baud_cb = QComboBox()
        self.baud_cb.setEditable(True)
        self.baud_cb.addItems([str(b) for b in BAUDRATES])
        self.baud_cb.setCurrentText(str(getattr(self.cfg, f"{self.channel}_baud",
                                               self.meta["baud"])))
        self.data_cb = QComboBox()
        self.data_cb.addItems(["8", "7", "6", "5"])
        self.parity_cb = QComboBox()
        for label, val in PARITIES:
            self.parity_cb.addItem(label, val)
        self.stop_cb = QComboBox()
        for label, val in STOPBITS:
            self.stop_cb.addItem(label, val)
        self.frame_cb = QComboBox()
        for label, val in FRAMING:
            self.frame_cb.addItem(label, val)
        if self.channel == "rs485":
            self.frame_cb.setCurrentIndex(self.frame_cb.findData("modbus"))

        cells = [("端口", self.port_cb), ("波特率", self.baud_cb), ("数据位", self.data_cb),
                 ("校验", self.parity_cb), ("停止位", self.stop_cb), ("分帧方式", self.frame_cb)]
        for i, (cap, widget) in enumerate(cells):
            col = QVBoxLayout()
            col.setSpacing(3)
            col.addWidget(self._cap(cap))
            col.addWidget(widget)
            grid.addLayout(col, 0, i)

        self.btn_refresh = QPushButton("刷新")
        self.btn_open = QPushButton("打开端口")
        self.btn_open.setProperty("variant", "primary")
        self.btn_open.setFixedWidth(96)
        box = QVBoxLayout()
        box.setSpacing(3)
        box.addWidget(QLabel(" "))
        br = QHBoxLayout()
        br.setSpacing(6)
        br.addWidget(self.btn_refresh)
        br.addWidget(self.btn_open)
        box.addLayout(br)
        grid.addLayout(box, 0, len(cells))
        grid.setColumnStretch(1, 2)
        conn.body.addLayout(grid)

        hint = QLabel(self.meta["hint"])
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        conn.body.addWidget(hint)

        ctl = QHBoxLayout()
        ctl.setSpacing(6)
        ctl.addWidget(self._cap("控制线"))
        self.btn_dtr = QPushButton("DTR 拉低")
        self.btn_dtr.setCheckable(True)
        self.btn_rts = QPushButton("RTS 拉低")
        self.btn_rts.setCheckable(True)
        self.btn_reset = QPushButton("复位脉冲")
        self.btn_break = QPushButton("BREAK")
        for b in (self.btn_dtr, self.btn_rts, self.btn_reset, self.btn_break):
            b.setProperty("variant", "chip")
            ctl.addWidget(b)
        ctl.addStretch(1)
        self.flow_lbl = QLabel("收发字节  RX 0 / TX 0")
        self.flow_lbl.setStyleSheet(
            f"color:{theme.TEXT_MUTE}; font-family:'Cascadia Mono','Consolas'; font-size:11px;")
        ctl.addWidget(self.flow_lbl)
        conn.body.addLayout(ctl)
        root.addWidget(conn)

        # 主体
        split = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(split, 1)

        upper = QSplitter(Qt.Orientation.Horizontal)
        upper.setChildrenCollapsible(False)

        mon = W.Card("数据监视")
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setCheckable(True)
        self.btn_pause.setFixedWidth(60)
        self.btn_clear = QPushButton("清空")
        self.btn_clear.setFixedWidth(56)
        self.chk_hex = QCheckBox("HEX")
        self.chk_hex.setChecked(self.channel == "rs485")
        self.chk_ts = QCheckBox("时间戳")
        self.chk_ts.setChecked(True)
        self.chk_echo = QCheckBox("显示发送")
        self.chk_echo.setChecked(True)
        self.chk_auto = QCheckBox("自动滚动")
        self.chk_auto.setChecked(True)
        self.btn_save = QPushButton("落盘")
        self.btn_save.setFixedWidth(58)
        for w in (self.btn_pause, self.btn_clear, self.chk_hex, self.chk_ts,
                  self.chk_echo, self.chk_auto):
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(self.btn_save)
        mon.body.addLayout(bar)
        self.monitor = QPlainTextEdit()
        self.monitor.setObjectName("Mono")
        self.monitor.setReadOnly(True)
        self.monitor.setMaximumBlockCount(6000)
        self.monitor.setFont(theme.mono_font(9))
        self.monitor.setStyleSheet(
            f"background:{theme.BG_CARD}; border:1px solid {theme.LINE}; border-radius:6px;"
            f"padding:6px; color:{theme.TEXT};")
        mon.body.addWidget(self.monitor, 1)
        upper.addWidget(mon)

        side = QWidget()
        slay = QVBoxLayout(side)
        slay.setContentsMargins(0, 0, 0, 0)
        slay.setSpacing(9)

        send = W.Card("发送")
        self.send_box = QPlainTextEdit()
        self.send_box.setObjectName("Mono")
        self.send_box.setPlaceholderText("输入要发送的内容；HEX 模式下用空格分隔字节")
        self.send_box.setFont(theme.mono_font(10))
        self.send_box.setFixedHeight(88)
        send.body.addWidget(self.send_box)

        opt = QHBoxLayout()
        opt.setSpacing(6)
        self.chk_hex_tx = QCheckBox("HEX 发送")
        self.end_cb = QComboBox()
        for label, _ in ENDINGS:
            self.end_cb.addItem(label)
        self.end_cb.setFixedWidth(84)
        opt.addWidget(self.chk_hex_tx)
        opt.addWidget(self._cap("自动结尾"))
        opt.addWidget(self.end_cb, 1)
        send.body.addLayout(opt)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_send = QPushButton("发送")
        self.btn_send.setProperty("variant", "primary")
        self.btn_repeat = QPushButton("循环")
        self.btn_repeat.setCheckable(True)
        self.btn_repeat.setFixedWidth(56)
        self.repeat_ms = QSpinBox()
        self.repeat_ms.setRange(10, 600000)
        self.repeat_ms.setValue(500)
        self.repeat_ms.setSuffix(" ms")
        self.repeat_ms.setFixedWidth(96)
        row.addWidget(self.btn_send, 1)
        row.addWidget(self.btn_repeat)
        row.addWidget(self.repeat_ms)
        send.body.addLayout(row)

        send.body.addWidget(self._cap("快捷指令"))
        quick = QHBoxLayout()
        quick.setSpacing(6)
        for text, payload in (("PING", "AT\\r\\n"), ("读版本", "AT+VER?\\r\\n"),
                              ("Modbus 读", "01 03 00 00 00 01")):
            b = QPushButton(text)
            b.setProperty("variant", "chip")
            b.clicked.connect(lambda _=False, p=payload: self._quick(p))
            quick.addWidget(b)
        quick.addStretch(1)
        send.body.addLayout(quick)

        stats = W.Card("统计", margins=(12, 8, 12, 10))
        sl = QHBoxLayout()
        sl.setSpacing(14)
        self.m_rx = W.Metric("接收", "0", "B", accent=self.meta["accent"])
        self.m_tx = W.Metric("发送", "0", "B")
        self.m_pkt = W.Metric("包数", "0")
        self.m_rate = W.Metric("速率", "0", "B/s")
        for m in (self.m_rx, self.m_tx, self.m_pkt, self.m_rate):
            sl.addWidget(m)
        sl.addStretch(1)
        stats.body.addLayout(sl)
        send.setSizePolicy(send.sizePolicy().horizontalPolicy(),
                           send.sizePolicy().Policy.Maximum)
        slay.addWidget(send)
        slay.addWidget(stats)
        slay.addStretch(1)
        upper.addWidget(side)
        upper.setStretchFactor(0, 3)
        upper.setStretchFactor(1, 1)
        upper.setSizes([860, 360])
        split.addWidget(upper)

        bottom = W.Card(margins=(10, 8, 10, 10))
        tabs = QTabWidget()
        self.log = W.LogConsole()
        tabs.addTab(self.log, "运行日志")
        self.hex_view = QPlainTextEdit()
        self.hex_view.setObjectName("Mono")
        self.hex_view.setReadOnly(True)
        self.hex_view.setMaximumBlockCount(6000)
        self.hex_view.setFont(theme.mono_font(9))
        tabs.addTab(self.hex_view, "HEX 转储")
        bottom.body.addWidget(tabs)
        split.addWidget(bottom)
        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 2)
        split.setSizes([560, 200])

        # 信号
        self.btn_refresh.clicked.connect(self.refresh_ports)
        self.btn_open.clicked.connect(self.action_toggle_link)
        self.btn_pause.toggled.connect(self._set_paused)
        self.btn_clear.clicked.connect(self.action_clear)
        self.btn_save.clicked.connect(self._toggle_log)
        self.btn_send.clicked.connect(self._send_once)
        self.btn_repeat.toggled.connect(self._toggle_repeat)
        self.btn_dtr.toggled.connect(self._toggle_dtr)
        self.btn_rts.toggled.connect(self._toggle_rts)
        self.btn_reset.clicked.connect(self._pulse_reset)
        self.btn_break.clicked.connect(self._send_break)
        self.chk_demo.toggled.connect(self._toggle_demo)

    # ------------------------------------------------------------ 端口
    def refresh_ports(self) -> None:
        ports = enumerate_ports()
        self.port_cb.clear()
        for p in ports:
            self.port_cb.addItem(p.label, p.device)
        saved = getattr(self.cfg, f"{self.channel}_port", "")
        if saved:
            idx = self.port_cb.findData(saved)
            if idx >= 0:
                self.port_cb.setCurrentIndex(idx)
        self.log.log("debug", f"发现 {len(ports)} 个串口")

    def action_toggle_link(self) -> None:
        if self.link and self.link.is_open:
            self.link.close("用户关闭")
            return
        if self._open_task is not None:
            return
        port = self.port_cb.currentData()
        if not port:
            QMessageBox.information(self, "提示", "没有可用串口，请检查 USB 连接后刷新。")
            return
        try:
            baud = int(self.baud_cb.currentText())
        except ValueError:
            QMessageBox.warning(self, "参数错误", "波特率必须是整数。")
            return
        try:
            from ..link import SerialLink
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "缺少模块", f"串口链路模块加载失败：{exc}")
            return
        link = SerialLink(
            port=port, baudrate=baud,
            bytesize=int(self.data_cb.currentText()),
            parity=self.parity_cb.currentData(),
            stopbits=float(self.stop_cb.currentData()),
            codec=self._make_codec(),
            on_packet=lambda payload, ts: self.bridge.packet.emit(payload, ts),
            on_log=lambda lvl, msg: self.bridge.log.emit(lvl, msg),
            on_closed=lambda reason: self.bridge.closed.emit(reason),
        )
        # 打开串口可能阻塞（蓝牙/虚拟/被占用的口），放后台线程，界面不假死
        self.btn_open.setEnabled(False)
        self.btn_open.setText("打开中…")
        self.status_cb("正在打开", self.meta["accent"], f"{port} @ {baud}")
        task = AsyncTask(link.open, parent=self)
        task.done.connect(lambda ok, l=link, p=port, b=baud:
                          self._on_link_opened(bool(ok), l, p, b))
        task.failed.connect(self._on_link_open_failed)
        self._open_task = task
        task.start()

    def _on_link_opened(self, ok: bool, link, port: str, baud: int) -> None:
        self._open_task = None
        self.btn_open.setEnabled(True)
        if not ok:
            self.btn_open.setText("打开端口")
            self.chip.set_text("未连接", theme.TEXT_FAINT)
            self.status_cb("打开失败", theme.ERR, link.last_error)
            self.log.log("error", link.last_error)
            return
        self.link = link
        setattr(self.cfg, f"{self.channel}_port", port)
        setattr(self.cfg, f"{self.channel}_baud", baud)
        self.btn_open.setText("关闭端口")
        self.chip.set_text(f"{port} @ {baud}", theme.OK)
        self.status_cb(f"{self.channel.upper()} 已连接", theme.OK,
                       f"{port} · {baud} {self.data_cb.currentText()}"
                       f"{self.parity_cb.currentData()}{self.stop_cb.currentData()} · "
                       f"{self.frame_cb.currentText()}")

    def _on_link_open_failed(self, msg: str) -> None:
        self._open_task = None
        self.btn_open.setEnabled(True)
        self.btn_open.setText("打开端口")
        self.status_cb("打开失败", theme.ERR, msg)
        self.log.log("error", f"打开异常：{msg}")

    def _make_codec(self):
        mode = self.frame_cb.currentData()
        try:
            from ..codecs import FrameCodec, LineCodec, ModbusRTUCodec, RawCodec
        except Exception as exc:  # noqa: BLE001
            self.log.log("warn", f"分帧模块不可用，改用透传：{exc}")
            return None
        if mode == "line":
            return LineCodec(terminator=ENDINGS[self.end_cb.currentIndex()][1] or b"\r\n")
        if mode == "modbus":
            return ModbusRTUCodec()
        if mode == "frame":
            return FrameCodec(head=bytes.fromhex("AA55"), length_bytes=1, checksum="xor")
        return RawCodec(idle_timeout=0.02)

    def _on_closed(self, reason: str) -> None:
        self.btn_open.setText("打开端口")
        self.btn_repeat.setChecked(False)
        self.btn_dtr.setChecked(False)
        self.btn_rts.setChecked(False)
        self.chip.set_text("未连接", theme.TEXT_FAINT)
        self.status_cb(f"{self.channel.upper()} 未连接", theme.TEXT_FAINT, reason)

    def _on_log(self, level: str, msg: str) -> None:
        self.log.log(level, msg)

    def _toggle_demo(self, on: bool) -> None:
        try:
            from ..demo import SerialDemo
        except Exception as exc:  # noqa: BLE001
            self.log.log("error", f"演示模块不可用：{exc}")
            return
        if on:
            self.demo = SerialDemo(self.channel, self)
            self.demo.packet.connect(self.bridge.packet.emit)
            self.demo.log.connect(self.bridge.log.emit)
            self.demo.start(800 if self.channel == "ttl" else 600)
            self.chip.set_text("演示模式", self.meta["accent"])
            self.status_cb(f"{self.channel.upper()} 演示模式", self.meta["accent"],
                           "模拟设备上报，可试发送与分帧")
        else:
            if self.demo:
                self.demo.stop()
                self.demo = None
            self.chip.set_text("未连接", theme.TEXT_FAINT)
            self.status_cb(f"{self.channel.upper()} 未连接", theme.TEXT_FAINT)

    # ------------------------------------------------------------ 接收
    @staticmethod
    def _esc(text: str) -> str:
        return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    @staticmethod
    def _visible(text: str) -> str:
        """不可见字符转义，避免多行内容撑坏监视区。"""
        return (text.replace("\r", "\\r").replace("\n", "\\n")
                .replace("\t", "\\t").replace("\x00", "\\0"))

    def _stamp(self, ts: float) -> str:
        if not self.chk_ts.isChecked():
            return ""
        return time.strftime("%H:%M:%S", time.localtime(ts)) + f".{int((ts % 1) * 1000):03d}  "

    def _on_packet(self, payload: bytes, ts: float) -> None:
        self._rx_bytes += len(payload)
        self._rx_packets += 1
        self._last_rx = ts
        self._rate_window.append(ts)
        if len(self._rate_window) > 6000:
            del self._rate_window[:3000]
        if self._log_fh:
            self._log_fh.write(f"RX {ts:.6f} {payload.hex(' ').upper()}\n")
        if self._paused:
            return
        body = payload.hex(" ").upper() if self.chk_hex.isChecked() \
            else self._visible(payload.decode("utf-8", "replace"))
        self._append(self.monitor,
                     f'<span style="color:{theme.TEXT_FAINT};">{self._stamp(ts)}</span>'
                     f'<span style="color:{self.meta["accent"]};">RX </span>'
                     f'<span style="color:{theme.TEXT};">{self._esc(body)}</span>')
        self._append(self.hex_view,
                     f'<span style="color:{theme.TEXT_FAINT};">{ts:.3f} '
                     f'{len(payload):4d}B </span>'
                     f'<span style="color:{theme.TEXT_DIM};">{payload.hex(" ").upper()}</span>')

    def _append(self, widget: QPlainTextEdit, html: str) -> None:
        widget.appendHtml(html)
        if self.chk_auto.isChecked():
            widget.verticalScrollBar().setValue(widget.verticalScrollBar().maximum())

    def _tick(self) -> None:
        cut = time.time() - 1.0
        while self._rate_window and self._rate_window[0] < cut:
            self._rate_window.pop(0)
        self.m_rx.set_value(f"{self._rx_bytes:,}")
        self.m_tx.set_value(f"{self._tx_bytes:,}")
        self.m_pkt.set_value(f"{self._rx_packets:,}")
        self.m_rate.set_value(f"{len(self._rate_window):,}")
        self.flow_lbl.setText(f"收发字节  RX {self._rx_bytes:,} / TX {self._tx_bytes:,}")

    # ------------------------------------------------------------ 发送
    def _payload(self) -> bytes:
        text = self.send_box.toPlainText()
        if self.chk_hex_tx.isChecked():
            try:
                return bytes.fromhex(text.replace(",", " ").replace("0x", " "))
            except ValueError:
                QMessageBox.warning(self, "格式错误", "HEX 模式下必须是十六进制字节。")
                return b""
        return text.encode("utf-8") + ENDINGS[self.end_cb.currentIndex()][1]

    def _send_once(self) -> None:
        data = self._payload()
        if not data:
            return
        if not (self.link and self.link.is_open):
            if self.demo is not None:
                self._echo_tx(data)
                self.demo.reply(data)
                return
            QMessageBox.information(self, "未连接", "请先打开端口，或勾选「演示数据」。")
            return
        if self.link.send(data):
            self._echo_tx(data)

    def _echo_tx(self, data: bytes) -> None:
        self._tx_bytes += len(data)
        if not self.chk_echo.isChecked():
            return
        body = data.hex(" ").upper() if self.chk_hex.isChecked() \
            else self._visible(data.decode("utf-8", "replace"))
        self._append(self.monitor,
                     f'<span style="color:{theme.TEXT_FAINT};">{self._stamp(time.time())}</span>'
                     f'<span style="color:{theme.TEXT_DIM};">TX </span>'
                     f'<span style="color:{theme.TEXT_DIM};">{self._esc(body)}</span>')

    def _quick(self, payload: str) -> None:
        text = payload.replace("\\r", "\r").replace("\\n", "\n").replace("\\0", "\x00")
        is_hex = bool(text.strip()) and all(c in "0123456789abcdefABCDEF ," for c in text)
        self.chk_hex_tx.setChecked(is_hex)
        self.send_box.setPlainText(text.strip() if is_hex else text)
        self._send_once()

    def _toggle_repeat(self, on: bool) -> None:
        self._repeat_on = on
        if not on:
            if self._repeat_timer:
                self._repeat_timer.stop()
                self._repeat_timer = None
            return
        self._repeat_timer = QTimer(self)
        self._repeat_timer.timeout.connect(lambda: self._repeat_on and self._send_once())
        self._repeat_timer.start(max(10, self.repeat_ms.value()))

    # ------------------------------------------------------------ 控制线
    def _toggle_dtr(self, on: bool) -> None:
        if self.link:
            self.link.set_dtr(not on)
        self.btn_dtr.setText("DTR 已拉低" if on else "DTR 拉低")

    def _toggle_rts(self, on: bool) -> None:
        if self.link:
            self.link.set_rts(not on)
        self.btn_rts.setText("RTS 已拉低" if on else "RTS 拉低")

    def _pulse_reset(self) -> None:
        if self.link:
            self.link.pulse_dtr(120)
            self.log.log("info", "已发送 DTR 复位脉冲（120 ms）")
        else:
            self.log.log("warn", "未连接，复位脉冲未发送")

    def _send_break(self) -> None:
        if not self.link:
            self.log.log("warn", "未连接，BREAK 未发送")
            return
        self.link.set_break(True)
        QTimer.singleShot(250, lambda: self.link and self.link.set_break(False))
        self.log.log("info", "已发送 BREAK 250 ms")

    # ------------------------------------------------------------ 其它
    def _set_paused(self, on: bool) -> None:
        self._paused = on
        self.btn_pause.setText("继续" if on else "暂停")

    def action_pause(self) -> None:
        self.btn_pause.setChecked(not self.btn_pause.isChecked())

    def action_clear(self) -> None:
        self.monitor.clear()
        self.hex_view.clear()
        self._rx_bytes = self._tx_bytes = self._rx_packets = 0
        self._rate_window.clear()

    def _toggle_log(self) -> None:
        if self._log_fh:
            self._log_fh.close()
            self._log_fh = None
            self.btn_save.setText("落盘")
            self.log.log("info", "已停止记录到文件")
            return
        path, _ = QFileDialog.getSaveFileName(self, "保存接收数据",
                                              f"{self.channel}_capture.log",
                                              "Log (*.log);;Text (*.txt)")
        if not path:
            return
        self._log_fh = open(path, "w", encoding="utf-8")
        self.btn_save.setText("停止落盘")
        self.log.log("ok", f"开始记录到 {path}")

    def shutdown(self) -> None:
        self._repeat_on = False
        if self._repeat_timer:
            self._repeat_timer.stop()
            self._repeat_timer = None
        if self.demo:
            self.demo.stop()
            self.demo = None
        if self._log_fh:
            self._log_fh.close()
            self._log_fh = None
        if self.link:
            self.link.close("程序退出")
            self.link = None
