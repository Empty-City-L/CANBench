"""亿佰特 ECAN-S01 TTL<->CAN 模块协议编解码。

模块实测配置（AT 指令读出 2026-11-28）：
  VER=1.8  MODE=TRANS(透明)  CAN=500kbps,ID=0,NDTF(标准帧)
  UART=115200,8,1,NONE,NFC  CANLT=OFF  MSG=0,0  RANDOM=2,0  UDMHT=AA,FF

TRANS 透明模式（当前）：CAN->串口默认只输出数据域字节(MSG=0,0)；
  若 MSG=1,1 则前缀帧信息(1B)+帧ID(标准2B大端/扩展4B大端)+数据域。
PROTOL 协议模式：每帧固定13字节=帧信息(1)+帧ID(4,大端)+数据(8,补0)。
  帧信息: bit7=FF(0标准/1扩展), bit6=RTR, bit3..0=DLC。
"""
from __future__ import annotations
import time
from typing import List, Tuple
from .models import CANFrame
from .protocol import ProtocolBase


class ECANProtolProtocol(ProtocolBase):
    """ECAN-S01 协议模式(PROTOL)：13 字节固定帧，含 ID。"""
    name = "ecan_protol"
    FRAME_LEN = 13

    def encode_frame(self, frame: CANFrame) -> bytes:
        info = frame.dlc & 0x0F
        if frame.extended:
            info |= 0x80
        if frame.rtr:
            info |= 0x40
        idb = frame.can_id.to_bytes(4, "big")
        data = frame.data[:8].ljust(8, b"\x00")
        return bytes([info]) + idb + data

    def decode_stream(self, buf: bytearray) -> Tuple[List[CANFrame], bytearray]:
        frames: List[CANFrame] = []
        while len(buf) >= self.FRAME_LEN:
            info = buf[0]
            dlc = info & 0x0F
            if dlc > 8:
                del buf[0]
                continue
            pkt = bytes(buf[:self.FRAME_LEN])
            del buf[:self.FRAME_LEN]
            ext = bool(info & 0x80)
            rtr = bool(info & 0x40)
            can_id = int.from_bytes(pkt[1:5], "big")
            can_id &= 0x1FFFFFFF if ext else 0x7FF
            data = pkt[5:5+dlc]
            frames.append(CANFrame(time.time(), can_id, data,
                                   extended=ext, rtr=rtr, dlc=dlc))
        return frames, buf


class ECANTransProtocol(ProtocolBase):
    """ECAN-S01 透明模式(TRANS)：可配置是否带帧信息/帧ID。

    with_info / with_id 对应 AT+MSG=flag_id,flag_type：
      - MSG=0,0: 纯数据域，固定按 data_len 字节切帧
      - MSG=1,1: [帧信息1B][帧ID 标准2B/扩展4B][数据域]
    """
    name = "ecan_trans"

    def __init__(self, with_id: bool = False, with_info: bool = False,
                 std_id_bytes: int = 2, data_len: int = 8):
        self.with_id = with_id
        self.with_info = with_info
        self.std_id_bytes = std_id_bytes
        self.data_len = data_len

    def encode_frame(self, frame: CANFrame) -> bytes:
        # TRANS 模式串口->CAN：仅数据域，帧ID/类型由模块 AT 配置决定
        return frame.data[:8].ljust(self.data_len, b"\x00")[:self.data_len]

    def decode_stream(self, buf: bytearray) -> Tuple[List[CANFrame], bytearray]:
        frames: List[CANFrame] = []
        if self.with_info:
            while buf:
                info = buf[0]
                dlc = info & 0x0F
                ext = bool(info & 0x80)
                idlen = 4 if ext else self.std_id_bytes
                need = 1 + idlen + dlc
                if len(buf) < need:
                    break
                pkt = bytes(buf[:need])
                del buf[:need]
                can_id = int.from_bytes(pkt[1:1+idlen], "big")
                frames.append(CANFrame(time.time(), can_id, pkt[1+idlen:],
                                       extended=ext, rtr=bool(info & 0x40), dlc=dlc))
        else:
            while len(buf) >= self.data_len:
                data = bytes(buf[:self.data_len])
                del buf[:self.data_len]
                frames.append(CANFrame(time.time(), 0, data, dlc=len(data)))
        return frames, buf
