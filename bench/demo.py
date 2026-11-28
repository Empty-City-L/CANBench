"""演示数据源：没有硬件时也能完整试用界面（含 CANopen / J1939 / Modbus 流量）。

每个演示源都用 QTimer 在主线程节拍产生数据，不创建线程，
因此与真实链路的回调路径一致（走同一个 Qt 信号槽）。
"""
from __future__ import annotations

import math
import random
import time
from typing import List, Optional

from PySide6.QtCore import QObject, QTimer, Signal


class CanDemo(QObject):
    """模拟一条 500 kbps 的 CAN 总线：发动机/车速/J1939 + CANopen 心跳 + 自定义帧。"""

    frame = Signal(object)      # 发出 CanFrame
    log = Signal(str, str)

    # 用简化结构避免循环导入
    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        from .canbus import CanFrame
        self._CanFrame = CanFrame
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._t = 0.0
        self.n = 0

    def start(self, period_ms: int = 20) -> None:
        self._t = 0.0
        self.timer.start(max(5, period_ms))
        self.log.emit("info", "演示模式已开启：模拟 500 kbps 总线流量")

    def stop(self) -> None:
        self.timer.stop()
        self.log.emit("info", "演示模式已停止")

    @property
    def running(self) -> bool:
        return self.timer.isActive()

    def _tick(self) -> None:
        self._t += self.timer.interval() / 1000.0
        t = time.time()
        batch = []
        # 每秒约 50 帧
        if self.n % 2 == 0:
            rpm = 780 + 220 * math.sin(self._t * 0.7)
            raw = int(rpm / 0.125)
            batch.append(self._CanFrame(t, 0x0CF00400, bytes([0x00, 0x00, raw & 0xFF,
                                                              (raw >> 8) & 0xFF, 0x00,
                                                              0x7D, 0x00, 0x00]),
                                        extended=True, dlc=8))
        if self.n % 3 == 0:
            speed = int((40 + 25 * math.sin(self._t * 0.35)) * 256)
            batch.append(self._CanFrame(t, 0x18FEF100,
                                        bytes([speed & 0xFF, (speed >> 8) & 0xFF,
                                               0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]),
                                        extended=True, dlc=8))
        if self.n % 5 == 0:
            temp = int(70 + 8 * math.sin(self._t * 0.2))
            batch.append(self._CanFrame(t, 0x18FEEE00,
                                        bytes([temp, 0xFF, 0xFF, 0xFF, 0x23, 0x2B, 0xFF, 0xFF]),
                                        extended=True, dlc=8))
        if self.n % 10 == 0:
            # CANopen 心跳 node 5，operational
            batch.append(self._CanFrame(t, 0x705, bytes([0x05]), dlc=2))
        if self.n % 14 == 0:
            # CANopen SDO upload response
            batch.append(self._CanFrame(t, 0x585,
                                        bytes([0x4B, 0x00, 0x20, 0x01, 0x2A, 0, 0, 0]), dlc=8))
        if self.n % 17 == 0:
            # 自定义 PDO 风格帧
            a = (self.n * 3) & 0xFF
            batch.append(self._CanFrame(t, 0x2A0,
                                        bytes([a, 0x10, 0x20, 0x30, 0x40, 0x50, 0x60, 0x70]),
                                        dlc=8))
        if self.n % 23 == 0:
            # 一个 EMCY
            batch.append(self._CanFrame(t, 0x085,
                                        bytes([0x10, 0x81, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]),
                                        dlc=8))
        self.n += 1
        for f in batch:
            self.frame.emit(f)


class SerialDemo(QObject):
    """模拟串口设备应答：AT 设备 / 传感器周期上报。"""

    packet = Signal(object, float)
    log = Signal(str, str)

    def __init__(self, mode: str = "at", parent: Optional[QObject] = None):
        super().__init__(parent)
        self.mode = mode
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._t = 0.0
        self.n = 0

    def start(self, period_ms: int = 500) -> None:
        self.timer.start(max(100, period_ms))
        self.log.emit("info", "演示模式已开启：模拟设备上报")

    def stop(self) -> None:
        self.timer.stop()

    @property
    def running(self) -> bool:
        return self.timer.isActive()

    def reply(self, data: bytes) -> None:
        """发送时被调用：模拟设备回显/应答。"""
        text = data.decode("utf-8", "replace").strip().upper()
        now = time.time()
        if text.startswith("AT+VER"):
            self.packet.emit(b"VER=1.8\r\n", now)
        elif text.startswith("AT"):
            self.packet.emit(b"OK\r\n", now)
        elif data[:2] == b"\x01\x03":
            self.packet.emit(bytes([0x01, 0x03, 0x02, 0x00, 0x2A, 0xB5, 0x33]), now)

    def _tick(self) -> None:
        self._t += self.timer.interval() / 1000.0
        self.n += 1
        now = time.time()
        if self.mode == "rs485":
            # 标准 Modbus RTU 响应：从机 01 / 功能 03 / 字节数 02 / 值 / CRC16
            value = (self.n * 37) & 0xFFFF
            seq = bytes([0x01, 0x03, 0x02, (value >> 8) & 0xFF, value & 0xFF])
            from .codecs import crc16_modbus
            crc = crc16_modbus(seq)
            self.packet.emit(seq + bytes([crc & 0xFF, (crc >> 8) & 0xFF]), now)
        elif self.mode == "rs232":
            line = f"WEIGHT,{25.4 + math.sin(self._t) * 3:.2f},kg\r\n".encode()
            self.packet.emit(line, now)
        else:
            line = f"T={24 + math.sin(self._t) * 2:.2f}C,H={55 + math.cos(self._t) * 5:.1f}%\r\n"
            self.packet.emit(line.encode(), now)
