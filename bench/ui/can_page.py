"""CAN 通道页面：连接、报文流、协议解码、发送与周期任务。

布局（桌面仪器风格）：
    标题 / 状态
    连接与参数条（含实时指标与负载表盘）
    ┌ 报文表（左，含两行工具栏）      ┬ 报文详情 / 协议解码（右）
    └ 发送条（左，横向紧凑）          ┴ 预设帧列表（右）
    底部标签页：实时曲线 / 运行日志 / 周期任务
"""
from __future__ import annotations

import time
from collections import deque
from typing import Deque, List, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTabWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import theme
from ..canbus import CanFrame, CanLink, PROTOCOL_LABELS, enumerate_ports, frame_bits
from . import widgets as W
from .scan_worker import AsyncTask, ScanWorker

BAUDRATES = [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1000000, 2000000]

#: 选中协议时给一句提示，避免「协议和硬件对不上」这种最常见的坑
_PROTO_HINT = {
    "slcan": "slcan 需要设备本身支持 slcan 固件；ECAN-S01 之类透明模块用这个协议收不到帧。",
    "ecan_protol": "需要先给模块发 AT+MODE=PROTOL 并重启，否则帧会错位。",
    "ecan_trans": "打开时自动设 AT+MSG=1,1：收到 [帧信息][帧 ID][数据]，短帧也不会错位。"
                  "这就是旧界面 ecan_trans 的推荐用法。",
    "ecan_trans_raw": "打开时自动设 AT+MSG=0,0：只收数据域、无 ID，"
                      "且总线必须全是 8 字节帧（旧界面 ecan_trans 的原始行为）。",
    "c3can": "C3CAN 分析台是 @CAN 文本协议，串口波特率通常 921600。",
    "binary": "自定义 AA/AB 帧，仅适用于按此格式发帧的固件。",
    "raw": "原始透传不做帧解析，适合抓未知适配器的字节流。",
}
BITRATES = [10, 20, 50, 100, 125, 250, 500, 800, 1000]


def _guess_can_index(ports) -> int:
    """猜哪个串口是 CAN 通道。

    优先级：CH344-A（调试器的 CAN 口）> 描述里含 CAN > C3CAN 分析台（303A:1001）
    > 第一个非蓝牙端口 > 0。只按标签模糊匹配会把 CH344-C（RS232）当成 CAN，
    因此 A/B/C/D 这类后缀要精确判断。
    """
    def label_of(p) -> str:
        return (getattr(p, "label", "") or "").upper()

    # CH344 的描述形如 "USB-Enhanced-SERIAL-A CH344 (COM22)"，A/B/C/D 是通道号，
    # A 口接的是 CAN（见联调测试报告），所以优先匹配 SERIAL-A。
    for p in ports:
        lab = label_of(p)
        if "CH344" in lab and ("SERIAL-A" in lab or "-A CH344" in lab):
            return ports.index(p)
    for p in ports:
        lab = label_of(p)
        if "CAN" in lab and "CH344" not in lab:
            return ports.index(p)
    for p in ports:
        if "BTHENUM" not in (getattr(p, "hwid", "") or "").upper():
            return ports.index(p)
    return 0


class LinkBridge(QObject):
    """把后台线程回调转成 Qt 信号。"""

    frame = Signal(object)
    log = Signal(str, str)
    closed = Signal(str)


