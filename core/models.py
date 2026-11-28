"""CAN 设备协议编解码层。

支持三种模式：
  - slcan: 标准串口 CAN 文本协议（V/O/C/S/T/R/F/N 等命令，；t8N1234 帧）
  - binary: 自定义二进制帧（可配置头、长度、CRC）
  - raw: 原始 HEX 透传，不做帧解析
"""
from __future__ import annotations
import struct
from dataclasses import dataclass


@dataclass
class CANFrame:
    timestamp: float
    can_id: int
    data: bytes
    extended: bool = False
    rtr: bool = False
    dlc: int = 0
    channel: str = ""

    def __post_init__(self):
        if not self.dlc:
            self.dlc = len(self.data)

    def id_str(self) -> str:
        return f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"

    def data_hex(self, sep: str = " ") -> str:
        return sep.join(f"{b:02X}" for b in self.data)

    def __str__(self) -> str:
        flag = "R" if self.rtr else ""
        ext = "E" if self.extended else "S"
        return (f"[{self.timestamp:10.3f}] {flag}{ext} {self.id_str()} "
                f"DLC={self.dlc}  {self.data_hex()}")
