"""串口 CAN 设备封装：后台接收线程 + 回调。"""
from __future__ import annotations
import threading
import time
import serial
from typing import Callable, Optional
from .models import CANFrame
from .protocol import ProtocolBase, PROTOCOLS
from .ecan_protocol import ECANProtolProtocol, ECANTransProtocol
PROTOCOLS["ecan_protol"] = ECANProtolProtocol
PROTOCOLS["ecan_trans"] = ECANTransProtocol


class CANDevice:
    def __init__(self, port: str, baudrate: int = 115200,
                 protocol: str = "slcan", bitrate_kbps: int = 500,
                 on_frame: Optional[Callable[[CANFrame], None]] = None,
                 on_log: Optional[Callable[[str], None]] = None):
        self.port = port
        self.baudrate = baudrate
        self.bitrate_kbps = bitrate_kbps
        self.protocol_name = protocol
        proto_cls = PROTOCOLS.get(protocol)
        if proto_cls is None:
            raise ValueError(f"未知协议: {protocol}")
        self.protocol: ProtocolBase = proto_cls()
        self.on_frame = on_frame
        self.on_log = on_log or (lambda s: None)
        self.ser: Optional[serial.Serial] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.rx_frames = 0
        self.tx_frames = 0

    def _log(self, msg: str):
        self.on_log(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def open(self) -> bool:
        try:
            self.ser = serial.Serial(
                port=self.port, baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE, timeout=0.1,
                rtscts=False, dsrdtr=False,
            )
            self._running = True
            self._thread = threading.Thread(target=self._rx_loop, daemon=True)
            self._thread.start()
            self._log(f"打开 {self.port} @ {self.baudrate}, 协议={self.protocol_name}")
            cmd = self.protocol.open_cmd(self.bitrate_kbps)
            if cmd:
                self.ser.write(cmd)
                self._log(f"发送打开命令: {cmd!r}")
            return True
        except Exception as e:
            self._log(f"打开失败: {e}")
            return False

    def close(self):
        self._running = False
        if self.ser and self.ser.is_open:
            cmd = self.protocol.close_cmd()
            if cmd:
                try:
                    self.ser.write(cmd)
                except Exception:
                    pass
            self.ser.close()
        if self._thread:
            self._thread.join(timeout=1.0)
        self._log("已关闭")

    def send(self, can_id: int, data: bytes,
             extended: bool = False, rtr: bool = False,
             dlc: int = None) -> bool:
        if not self.ser or not self.ser.is_open:
            self._log("发送失败: 串口未打开")
            return False
        frame = CANFrame(
            timestamp=time.time(), can_id=can_id, data=data,
            extended=extended, rtr=rtr,
            dlc=dlc if dlc is not None else len(data),
        )
        try:
            raw = self.protocol.encode_frame(frame)
            with self._lock:
                self.ser.write(raw)
            self.tx_frames += 1
            self._log(f"TX {frame}")
            return True
        except Exception as e:
            self._log(f"发送异常: {e}")
            return False

    def set_silent(self, silent: bool = True):
        if self.protocol_name == "slcan" and self.ser:
            cmd = b"N\r" if silent else b"Y\r"
            self.ser.write(cmd)
            self._log(f"静默模式: {silent}")

    def set_loopback(self, loopback: bool = True):
        if self.protocol_name == "slcan" and self.ser:
            cmd = b"L\r" if loopback else b"l\r"
            self.ser.write(cmd)
            self._log(f"回环: {loopback}")

    def _rx_loop(self):
        buf = bytearray()
        while self._running and self.ser and self.ser.is_open:
            try:
                chunk = self.ser.read(self.ser.in_waiting or 1)
                if chunk:
                    buf.extend(chunk)
                    frames, buf = self.protocol.decode_stream(buf)
                    for f in frames:
                        f.channel = self.port
                        self.rx_frames += 1
                        if self.on_frame:
                            self.on_frame(f)
            except Exception as e:
                self._log(f"接收异常: {e}")
                break