class CanPage(QWidget):
    def __init__(self, cfg, status_cb, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.cfg = cfg
        self.status_cb = status_cb
        self.link: Optional[CanLink] = None
        self.buf: List[CanFrame] = []
        self.bit_window: Deque[tuple] = deque(maxlen=20000)
        self._paused = False
        self._demo = None
        self._rx_frames = 0
        self._tx_frames = 0
        self._rx_bytes = 0
        self._errors = 0
        self._open_task = None
        self._opened_at = 0.0
        self._hint_shown = False
        from ..stats import CanStatistics
        self.stats_table = CanStatistics()
        self._last_stats_refresh = 0.0
        self._scan_worker = None
        self.presets: List[str] = list(self.cfg.can_presets or []) or [
            "123 | 8 | 11 22 33 44 55 66 77 88",
            "0CF00400 | 8 | E8 13 00 00 00 7D 00 00 | ext",
            "705 | 1 | 05",
        ]

        self.bridge = LinkBridge()
        self.bridge.frame.connect(self._on_frame)
        self.bridge.log.connect(self._on_log)
        self.bridge.closed.connect(self._on_closed)

        self._build()
        self.refresh_ports()
        self._reload_presets()

        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self._flush)
        self.ui_timer.start(60)

    # ------------------------------------------------------------ 布局
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        # ---- 标题行
        head = QHBoxLayout()
        head.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel("CAN 总线分析")
        title.setObjectName("PageTitle")
        sub = QLabel("报文流 · 白名单过滤 · CANopen / J1939 解码 · 周期发送 · 总线负载")
        sub.setObjectName("PageSubtitle")
        tcol.addWidget(title)
        tcol.addWidget(sub)
        head.addLayout(tcol)
        head.addStretch(1)
        self.chk_demo = QCheckBox("演示数据")
        self.chk_demo.setToolTip("没有硬件时注入一条模拟 500 kbps 总线流量")
        head.addWidget(self.chk_demo)
        self.chip = W.Chip("未连接", theme.TEXT_FAINT)
        head.addWidget(self.chip)
        root.addLayout(head)

        # ---- 连接与指标
        conn = W.Card(margins=(12, 9, 12, 10))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.port_cb = QComboBox()
        self.port_cb.setMinimumWidth(200)
        self.baud_cb = QComboBox()
        self.baud_cb.addItems([str(b) for b in BAUDRATES])
        self.baud_cb.setEditable(True)
        self.baud_cb.setCurrentText(str(self.cfg.can_baud))
        self.baud_cb.setFixedWidth(94)
        self.proto_cb = QComboBox()
        for key, label in PROTOCOL_LABELS.items():
            self.proto_cb.addItem(label, key)
        self.proto_cb.setCurrentIndex(max(0, self.proto_cb.findData(self.cfg.can_protocol)))
        self.proto_cb.setMinimumWidth(300)
        self.bitrate_cb = QComboBox()
        self.bitrate_cb.addItems([str(b) for b in BITRATES])
        self.bitrate_cb.setCurrentText(str(self.cfg.can_bitrate))
        self.bitrate_cb.setFixedWidth(72)

        for label, widget in (("串口", self.port_cb), ("串口速率", self.baud_cb),
                              ("适配协议", self.proto_cb), ("CAN 速率 kbps", self.bitrate_cb)):
            col = QVBoxLayout()
            col.setSpacing(3)
            cap = QLabel(label)
            cap.setObjectName("MetricLabel")
            col.addWidget(cap)
            col.addWidget(widget)
            row.addLayout(col)

        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setFixedWidth(56)
        self.btn_scan = QPushButton("一键识别")
        self.btn_scan.setFixedWidth(78)
        self.btn_open = QPushButton("打开链路")
        self.btn_open.setProperty("variant", "primary")
        self.btn_open.setFixedWidth(96)
        br = QVBoxLayout()
        br.setSpacing(3)
        br.addWidget(QLabel(" "))
        bh = QHBoxLayout()
        bh.setSpacing(6)
        bh.addWidget(self.btn_refresh)
        bh.addWidget(self.btn_scan)
        bh.addWidget(self.btn_open)
        br.addLayout(bh)
        row.addStretch(1)
        row.addLayout(br)
        conn.body.addLayout(row)

        self.hint = QLabel("slcan 用于 USB-CAN-A / CANable；ECAN-S01 推荐「协议模式」或"
                           "「透明模式·带帧信息」（连接时自动设置 AT+MSG=1,1）；仅数据域的透明模式"
                           "遇到短帧会错位，只适合全 8 字节帧的总线。")
        self.hint.setObjectName("Hint")
        conn.body.addWidget(self.hint)
        conn.body.addWidget(W.hline())

        mrow = QHBoxLayout()
        mrow.setSpacing(24)
        self.m_rx = W.Metric("接收帧", "0", accent=theme.ACCENT_CAN)
        self.m_tx = W.Metric("发送帧", "0", accent=theme.TEXT_DIM)
        self.m_rate = W.Metric("帧率", "0", "fps", accent=theme.TEXT)
        self.m_bits = W.Metric("接收字节", "0", "", accent=theme.TEXT_DIM)
        self.m_err = W.Metric("错误", "0", "", accent=theme.ERR)
        for m in (self.m_rx, self.m_tx, self.m_rate, self.m_bits, self.m_err):
            mrow.addWidget(m)
        mrow.addStretch(1)
        self.gauge = W.Gauge()
        self.gauge.setFixedSize(148, 68)
        mrow.addWidget(self.gauge)
        conn.body.addLayout(mrow)
        root.addWidget(conn)

        # ---- 主体
        vsplit = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(vsplit, 1)

        main = QSplitter(Qt.Orientation.Horizontal)
        main.setChildrenCollapsible(False)
        vsplit.addWidget(main)

        # 左：报文表 + 发送条
        left = QSplitter(Qt.Orientation.Vertical)
        left.setChildrenCollapsible(False)

        table_card = W.Card("报文流")
        tb = QHBoxLayout()
        tb.setSpacing(6)
        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setCheckable(True)
        self.btn_pause.setFixedWidth(60)
        self.btn_clear = QPushButton("清空")
        self.btn_clear.setFixedWidth(56)
        self.btn_merge = QPushButton("合并重复")
        self.btn_merge.setCheckable(True)
        self.btn_merge.setFixedWidth(80)
        self.chk_rx = QCheckBox("收")
        self.chk_rx.setChecked(True)
        self.chk_tx = QCheckBox("发")
        self.chk_tx.setChecked(True)
        self.search = QLineEdit()
        self.search.setPlaceholderText("过滤 ID / 数据")
        self.search.setFixedWidth(150)
        self.btn_scroll = QPushButton("自动滚动")
        self.btn_scroll.setCheckable(True)
        self.btn_scroll.setChecked(True)
        for w in (self.btn_pause, self.btn_clear, self.btn_merge):
            tb.addWidget(w)
        tb.addSpacing(6)
        tb.addWidget(self.chk_rx)
        tb.addWidget(self.chk_tx)
        tb.addSpacing(6)
        tb.addWidget(self.search)
        tb.addWidget(self.btn_scroll)
        tb.addStretch(1)
        table_card.body.addLayout(tb)

        tb2 = QHBoxLayout()
        tb2.setSpacing(6)
        fl = QLabel("ID 白名单")
        fl.setObjectName("Hint")
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("601,602,18FEF100（回车应用）")
        self.btn_csv = QPushButton("导出 CSV")
        self.btn_csv.setFixedWidth(84)
        tb2.addWidget(fl)
        tb2.addWidget(self.filter_edit, 1)
        tb2.addWidget(self.btn_csv)
        table_card.body.addLayout(tb2)

        self.model = W.FrameTableModel(capacity=60000)
        self.table = W.FrameTable(self.model)
        table_card.body.addWidget(self.table, 1)
        left.addWidget(table_card)

        # 发送条（横向紧凑）
        send = W.Card("发送帧", margins=(12, 8, 12, 10))
        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.tx_id = QLineEdit(self.cfg.can_tx_id)
        self.tx_id.setObjectName("Mono")
        self.tx_id.setPlaceholderText("123")
        self.tx_id.setFixedWidth(96)
        self.dlc_cb = QComboBox()
        self.dlc_cb.addItems([str(i) for i in range(9)])
        self.dlc_cb.setCurrentText("8")
        self.dlc_cb.setFixedWidth(52)
        self.ext_chk = QCheckBox("扩展")
        self.rtr_chk = QCheckBox("远程")
        self.bytes = W.ByteEditor(8)
        self.btn_send = QPushButton("发送")
        self.btn_send.setProperty("variant", "primary")
        self.btn_send.setFixedWidth(72)
        self.period_ms = QSpinBox()
        self.period_ms.setRange(1, 600000)
        self.period_ms.setValue(100)
        self.period_ms.setSuffix(" ms")
        self.period_ms.setFixedWidth(100)
        self.btn_period = QPushButton("周期")
        self.btn_period.setCheckable(True)
        self.btn_period.setFixedWidth(60)

        for cap, widget, width in (("帧 ID", self.tx_id, 96), ("DLC", self.dlc_cb, 52)):
            col = QVBoxLayout()
            col.setSpacing(3)
            lab = QLabel(cap)
            lab.setObjectName("MetricLabel")
            col.addWidget(lab)
            col.addWidget(widget)
            srow.addLayout(col)
        flags = QVBoxLayout()
        flags.setSpacing(3)
        flab = QLabel("帧类型")
        flab.setObjectName("MetricLabel")
        flags.addWidget(flab)
        fh = QHBoxLayout()
        fh.setSpacing(8)
        fh.addWidget(self.ext_chk)
        fh.addWidget(self.rtr_chk)
        flags.addLayout(fh)
        srow.addLayout(flags)

        dcol = QVBoxLayout()
        dcol.setSpacing(3)
        dlab = QLabel("数据字节（HEX）")
        dlab.setObjectName("MetricLabel")
        dcol.addWidget(dlab)
        dcol.addWidget(self.bytes)
        srow.addLayout(dcol, 1)

        scol = QVBoxLayout()
        scol.setSpacing(3)
        scol.addWidget(QLabel(" "))
        sh = QHBoxLayout()
        sh.setSpacing(6)
        sh.addWidget(self.btn_send)
        sh.addWidget(self.period_ms)
        sh.addWidget(self.btn_period)
        scol.addLayout(sh)
        srow.addLayout(scol)
        send.body.addLayout(srow)
        left.addWidget(send)
        left.setStretchFactor(0, 5)
        left.setStretchFactor(1, 1)
        left.setSizes([430, 105])
        main.addWidget(left)

        # 右：详情 + 预设
        right = QSplitter(Qt.Orientation.Vertical)
        right.setChildrenCollapsible(False)

        det = W.Card("报文详情 / 协议解码")
        self.detail = QPlainTextEdit()
        self.detail.setObjectName("Mono")
        self.detail.setReadOnly(True)
        self.detail.setFont(theme.mono_font(9))
        det.body.addWidget(self.detail, 1)
        right.addWidget(det)

        pre = W.Card("预设帧")
        pre.setMinimumHeight(140)
        self.preset_list = QListWidget()
        self.preset_list.setMinimumHeight(64)
        self.preset_list.setFont(theme.mono_font(9))
        self.preset_list.setStyleSheet(
            f"QListWidget {{ background:{theme.BG_INPUT}; border:1px solid {theme.LINE};"
            f"border-radius:6px; padding:3px; font-size:11px; }}"
            f"QListWidget::item {{ padding:4px 6px; border-radius:4px; }}"
            f"QListWidget::item:selected {{ background:{theme.BG_ACTIVE};"
            f"color:{theme.ACCENT_CAN}; }}")
        pre.body.addWidget(self.preset_list, 1)
        prow = QHBoxLayout()
        prow.setSpacing(6)
        self.btn_preset_add = QPushButton("+ 当前帧")
        self.btn_preset_del = QPushButton("删除")
        self.btn_preset_send = QPushButton("发送选中")
        self.btn_preset_send.setProperty("variant", "primary")
        for b in (self.btn_preset_add, self.btn_preset_del, self.btn_preset_send):
            b.setProperty("variant", b.property("variant") or "chip")
            prow.addWidget(b)
        prow.addStretch(1)
        pre.body.addLayout(prow)
        right.addWidget(pre)
        right.setStretchFactor(0, 3)
        right.setStretchFactor(1, 2)
        right.setSizes([340, 230])
        main.addWidget(right)

        main.setStretchFactor(0, 3)
        main.setStretchFactor(1, 1)
        main.setSizes([900, 380])

        # ---- 底部
        bottom = W.Card(margins=(10, 8, 10, 10))
        tabs = QTabWidget()
        chart_box = QWidget()
        cl = QVBoxLayout(chart_box)
        cl.setContentsMargins(4, 6, 4, 4)
        self.chart = W.LineChart(capacity=180, y_max=1000)
        self.s_rate = self.chart.add_series("帧率 fps", theme.ACCENT_CAN, fill=True)
        self.s_load = self.chart.add_series("负载 %×10", theme.ACCENT_TTL)
        cl.addWidget(self.chart)
        tabs.addTab(chart_box, "实时曲线")

        self.log = W.LogConsole()
        tabs.addTab(self.log, "运行日志")

        per_box = QWidget()
        pl = QVBoxLayout(per_box)
        pl.setContentsMargins(4, 6, 4, 4)
        self.period_list = QPlainTextEdit()
        self.period_list.setObjectName("Mono")
        self.period_list.setReadOnly(True)
        self.period_list.setFont(theme.mono_font(9))
        pl.addWidget(self.period_list, 1)
        self.btn_stop_all = QPushButton("全部停止")
        self.btn_stop_all.setFixedWidth(90)
        pl.addWidget(self.btn_stop_all, 0, Qt.AlignmentFlag.AlignRight)
        tabs.addTab(per_box, "周期任务")

        # 每个 ID 的统计：帧数 / 周期 / 抖动 / 变化字节
        stat_box = QWidget()
        stl = QVBoxLayout(stat_box)
        stl.setContentsMargins(4, 6, 4, 4)
        self.id_table = QTableWidget(0, 9)
        self.id_table.setHorizontalHeaderLabels(
            ["ID", "类型", "帧数", "平均周期", "抖动", "速率", "性质", "变化字节", "最新数据"])
        self.id_table.verticalHeader().setVisible(False)
        self.id_table.setShowGrid(False)
        self.id_table.setAlternatingRowColors(True)
        self.id_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.id_table.setFont(theme.mono_font(9))
        self.id_table.horizontalHeader().setStretchLastSection(True)
        stl.addWidget(self.id_table, 1)
        tabs.addTab(stat_box, "ID 统计")
        bottom.body.addWidget(tabs)
        vsplit.addWidget(bottom)
        vsplit.setStretchFactor(0, 5)
        vsplit.setStretchFactor(1, 2)
        vsplit.setSizes([560, 210])

        # ---- 信号
        self.proto_cb.currentIndexChanged.connect(self._on_proto_changed)
        self.btn_refresh.clicked.connect(self.refresh_ports)
        self.btn_scan.clicked.connect(self._scan)
        self.btn_open.clicked.connect(self.action_toggle_link)
        self.btn_pause.toggled.connect(self._set_paused)
        self.btn_clear.clicked.connect(self.action_clear)
        self.btn_merge.toggled.connect(self._set_merge)
        self.btn_scroll.toggled.connect(lambda v: setattr(self.table, "auto_scroll", v))
        self.btn_csv.clicked.connect(self._export_csv)
        self.search.textChanged.connect(self._apply_search)
        self.filter_edit.returnPressed.connect(self._apply_filter)
        self.chk_rx.toggled.connect(self._apply_dir)
        self.chk_tx.toggled.connect(self._apply_dir)
        self.chk_demo.toggled.connect(self._toggle_demo)
        self.btn_send.clicked.connect(self._send_once)
        self.btn_period.toggled.connect(self._toggle_period)
        self.btn_stop_all.clicked.connect(self._stop_all_periodic)
        self.table.selectionModel().currentRowChanged.connect(self._show_detail)
        self.table.doubleClicked.connect(self._load_from_row)
        self.bytes.changed.connect(self._bytes_to_frame_fields)
        self.btn_preset_add.clicked.connect(self._preset_add)
        self.btn_preset_del.clicked.connect(self._preset_del)
        self.btn_preset_send.clicked.connect(self._preset_send)
        self.preset_list.itemDoubleClicked.connect(lambda _: self._preset_send())

    # ------------------------------------------------------------ 连接
    def refresh_ports(self) -> None:
        ports = enumerate_ports()
        self.port_cb.clear()
        for p in ports:
            self.port_cb.addItem(p.label, p.device)
        if self.cfg.can_port:
            idx = self.port_cb.findData(self.cfg.can_port)
            if idx >= 0:
                self.port_cb.setCurrentIndex(idx)
        elif ports:
            self.port_cb.setCurrentIndex(_guess_can_index(ports))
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
        proto = self.proto_cb.currentData()
        try:
            baud = int(self.baud_cb.currentText())
            bitrate = int(self.bitrate_cb.currentText())
        except ValueError:
            QMessageBox.warning(self, "参数错误", "波特率必须是整数。")
            return
        link = CanLink(port, baud, proto, bitrate,
                       on_frame=self.bridge.frame.emit,
                       on_log=self.bridge.log.emit,
                       on_closed=self.bridge.closed.emit)
        # 打开串口可能阻塞几秒（蓝牙/虚拟/被占用的口），放到后台线程，界面照常响应
        self.btn_open.setEnabled(False)
        self.btn_open.setText("打开中…")
        self.status_cb("正在打开", theme.ACCENT_CAN, f"{port} @ {baud}")
        task = AsyncTask(link.open, parent=self)
        task.done.connect(lambda ok, l=link, p=port, b=baud, pr=proto, br=bitrate:
                          self._on_link_opened(bool(ok), l, p, b, pr, br))
        task.failed.connect(lambda msg: self._on_link_open_failed(msg))
        self._open_task = task
        task.start()

    def _on_link_opened(self, ok: bool, link, port: str, baud: int,
                        proto: str, bitrate: int) -> None:
        self._open_task = None
        self.btn_open.setEnabled(True)
        if not ok:
            self.btn_open.setText("打开链路")
            self.chip.set_text("未连接", theme.TEXT_FAINT)
            self.status_cb("打开失败", theme.ERR, link.last_error)
            self.log.log("error", link.last_error)
            return
        self.link = link
        self.cfg.can_port, self.cfg.can_baud = port, baud
        self.cfg.can_protocol, self.cfg.can_bitrate = proto, bitrate
        self.btn_open.setText("关闭链路")
        self.chip.set_text(f"{port} · {bitrate} kbps", theme.OK)
        self.status_cb("CAN 已连接", theme.OK,
                       f"{port} · {proto} · {baud} bps · CAN {bitrate} kbps")
        self._opened_at = time.time()
        self._hint_shown = False
        self.log.log("info", _PROTO_HINT.get(proto, ""))

    def _on_link_open_failed(self, msg: str) -> None:
        self._open_task = None
        self.btn_open.setEnabled(True)
        self.btn_open.setText("打开链路")
        self.status_cb("打开失败", theme.ERR, msg)
        self.log.log("error", f"打开异常：{msg}")

    def _on_closed(self, reason: str) -> None:
        self.btn_open.setText("打开链路")
        self.btn_period.setChecked(False)
        self.chip.set_text("未连接", theme.TEXT_FAINT)
        self.status_cb("CAN 未连接", theme.TEXT_FAINT, reason)

    def _on_log(self, level: str, text: str) -> None:
        self.log.log(level, text)

    def _on_proto_changed(self) -> None:
        proto = self.proto_cb.currentData()
        hint = _PROTO_HINT.get(proto, "")
        if hint:
            self.hint.setText(hint)
            self.log.log("info", f"协议 → {proto}：{hint}")
        if proto == "c3can":
            self.baud_cb.setCurrentText("921600")

    def _scan(self) -> None:
        if self._scan_worker is not None and self._scan_worker.running:
            self._scan_worker.cancel()
            self.btn_scan.setText("取消中…")
            self.btn_scan.setEnabled(False)
            self.log.log("info", "已请求取消识别，当前端口收尾后立即停止…")
            return
        busy = []
        if self.link and self.link.is_open:
            busy.append(self.link.port)
        # 先试当前选中的端口：多数情况下第一次试探就能出结果
        ports = list(enumerate_ports())
        current = self.port_cb.currentData()
        if current:
            ports.sort(key=lambda p: 0 if p.device == current else 1)
        self._scan_worker = ScanWorker(quick=True, skip_busy=busy, ports=ports,
                                       parent=self)
        self._scan_worker.progress.connect(self._on_scan_progress)
        self._scan_worker.port_started.connect(self._on_scan_port)
        self._scan_worker.found.connect(self._on_scan_found)
        self._scan_worker.finished_.connect(self._on_scan_done)
        self._scan_worker.failed.connect(lambda msg: self.log.log("error", f"识别异常：{msg}"))
        self.btn_scan.setText("取消识别")
        self.log.log("info", f"开始识别 {len(ports)} 个端口（后台线程，可随时取消）。")
        self.status_cb("端口识别中", theme.ACCENT_CAN, "后台扫描，不影响界面")
        self._scan_worker.start()

    def _on_scan_port(self, port: str, index: int, total: int) -> None:
        self.log.log("info", f"[{index}/{total}] 试探 {port} …")
        self.status_cb("端口识别中", theme.ACCENT_CAN, f"[{index}/{total}] {port}")

    def _on_scan_progress(self, port: str, baud: int) -> None:
        self.status_cb("端口识别中", theme.ACCENT_CAN, f"{port} @ {baud}")

    def _on_scan_found(self, row) -> None:
        level = "ok" if row.score >= 0.7 else "info"
        text = f"{row.port} @ {row.baud}: {row.verdict}"
        if row.sample:
            text += f"   {row.sample[:50]}"
        self.log.log(level, text)

    def _on_scan_done(self, results) -> None:
        self.btn_scan.setText("一键识别")
        self.btn_scan.setEnabled(True)
        self._scan_worker = None
        if not results:
            self.status_cb("识别结束", theme.TEXT_FAINT, "没有可用串口")
            return
        best = results[0]
        if best.score >= 0.7:
            idx = self.port_cb.findData(best.port)
            if idx >= 0:
                self.port_cb.setCurrentIndex(idx)
            self.baud_cb.setCurrentText(str(best.baud))
            proto = "c3can" if "C3CAN" in best.verdict else None
            if proto:
                pidx = self.proto_cb.findData(proto)
                if pidx >= 0:
                    self.proto_cb.setCurrentIndex(pidx)
            self.chip.set_text(f"已识别 {best.port}", theme.OK)
            self.status_cb("识别完成", theme.OK,
                           f"{best.port} · {best.verdict} · {best.baud}")
            self.log.log("ok", f"最佳匹配：{best.port} @ {best.baud} → {best.verdict}")
        else:
            answered = [r for r in results
                        if r.verdict not in ("无响应",)
                        and not r.verdict.startswith("蓝牙")
                        and not r.verdict.startswith("正在使用")]
            if answered:
                detail = f"{answered[0].port} · {answered[0].verdict}"
            else:
                tried = len([r for r in results if r.verdict == "无响应"
                             or r.verdict.startswith("无法打开")])
                detail = f"{tried} 个端口无应答"
            self.status_cb("识别结束", theme.TEXT_FAINT, f"未发现可识别设备（{detail}）")
            self.log.log("warn", "没有端口给出特征应答：确认设备已上电、驱动正常，"
                                 "或手动选串口 + 适配协议。")
            # 端口在但没人应答时，把最高分端口先选上，省得用户再翻下拉框
            if best.verdict == "无响应":
                idx = self.port_cb.findData(best.port)
                if idx >= 0:
                    self.port_cb.setCurrentIndex(idx)

    def _toggle_demo(self, on: bool) -> None:
        try:
            from ..demo import CanDemo
        except Exception as exc:  # noqa: BLE001
            self.log.log("error", f"演示模块不可用：{exc}")
            return
        if on:
            self._demo = CanDemo(self)
            self._demo.frame.connect(self.bridge.frame.emit)
            self._demo.log.connect(self.bridge.log.emit)
            self._demo.start()
            self.chip.set_text("演示模式", theme.ACCENT_CAN)
            self.status_cb("CAN 演示模式", theme.ACCENT_CAN, "模拟 500 kbps 总线流量")
        else:
            if self._demo:
                self._demo.stop()
                self._demo = None
            self.chip.set_text("未连接", theme.TEXT_FAINT)
            self.status_cb("CAN 未连接", theme.TEXT_FAINT)

    # ------------------------------------------------------------ 接收
    def _on_frame(self, frame: CanFrame) -> None:
        self._rx_frames += 1
        self._rx_bytes += len(frame.data)
        self.buf.append(frame)
        self.bit_window.append((time.monotonic(),
                                frame_bits(frame.dlc, frame.extended, frame.rtr)))
        self.stats_table.add(frame)
        if len(self.buf) > 5000:
            del self.buf[:2500]

    def _flush(self) -> None:
        if self.buf:
            if not self._paused:
                for f in self.buf:
                    self.model.append_frame(f)
            self.buf.clear()
        now = time.monotonic()
        while self.bit_window and now - self.bit_window[0][0] > 1.0:
            self.bit_window.popleft()
        bits = sum(b for _, b in self.bit_window)
        bitrate = self.link.bitrate_kbps if self.link else int(self.bitrate_cb.currentText() or 500)
        load = min(100.0, bits / 1000.0 / max(1, bitrate))
        rate = len([1 for _ in self.bit_window]) if self.bit_window else 0.0
        errors = self.link.stats.errors if self.link else self._errors
        self.m_rx.set_value(f"{self._rx_frames:,}")
        self.m_tx.set_value(f"{self._tx_frames:,}")
        self.m_rate.set_value(f"{rate:.0f}")
        self.m_bits.set_value(f"{self._rx_bytes / 1024:.1f}", "KB")
        self.m_err.set_value(str(errors))
        self.gauge.set_value(load, theme.ERR if load > 70 else theme.ACCENT_CAN)
        self.chart.push([rate, load * 10])
        self.chart.set_ymax(max(60.0, rate * 1.4, 100.0))
        if self.link and self.link._periodic:
            lines = [f"{name:<10} 0x{f['frame'].can_id:03X}  {f['period'] * 1000:>6.0f} ms"
                     f"  已发 {f['sent']}" for name, f in self.link._periodic.items()]
            self.period_list.setPlainText("\n".join(lines))
        if (self.link and not self._hint_shown and self._opened_at
                and self._rx_frames == 0 and now - self._opened_at > 6.0):
            self._hint_shown = True
            self.log.log("warn", "已连接 6 秒仍未收到任何数据："
                                 "检查 CANH/CANL 是否接到同一条总线、共地、120Ω 终端电阻；"
                                 "ECAN-S01 在透明模式下，总线上没有其它节点发帧就不会有数据。")
            self.status_cb("CAN 已连接但无数据", theme.WARN,
                           "检查总线接线 / 终端电阻 / 波特率")
        if now - self._last_stats_refresh >= 0.6:
            self._last_stats_refresh = now
            self._refresh_id_table()

    def _refresh_id_table(self) -> None:
        rows = self.stats_table.rows()
        self.id_table.setRowCount(len(rows))
        for r, st in enumerate(rows):
            values = [
                st.id_text(), st.kind, str(st.count),
                f"{st.avg_period_ms:.1f} ms" if st.periods else "—",
                f"{st.jitter_ms:.1f} ms" if st.periods else "—",
                f"{st.rate_hz:.1f} Hz" if st.rate_hz else "—",
                st.nature(), st.changing_bytes(), st.last_data.hex(" ").upper() or "—",
            ]
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                if c in (2, 3, 4, 5):
                    item.setTextAlignment(int(Qt.AlignmentFlag.AlignRight
                                              | Qt.AlignmentFlag.AlignVCenter))
                if c == 6:
                    color = {"周期帧": theme.OK, "准周期": theme.WARN,
                             "事件帧": theme.INFO, "稀疏": theme.TEXT_MUTE}.get(v)
                    if color:
                        item.setForeground(QColor(color))
                if c == 8:
                    item.setForeground(QColor(theme.TEXT_DIM))
                self.id_table.setItem(r, c, item)
        self.id_table.resizeColumnsToContents()

    # ------------------------------------------------------------ 表操作
    def _set_paused(self, on: bool) -> None:
        self._paused = on
        self.model.paused = on
        self.btn_pause.setText("继续" if on else "暂停")

    def action_pause(self) -> None:
        self.btn_pause.setChecked(not self.btn_pause.isChecked())

    def action_clear(self) -> None:
        self.model.clear()
        self.detail.clear()
        self.stats_table.reset()
        self.id_table.setRowCount(0)

    def _set_merge(self, on: bool) -> None:
        self.model.merge = on
        self.model.clear()

    def _apply_search(self, text: str) -> None:
        self.model.search = text.strip()
        self.model.refresh()

    def _apply_filter(self) -> None:
        raw = self.filter_edit.text().replace(" ", "")
        ids = set()
        for token in raw.split(","):
            if not token:
                continue
            try:
                ids.add(int(token, 16))
            except ValueError:
                QMessageBox.warning(self, "格式错误", f"无法解析 ID：{token}")
                return
        self.model.filter_ids = ids
        self.log.log("debug", f"白名单：{len(ids)} 个 ID" if ids else "白名单已清除")

    def _apply_dir(self) -> None:
        self.model.show_rx = self.chk_rx.isChecked()
        self.model.show_tx = self.chk_tx.isChecked()

    def _export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出报文", "can_trace.csv", "CSV (*.csv)")
        if not path:
            return
        n = self.model.export_csv(path)
        self.log.log("ok", f"已导出 {n} 条报文到 {path}")

    def _show_detail(self, current, previous) -> None:
        if not current.isValid():
            return
        row = self.model.row_at(current.row())
        if row is None:
            return
        frame = row.raw
        lines = [
            f"时间     {W.fmt_ts(row.ts)}",
            f"方向     {row.dir}",
            f"帧类型   {row.kind}",
            f"帧 ID    0x{row.can_id}  ({int(row.can_id, 16)})",
            f"DLC      {row.dlc}",
            f"数据     {row.data or '—'}",
            f"ASCII    {row.ascii or '—'}",
        ]
        if row.count > 1:
            lines.append(f"重复     累计 {row.count} 帧")
        lines.append("")
        lines.extend(self._decode(frame))
        self.detail.setPlainText("\n".join(lines))

    def _decode(self, frame) -> List[str]:
        try:
            from ..decoders import CANopenDecoder, J1939Decoder, guess_signals
        except Exception as exc:  # noqa: BLE001
            return [f"（解码模块未就绪：{exc}）"]
        out: List[str] = []
        try:
            if frame.extended:
                msg = J1939Decoder().decode(frame.can_id, frame.data, True)
            else:
                msg = CANopenDecoder().decode(frame.can_id, frame.data, False)
        except Exception as exc:  # noqa: BLE001
            return [f"解码异常：{exc}"]
        if msg:
            out.append(f"— {msg.protocol} —")
            out.append(msg.title)
            for f in msg.fields:
                unit = f" {f.unit}" if f.unit else ""
                note = f"   ({f.note})" if f.note else ""
                out.append(f"  {f.name:<16} {f.value}{unit}{note}")
            if msg.severity != "info":
                out.append(f"  [严重度] {msg.severity}")
        else:
            out.append("— 通用信号 —")
            for f in guess_signals(frame.data):
                unit = f" {f.unit}" if f.unit else ""
                out.append(f"  {f.name:<16} {f.value}{unit}")
        return out

    def _load_from_row(self, index) -> None:
        row = self.model.row_at(index.row())
        if row is None:
            return
        self.tx_id.setText(row.can_id)
        self.ext_chk.setChecked(row.kind.startswith("EXT"))
        self.rtr_chk.setChecked(row.kind.endswith("RTR"))
        self.dlc_cb.setCurrentText(str(max(0, min(8, row.dlc))))
        self.bytes.set_bytes(bytes.fromhex(row.data) if row.data else b"")

    # ------------------------------------------------------------ 发送
    def _bytes_to_frame_fields(self, data: bytes) -> None:
        self.cfg.can_tx_data = " ".join(f"{b:02X}" for b in data)

    def _build_frame(self) -> Optional[CanFrame]:
        try:
            can_id = int(self.tx_id.text().strip().replace("0x", ""), 16)
        except ValueError:
            QMessageBox.warning(self, "格式错误", "帧 ID 必须是十六进制，如 123 或 18FEF100。")
            return None
        extended = self.ext_chk.isChecked()
        rtr = self.rtr_chk.isChecked()
        limit = 0x1FFFFFFF if extended else 0x7FF
        if can_id > limit:
            QMessageBox.warning(self, "越界",
                                f"{'扩展' if extended else '标准'}帧 ID 上限 0x{limit:X}。")
            return None
        dlc = int(self.dlc_cb.currentText())
        data = self.bytes.value()[:dlc] if not rtr else b""
        return CanFrame(time.time(), can_id, data, extended, rtr, dlc, "CAN", tx=True)

    def _send_once(self) -> None:
        frame = self._build_frame()
        if frame is None:
            return
        if self.link and self.link.is_open:
            self.link.send(frame)
        elif self._demo is not None:
            # 演示模式：帧只在本地回显，不进总线
            pass
        else:
            QMessageBox.information(self, "未连接", "请先打开 CAN 链路，或勾选「演示数据」。")
            return
        self._tx_frames += 1
        self.model.append_frame(frame)
        self.cfg.can_tx_id = self.tx_id.text()

    def _toggle_period(self, on: bool) -> None:
        if not (self.link and self.link.is_open):
            self.btn_period.setChecked(False)
            self.log.log("warn", "周期发送需要真实链路；演示模式只支持单次发送。")
            return
        if on:
            frame = self._build_frame()
            if frame is None:
                self.btn_period.setChecked(False)
                return
            name = f"task{len(self.link._periodic) + 1}"
            self.link.add_periodic(name, frame, max(1, self.period_ms.value()))
            self.log.log("ok", f"周期任务 {name}：0x{frame.can_id:03X} 每 "
                               f"{self.period_ms.value()} ms")
        else:
            self.link.clear_periodic()
            self.log.log("info", "周期任务已全部停止")

    def _stop_all_periodic(self) -> None:
        if self.link:
            self.link.clear_periodic()
        self.btn_period.setChecked(False)
        self.period_list.clear()

    # ------------------------------------------------------------ 预设帧
    def _reload_presets(self) -> None:
        self.preset_list.clear()
        for text in self.presets:
            item = QListWidgetItem(text)
            item.setToolTip("双击直接发送；格式：ID | DLC | 数据 | ext/rtr")
            self.preset_list.addItem(item)

    def _save_presets(self) -> None:
        self.cfg.can_presets = list(self.presets)

    def _preset_add(self) -> None:
        frame = self._build_frame()
        if frame is None:
            return
        parts = [frame.id_str, str(frame.dlc),
                 frame.data_hex() or "-"]
        if frame.extended:
            parts.append("ext")
        if frame.rtr:
            parts.append("rtr")
        text = " | ".join(parts)
        if text not in self.presets:
            self.presets.insert(0, text)
            self._save_presets()
            self._reload_presets()

    def _preset_del(self) -> None:
        row = self.preset_list.currentRow()
        if 0 <= row < len(self.presets):
            del self.presets[row]
            self._save_presets()
            self._reload_presets()

    def _preset_send(self) -> None:
        row = self.preset_list.currentRow()
        if not (0 <= row < len(self.presets)):
            return
        text = self.presets[row]
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 2:
            return
        self.tx_id.setText(parts[0])
        self.dlc_cb.setCurrentText(parts[1])
        data = parts[2] if len(parts) > 2 and parts[2] != "-" else ""
        self.bytes.set_bytes(bytes.fromhex(data.replace(" ", "")) if data else b"")
        self.ext_chk.setChecked(any("ext" in p.lower() for p in parts[3:]))
        self.rtr_chk.setChecked(any("rtr" in p.lower() for p in parts[3:]))
        self._send_once()

    # ------------------------------------------------------------ 生命周期
    def shutdown(self) -> None:
        if self._demo:
            self._demo.stop()
            self._demo = None
        if self.link:
            self.link.close("程序退出")
            self.link = None
