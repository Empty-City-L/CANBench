"""MD-UCDL-V1 CAN 上位机 — Tkinter GUI。

功能：
  - 自动/手动选择串口、波特率、CAN 协议
  - 实时显示接收帧（时间戳/ID/DLC/数据/ASCII），可暂停、清空、保存日志
  - 发送单帧 / 周期发送 / 远程帧 / 扩展帧
  - 帧过滤器（按 ID 白名单）
  - 统计 RX/TX 帧数、实时帧率
"""
from __future__ import annotations
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import threading
import time
import queue
import serial.tools.list_ports
from core.device import CANDevice
from core.models import CANFrame

BAUDRATES = [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1000000, 2000000]
BITRATES = [10, 20, 50, 100, 125, 250, 500, 800, 1000]


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("MD-UCDL CAN 调试器")
        root.geometry("1100x720")
        self.dev: CANDevice = None
        self.q: queue.Queue = queue.Queue()
        self.paused = False
        self.filter_ids: set[int] = set()
        self.log_file = None
        self.periodic_job = None
        self.last_rx_count = 0
        self.last_rate_time = time.time()

        self._build_ui()
        self._refresh_ports()
        self.root.after(50, self._drain_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------------------------------------------------- UI
    def _build_ui(self):
        # ---- 顶部连接栏
        top = ttk.LabelFrame(self.root, text="连接设置", padding=8)
        top.pack(fill="x", padx=8, pady=6)

        ttk.Label(top, text="串口:").grid(row=0, column=0, padx=4)
        self.port_cb = ttk.Combobox(top, width=22, state="readonly")
        self.port_cb.grid(row=0, column=1, padx=4)
        ttk.Button(top, text="刷新", width=6, command=self._refresh_ports).grid(row=0, column=2, padx=2)

        ttk.Label(top, text="串口波特率:").grid(row=0, column=3, padx=4)
        self.baud_cb = ttk.Combobox(top, values=BAUDRATES, width=10)
        self.baud_cb.set(115200)
        self.baud_cb.grid(row=0, column=4, padx=4)

        ttk.Label(top, text="CAN 协议:").grid(row=0, column=5, padx=4)
        self.proto_cb = ttk.Combobox(top, values=["ecan_protol", "ecan_trans", "slcan", "binary", "raw"], width=13, state="readonly")
        self.proto_cb.set("ecan_protol")
        self.proto_cb.grid(row=0, column=6, padx=4)

        ttk.Label(top, text="CAN 波特率(kbps):").grid(row=0, column=7, padx=4)
        self.bitrate_cb = ttk.Combobox(top, values=BITRATES, width=8)
        self.bitrate_cb.set(500)
        self.bitrate_cb.grid(row=0, column=8, padx=4)

        self.open_btn = ttk.Button(top, text="打开设备", command=self._toggle_open)
        self.open_btn.grid(row=0, column=9, padx=8)

        # ---- 状态栏
        sf = ttk.Frame(self.root, padding=(8, 2))
        sf.pack(fill="x")
        self.status_var = tk.StringVar(value="未连接")
        ttk.Label(sf, textvariable=self.status_var, foreground="#666").pack(side="left")
        self.stat_var = tk.StringVar(value="RX: 0  TX: 0  速率: 0 fps")
        ttk.Label(sf, textvariable=self.stat_var).pack(side="right")

        # ---- 接收区（PanedWindow 左右分）
        paned = ttk.PanedWindow(self.root, orient="vertical")
        paned.pack(fill="both", expand=True, padx=8, pady=6)

        # 上半：帧列表 + 详情
        upper = ttk.Frame(paned)
        paned.add(upper, weight=3)

        list_frame = ttk.LabelFrame(upper, text="接收帧", padding=4)
        list_frame.pack(side="left", fill="both", expand=True)
        cols = ("time", "type", "id", "dlc", "data", "ascii")
        self.tree = ttk.Treeview(list_frame, columns=cols, show="headings", height=14)
        for c, w, txt in [("time", 110, "时间"), ("type", 55, "类型"),
                          ("id", 85, "ID"), ("dlc", 45, "DLC"),
                          ("data", 320, "数据(HEX)"), ("ascii", 180, "ASCII")]:
            self.tree.heading(c, text=txt)
            self.tree.column(c, width=w, anchor="w")
        vsb = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        detail = ttk.LabelFrame(upper, text="选中帧详情", padding=8, width=260)
        detail.pack(side="right", fill="y", padx=(6, 0))
        self.detail_var = tk.StringVar(value="点击上方任意帧查看详情")
        ttk.Label(detail, textvariable=self.detail_var, wraplength=240,
                  justify="left", font=("Consolas", 10)).pack(anchor="nw")

        # 接收控制条
        ctrl = ttk.Frame(self.root, padding=(8, 0))
        ctrl.pack(fill="x")
        self.pause_btn = ttk.Button(ctrl, text="暂停显示", command=self._toggle_pause, width=10)
        self.pause_btn.pack(side="left", padx=2)
        ttk.Button(ctrl, text="清空列表", command=self._clear_list, width=10).pack(side="left", padx=2)
        ttk.Button(ctrl, text="保存日志", command=self._toggle_log, width=10).pack(side="left", padx=2)
        ttk.Label(ctrl, text="  过滤ID(逗号分隔, 空=全部):").pack(side="left")
        self.filter_var = tk.StringVar()
        ttk.Entry(ctrl, textvariable=self.filter_var, width=24).pack(side="left")
        ttk.Button(ctrl, text="应用", command=self._apply_filter, width=6).pack(side="left", padx=2)

        # 下半：发送区
        lower = ttk.LabelFrame(paned, text="发送帧", padding=8)
        paned.add(lower, weight=1)

        ttk.Label(lower, text="ID(HEX):").grid(row=0, column=0, padx=4)
        self.tx_id = ttk.Entry(lower, width=10)
        self.tx_id.insert(0, "123")
        self.tx_id.grid(row=0, column=1, padx=4)

        self.ext_var = tk.BooleanVar()
        ttk.Checkbutton(lower, text="扩展帧(29bit)", variable=self.ext_var).grid(row=0, column=2, padx=4)
        self.rtr_var = tk.BooleanVar()
        ttk.Checkbutton(lower, text="远程帧", variable=self.rtr_var).grid(row=0, column=3, padx=4)

        ttk.Label(lower, text="数据(HEX, 空格分隔):").grid(row=0, column=4, padx=4)
        self.tx_data = ttk.Entry(lower, width=32)
        self.tx_data.insert(0, "DE AD BE EF")
        self.tx_data.grid(row=0, column=5, padx=4)

        ttk.Button(lower, text="发送一次", command=self._send_once, width=10).grid(row=0, column=6, padx=4)

        # 周期发送
        ttk.Label(lower, text="周期(ms, 0=关闭):").grid(row=1, column=0, padx=4, pady=6)
        self.period_var = tk.StringVar(value="0")
        ttk.Entry(lower, textvariable=self.period_var, width=8).grid(row=1, column=1, padx=4)
        self.period_btn = ttk.Button(lower, text="启动周期发送", command=self._toggle_periodic, width=14)
        self.period_btn.grid(row=1, column=2, columnspan=2, padx=4)

        # 日志区
        self.log_text = tk.Text(lower, height=4, state="disabled", font=("Consolas", 9))
        self.log_text.grid(row=2, column=0, columnspan=7, sticky="ew", pady=(6, 0))

    # ------------------------------------------------------- 端口/连接
    def _refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_cb["values"] = ports
        if ports:
            # 优先选中 CH344 的 CAN 口（A口=COM22），其次第一个
            prefer = [p for p in ports if "CH344" in str(p) or "COM22" in p]
            # list_ports 的 device 只有 COMxx，用描述匹配
            for p in serial.tools.list_ports.comports():
                if "CH344-A" in (p.description or ""):
                    prefer.insert(0, p.device)
            self.port_cb.set(prefer[0] if prefer else ports[0])
        else:
            self.port_cb.set("")

    def _toggle_open(self):
        if self.dev and self.dev.ser and self.dev.ser.is_open:
            self.dev.close()
            self.dev = None
            self.open_btn.config(text="打开设备")
            self.status_var.set("未连接")
            return
        port = self.port_cb.get()
        if not port:
            messagebox.showwarning("提示", "没有可用串口")
            return
        try:
            baud = int(self.baud_cb.get())
            bitrate = int(self.bitrate_cb.get())
        except ValueError:
            messagebox.showerror("错误", "波特率必须是数字")
            return
        proto = self.proto_cb.get()
        self.dev = CANDevice(
            port=port, baudrate=baud, protocol=proto,
            bitrate_kbps=bitrate,
            on_frame=lambda f: self.q.put(("frame", f)),
            on_log=lambda s: self.q.put(("log", s)),
        )
        if self.dev.open():
            self.open_btn.config(text="关闭设备")
            self.status_var.set(f"已连接 {port} @ {baud}, CAN {bitrate}kbps, {proto}")
        else:
            self.dev = None

    def _on_close(self):
        self._stop_periodic()
        if self.dev:
            self.dev.close()
        if self.log_file:
            self.log_file.close()
        self.root.destroy()

    # ---------------------------------------------------------- 队列
    def _drain_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "frame":
                    self._display_frame(payload)
                elif kind == "log":
                    self._append_log(payload)
        except queue.Empty:
            pass
        # 更新统计
        if self.dev:
            rx = self.dev.rx_frames
            now = time.time()
            dt = now - self.last_rate_time
            if dt >= 1.0:
                rate = int((rx - self.last_rx_count) / dt)
                self.last_rx_count = rx
                self.last_rate_time = now
                self.stat_var.set(f"RX: {rx}  TX: {self.dev.tx_frames}  速率: {rate} fps")
        self.root.after(50, self._drain_queue)

    def _display_frame(self, f: CANFrame):
        if self.filter_ids and f.can_id not in self.filter_ids:
            return
        ascii_str = "".join(chr(b) if 32 <= b < 127 else "." for b in f.data)
        flag = "RTR" if f.rtr else ("EXT" if f.extended else "STD")
        self.tree.insert("", "end", values=(
            f"{f.timestamp:10.3f}", flag, f.id_str(), f.dlc,
            f.data_hex(), ascii_str,
        ), tags=(f"tag_{flag}",))
        # 自动滚动到最后一行
        self.tree.see(self.tree.get_children()[-1])
        if self.log_file:
            self.log_file.write(str(f) + "\n")
            self.log_file.flush()

    def _on_select(self, event):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0], "values")
        self.detail_var.set(
            f"时间: {vals[0]}\n类型: {vals[1]}\nID: 0x{vals[2]}\n"
            f"DLC: {vals[3]}\n数据: {vals[4]}\nASCII: {vals[5]}"
        )

    def _append_log(self, s: str):
        self.log_text.config(state="normal")
        self.log_text.insert("end", s + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    # ---------------------------------------------------------- 控制
    def _toggle_pause(self):
        self.paused = not self.paused
        self.pause_btn.config(text="继续显示" if self.paused else "暂停显示")

    def _clear_list(self):
        for item in self.tree.get_children():
            self.tree.delete(item)

    def _toggle_log(self):
        if self.log_file:
            self.log_file.close()
            self.log_file = None
            self._append_log("日志已停止保存")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".log", filetypes=[("Log files", "*.log"), ("All", "*.*")])
        if path:
            self.log_file = open(path, "w", encoding="utf-8")
            self._append_log(f"日志保存到: {path}")

    def _apply_filter(self):
        raw = self.filter_var.get().strip()
        if not raw:
            self.filter_ids.clear()
        else:
            try:
                self.filter_ids = {int(x.strip(), 16) for x in raw.split(",") if x.strip()}
            except ValueError:
                messagebox.showerror("错误", "ID 必须是十六进制，逗号分隔")
                return
        self._append_log(f"过滤器已更新: {len(self.filter_ids)} 个 ID" if self.filter_ids else "过滤器已清除")

    def _send_once(self):
        if not self.dev or not (self.dev.ser and self.dev.ser.is_open):
            messagebox.showwarning("提示", "请先打开设备")
            return
        try:
            can_id = int(self.tx_id.get().strip(), 16)
            data = bytes.fromhex(self.tx_data.get().strip())
        except ValueError:
            messagebox.showerror("错误", "ID 或数据格式错误")
            return
        self.dev.send(can_id, data, extended=self.ext_var.get(), rtr=self.rtr_var.get())

    def _toggle_periodic(self):
        if self.periodic_job:
            self._stop_periodic()
            return
        try:
            period = int(self.period_var.get())
        except ValueError:
            messagebox.showerror("错误", "周期必须是整数")
            return
        if period <= 0:
            self._stop_periodic()
            return
        self.period_btn.config(text="停止周期发送")
        self._periodic_tick(period)

    def _periodic_tick(self, period):
        if not self.periodic_job:
            return
        self._send_once()
        self.periodic_job = self.root.after(period, lambda: self._periodic_tick(period))

    def _stop_periodic(self):
        if self.periodic_job:
            self.root.after_cancel(self.periodic_job)
            self.periodic_job = None
            self.period_btn.config(text="启动周期发送")


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
