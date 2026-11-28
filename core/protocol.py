"""串口 CAN 协议编解码：slcan / 二进制 / 原始 HEX。"""
from __future__ import annotations
import struct
import re
from typing import Optional, List, Tuple
from .models import CANFrame


class ProtocolBase:
    name = "base"

    def encode_frame(self, frame: CANFrame) -> bytes:
        raise NotImplementedError

    def decode_stream(self, buf: bytearray) -> Tuple[List[CANFrame], bytearray]:
        """从缓冲区解析出尽可能多的帧，返回 (帧列表, 剩余缓冲)。"""
        raise NotImplementedError

    def open_cmd(self, bitrate_kbps: int) -> Optional[bytes]:
        return None

    def close_cmd(self) -> Optional[bytes]:
        return None


# ---------------------------------------------------------------- slcan
class SlcanProtocol(ProtocolBase):
    """标准 slcan 协议。
    发送帧: t <id 3位> <dlc> <data hex> \r   (11-bit)
            T <id 8位> <dlc> <data hex> \r   (29-bit)
            r <id> <dlc> \r / R <id> <dlc> \r  (远程帧)
    接收帧: 同样格式，以 \r 结尾。
    命令: V(版本) O(打开) C(关闭) S<n>(波特率) N(静默) L(回环)
    """
    name = "slcan"

    def open_cmd(self, bitrate_kbps: int) -> bytes:
        # S6=500k S5=250k S4=125k S8=1M S3=100k
        code_map = {10: "1", 20: "2", 50: "3", 100: "3", 125: "4",
                    250: "5", 500: "6", 800: "7", 1000: "8"}
        code = code_map.get(bitrate_kbps, "6")
        return f"S{code}\r".encode()

    def close_cmd(self) -> bytes:
        return b"C\r"

    def encode_frame(self, frame: CANFrame) -> bytes:
        if frame.rtr:
            if frame.extended:
                return f"R{frame.can_id:08X}{frame.dlc:X}\r".encode()
            return f"r{frame.can_id:03X}{frame.dlc:X}\r".encode()
        d = frame.data_hex("").upper()
        if frame.extended:
            return f"T{frame.can_id:08X}{frame.dlc:X}{d}\r".encode()
        return f"t{frame.can_id:03X}{frame.dlc:X}{d}\r".encode()

    def decode_stream(self, buf: bytearray) -> Tuple[List[CANFrame], bytearray]:
        frames: List[CANFrame] = []
        while b"\r" in buf:
            idx = buf.index(ord("\r"))
            line = bytes(buf[:idx]).decode("ascii", "ignore").strip()
            del buf[:idx + 1]
            f = self._parse_line(line)
            if f:
                frames.append(f)
        return frames, buf

    def _parse_line(self, line: str) -> Optional[CANFrame]:
        if not line:
            return None
        c = line[0].upper()
        if c not in "tTrR":
            return None  # 命令回显（OK/ERR/版本号）忽略
        import time
        extended = c in "Tt"
        # 标准: t + 3位ID + 1位DLC + data
        # 扩展: T + 8位ID + 1位DLC + data
        idlen = 8 if c in "Tt" else 3
        try:
            can_id = int(line[1:1+idlen], 16)
            dlc = int(line[1+idlen], 16)
            hexdata = line[2+idlen:]
            data = bytes.fromhex(hexdata) if len(hexdata) % 2 == 0 else b""
            return CANFrame(time.time(), can_id, data,
                            extended=extended, rtr=c in "rR", dlc=dlc)
        except (ValueError, IndexError):
            return None


# ---------------------------------------------------------------- 二进制帧
class BinaryProtocol(ProtocolBase):
    """可配置二进制帧格式：
       默认 11-bit 标准帧: [0xAA][ID hi][ID lo][DLC][data...][CRC8]
       29-bit 扩展帧:      [0xAB][ID 4字节大端][DLC][data...][CRC8]
       CRC = 前面所有字节异或
    """
    name = "binary"
    HEADER_STD = 0xAA
    HEADER_EXT = 0xAB

    def encode_frame(self, frame: CANFrame) -> bytes:
        if frame.extended:
            hdr = self.HEADER_EXT
            idb = frame.can_id.to_bytes(4, "big")
        else:
            hdr = self.HEADER_STD
            idb = frame.can_id.to_bytes(2, "big")
        payload = bytes([hdr]) + idb + bytes([frame.dlc]) + frame.data
        crc = 0
        for b in payload:
            crc ^= b
        return payload + bytes([crc])

    def decode_stream(self, buf: bytearray) -> Tuple[List[CANFrame], bytearray]:
        import time
        frames: List[CANFrame] = []
        while buf:
            h = buf[0]
            if h not in (self.HEADER_STD, self.HEADER_EXT):
                del buf[0]  # 跳过噪声
                continue
            ext = h == self.HEADER_EXT
            idlen = 4 if ext else 2
            need = 1 + idlen + 1 + 1  # hdr + id + dlc + crc
            if len(buf) < need:
                break
            dlc = buf[1+idlen]
            total = need + dlc
            if len(buf) < total:
                break
            pkt = bytes(buf[:total])
            crc = 0
            for b in pkt[:-1]:
                crc ^= b
            if crc != pkt[-1]:
                del buf[0]
                continue
            can_id = int.from_bytes(pkt[1:1+idlen], "big")
            data = pkt[2+idlen:2+idlen+dlc]
            frames.append(CANFrame(time.time(), can_id, data,
                                   extended=ext, dlc=dlc))
            del buf[:total]
        return frames, buf


# ---------------------------------------------------------------- 原始 HEX
class RawHexProtocol(ProtocolBase):
    """原始 HEX 透传：把收到的字节按固定长度切帧；发送时直接转发 HEX。"""
    name = "raw"

    def __init__(self, frame_len: int = 0):
        self.frame_len = frame_len  # 0=不切帧，每条 read 当一帧

    def encode_frame(self, frame: CANFrame) -> bytes:
        return frame.data

    def decode_stream(self, buf: bytearray) -> Tuple[List[CANFrame], bytearray]:
        import time
        frames: List[CANFrame] = []
        if self.frame_len > 0:
            while len(buf) >= self.frame_len:
                data = bytes(buf[:self.frame_len])
                del buf[:self.frame_len]
                frames.append(CANFrame(time.time(), 0, data, dlc=len(data)))
        elif buf:
            frames.append(CANFrame(time.time(), 0, bytes(buf), dlc=len(buf)))
            buf.clear()
        return frames, buf


PROTOCOLS = {
    "slcan": SlcanProtocol,
    "binary": BinaryProtocol,
    "raw": RawHexProtocol,
}
