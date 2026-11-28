"""链路编解码组件：把串口字节流切成「包」，以及反向打包。

适用 TTL / RS232 / RS485 / CAN 适配器等各种链路层。所有 Codec 都是
「有内部缓冲的流式解析器」：

    encode(payload) -> bytes        上层数据 -> 线上字节
    feed(chunk)     -> list[bytes]  线上字节 -> 完整包列表

线程约定：Codec 内部缓冲不加锁，约定只由单一接收线程调用 feed()；
若要多线程共用，请在外部加锁。
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Type

__all__ = [
    "LinkCodec",
    "RawCodec",
    "LineCodec",
    "FrameCodec",
    "ModbusRTUCodec",
    "ATLineCodec",
    "CODECS",
    "crc8",
    "crc16_modbus",
    "crc16_ccitt",
    "checksum_named",
    "checksum_size",
]


# ---------------------------------------------------------------- 校验算法
def crc8(data: bytes, poly: int = 0x07) -> int:
    """CRC-8：init=0x00、不反射、无输出异或，返回 0..255。"""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ poly) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc & 0xFF


def crc16_modbus(data: bytes) -> int:
    """CRC-16/MODBUS：poly=0xA001（反射）、init=0xFFFF，返回 0..0xFFFF。"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def crc16_ccitt(data: bytes) -> int:
    """CRC-16/CCITT-FALSE：poly=0x1021、init=0xFFFF、不反射。"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc & 0xFFFF


# 校验算法 -> 校验字节数
_CHECKSUM_SIZES: Dict[str, int] = {
    "none": 0,
    "xor": 1,
    "sum8": 1,
    "crc8": 1,
    "crc16_modbus": 2,
    "crc16_ccitt": 2,
}


def checksum_size(name: str) -> int:
    """返回命名校验算法的校验字节数；未知算法抛 ValueError。"""
    key = (name or "none").strip().lower()
    if key not in _CHECKSUM_SIZES:
        raise ValueError("未知校验算法: %r" % (name,))
    return _CHECKSUM_SIZES[key]


def checksum_named(name: str, data: bytes) -> bytes:
    """按名字计算校验字节。

    字节序约定（协议常用写法）：
      xor / sum8 / crc8   -> 1 字节
      crc16_modbus        -> 2 字节小端（Modbus 现场顺序）
      crc16_ccitt         -> 2 字节大端（网络序）
    """
    key = (name or "none").strip().lower()
    if key == "none":
        return b""
    if key == "xor":
        value = 0
        for byte in data:
            value ^= byte
        return bytes([value & 0xFF])
    if key == "sum8":
        return bytes([sum(data) & 0xFF])
    if key == "crc8":
        return bytes([crc8(data)])
    if key == "crc16_modbus":
        return crc16_modbus(data).to_bytes(2, "little")
    if key == "crc16_ccitt":
        return crc16_ccitt(data).to_bytes(2, "big")
    raise ValueError("未知校验算法: %r" % (name,))


# ---------------------------------------------------------------- 基类
class LinkCodec:
    """链路编解码抽象基类。"""

    name: str = "base"
    #: 空闲切包阈值（秒），<=0 表示不按空闲切包
    idle_timeout: float = 0.0

    def encode(self, payload: bytes) -> bytes:
        """把一包上层数据编码成线上字节。"""
        raise NotImplementedError

    def feed(self, chunk: bytes) -> List[bytes]:
        """喂入原始字节，返回本次能拼出的完整包列表。"""
        raise NotImplementedError

    def flush(self) -> List[bytes]:
        """冲刷内部缓冲（例如空闲超时或链路关闭时），返回残留的包。"""
        return []

    def has_pending(self) -> bool:
        """内部是否还有未成包的数据（供链路层判断是否需要空闲冲刷）。"""
        return False

    def reset(self) -> None:
        """丢弃内部缓冲，重新同步。"""
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return "<%s %s>" % (type(self).__name__, self.name)


# ---------------------------------------------------------------- 透传
class RawCodec(LinkCodec):
    """原始透传。

    idle_timeout > 0 时按「字节间静默」切包：只有当下一个 chunk 到来时
    才把之前的缓存吐出来，因此链路层需要在空闲时调用 flush()。
    idle_timeout <= 0 时每个 chunk 直接当一包。
    """

    name = "raw"

    def __init__(self, idle_timeout: float = 0.02, max_buffer: int = 8192) -> None:
        self.idle_timeout = float(idle_timeout)
        self.max_buffer = int(max_buffer)
        self._buf = bytearray()
        self._last = 0.0

    def encode(self, payload: bytes) -> bytes:
        return bytes(payload)

    def feed(self, chunk: bytes) -> List[bytes]:
        out: List[bytes] = []
        now = time.monotonic()
        if self._buf and self.idle_timeout > 0 and (now - self._last) >= self.idle_timeout:
            out.append(bytes(self._buf))
            self._buf.clear()
        if chunk:
            self._buf += chunk
            self._last = now
        if self.idle_timeout <= 0:
            if self._buf:
                out.append(bytes(self._buf))
                self._buf.clear()
        elif self.max_buffer and len(self._buf) >= self.max_buffer:
            out.append(bytes(self._buf))
            self._buf.clear()
        return out

    def flush(self) -> List[bytes]:
        if not self._buf:
            return []
        packet = bytes(self._buf)
        self._buf.clear()
        return [packet]

    def has_pending(self) -> bool:
        return bool(self._buf)

    def reset(self) -> None:
        self._buf.clear()


# ---------------------------------------------------------------- 行协议
class LineCodec(LinkCodec):
    """行协议：按终止符分帧（默认 CRLF，同时兼容裸 LF）。"""

    name = "line"

    def __init__(self, terminator: bytes = b"\r\n", strip: bool = True,
                 max_line: int = 65536) -> None:
        # terminator 传 b"" 表示「无结尾」：不分帧，来什么算一包（等价透传）
        self.terminator = bytes(terminator)
        self.no_terminator = not self.terminator
        self.strip = bool(strip)
        self.max_line = int(max_line)
        self._buf = bytearray()
        self._terms: List[bytes] = [self.terminator] if self.terminator else []
        if self.terminator == b"\r\n":
            # 现场设备经常只发 \n，两种都收
            self._terms.append(b"\n")
        self._terms.sort(key=len, reverse=True)

    def encode(self, payload: bytes) -> bytes:
        if self.no_terminator:
            return bytes(payload)
        return bytes(payload) + self.terminator

    def _find_terminator(self) -> tuple[int, int]:
        """返回 (位置, 终止符长度)，找不到返回 (-1, 0)。"""
        best_at = -1
        best_len = 0
        for term in self._terms:
            at = self._buf.find(term)
            if at < 0:
                continue
            if best_at < 0 or at < best_at or (at == best_at and len(term) > best_len):
                best_at = at
                best_len = len(term)
        return best_at, best_len

    def feed(self, chunk: bytes) -> List[bytes]:
        if self.no_terminator:
            return [bytes(chunk)] if chunk else []
        if chunk:
            self._buf += chunk
        out: List[bytes] = []
        while True:
            at, tlen = self._find_terminator()
            if at < 0:
                break
            line = bytes(self._buf[:at])
            del self._buf[:at + tlen]
            if self.strip:
                line = line.strip()
            if line:
                out.append(line)
        if self.max_line and len(self._buf) > self.max_line:
            # 超长无终止符：按上限切一刀，避免缓冲无限增长
            raw = bytes(self._buf[:self.max_line])
            del self._buf[:self.max_line]
            out.append(raw.strip() if self.strip else raw)
        return out

    def flush(self) -> List[bytes]:
        if self.no_terminator or not self._buf:
            return []
        raw = bytes(self._buf)
        self._buf.clear()
        if self.strip:
            raw = raw.strip()
        return [raw] if raw else []

    def has_pending(self) -> bool:
        return bool(self._buf)

    def reset(self) -> None:
        self._buf.clear()


# ---------------------------------------------------------------- 定界帧
class FrameCodec(LinkCodec):
    """通用定界帧：head + 长度字段 + payload + tail + 校验。

    帧结构（发送顺序）::

        head | length | payload | tail | checksum

    - length_bytes: 长度字段字节数（1..4，大端）
    - length_includes_header=False: 长度字段 = len(payload)
      length_includes_header=True : 长度字段 = len(head)+len(length)+len(payload)+len(tail)
    - include_checksum=True: 长度字段把校验字节也算进去
    - checksum: none / xor / sum8 / crc8 / crc16_modbus / crc16_ccitt
      校验覆盖范围：本帧校验字节之前的全部字节（转义模式下不含起止分隔符）
    - escape: 0x7D 转义（0x7D/0x7E 前插 0x7D 并异或 0x20）；
      head 首字节为 0x7E 时自动启用，此时用 0x7E 作起止分隔符

    抗噪：找不到 head 就逐字节丢弃；长度非法 / 校验错误 / tail 不匹配
    都只丢 1 字节后重新同步，并把计数累加到 self.errors。
    """

    name = "frame"

    def __init__(self, head: bytes, tail: bytes = b"", length_bytes: int = 1,
                 length_includes_header: bool = False, checksum: str = "none",
                 include_checksum: bool = True, escape: Optional[int] = None,
                 max_frame: int = 65535) -> None:
        head = bytes(head)
        if not head:
            raise ValueError("head 不能为空")
        self.head = head
        self.tail = bytes(tail)
        self.length_bytes = int(length_bytes)
        if not (1 <= self.length_bytes <= 4):
            raise ValueError("length_bytes 只支持 1..4")
        self.length_includes_header = bool(length_includes_header)
        self.checksum = (checksum or "none").strip().lower()
        self.cksum_len = checksum_size(self.checksum)
        self.include_checksum = bool(include_checksum)
        self.max_frame = int(max_frame)
        if escape is None and head[:1] == b"\x7e":
            escape = 0x7E
        self.escape: Optional[int] = int(escape) & 0xFF if escape is not None else None
        self._delim = bytes([self.escape]) if self.escape is not None else b""
        # 转义模式里 tail 就是结束分隔符，不属于内容
        self._tail_content = b"" if self.escape is not None else self.tail
        self._buf = bytearray()
        self.errors = 0
        self.dropped = 0

    # -------------------------------------------------- 长度字段换算
    def _field_value(self, payload_len: int) -> int:
        value = payload_len + (self.cksum_len if self.include_checksum else 0)
        if self.length_includes_header:
            value += len(self.head) + self.length_bytes + len(self._tail_content)
        return value

    def _payload_len_from_field(self, value: int) -> Optional[int]:
        if self.include_checksum:
            value -= self.cksum_len
        if self.length_includes_header:
            value -= len(self.head) + self.length_bytes + len(self._tail_content)
        if value < 0 or value > self.max_frame:
            self.errors += 1
            return None
        return value

    # -------------------------------------------------- 编码
    def _escape_body(self, body: bytes) -> bytes:
        out = bytearray()
        for byte in body:
            if byte in (0x7D, 0x7E):
                out.append(0x7D)
                out.append(byte ^ 0x20)
            else:
                out.append(byte)
        return bytes(out)

    @staticmethod
    def _unescape(body: bytes) -> Optional[bytes]:
        out = bytearray()
        i = 0
        while i < len(body):
            byte = body[i]
            if byte == 0x7D:
                if i + 1 >= len(body):
                    return None
                out.append(body[i + 1] ^ 0x20)
                i += 2
            else:
                out.append(byte)
                i += 1
        return bytes(out)

    def encode(self, payload: bytes) -> bytes:
        payload = bytes(payload)
        body = self._field_value(len(payload)).to_bytes(self.length_bytes, "big")
        body += payload
        body += self._tail_content
        if self.cksum_len:
            scope = body if self.escape is not None else self.head + body
            body += checksum_named(self.checksum, scope)
        if self.escape is not None:
            closing = self.tail or self.head
            return self._delim + self._escape_body(body) + closing
        return self.head + body

    # -------------------------------------------------- 解析
    def feed(self, chunk: bytes) -> List[bytes]:
        if chunk:
            self._buf += chunk
        if self.escape is not None:
            return self._feed_escaped()
        return self._feed_plain()

    def _feed_plain(self) -> List[bytes]:
        out: List[bytes] = []
        buf = self._buf
        head_len = len(self.head)
        while True:
            at = buf.find(self.head)
            if at < 0:
                # 丢弃噪声，但保留可能是半个帧头的尾巴
                keep = 0
                limit = min(len(buf), head_len - 1)
                for k in range(limit, 0, -1):
                    if bytes(buf[-k:]) == self.head[:k]:
                        keep = k
                        break
                drop = len(buf) - keep
                if drop > 0:
                    self.dropped += drop
                    del buf[:drop]
                break
            if at > 0:
                self.dropped += at
                del buf[:at]
            if len(buf) < head_len + self.length_bytes:
                break
            value = int.from_bytes(bytes(buf[head_len:head_len + self.length_bytes]), "big")
            payload_len = self._payload_len_from_field(value)
            if payload_len is None:
                del buf[:1]
                continue
            total = head_len + self.length_bytes + payload_len + len(self._tail_content) + self.cksum_len
            if total > self.max_frame:
                self.errors += 1
                del buf[:1]
                continue
            if len(buf) < total:
                break
            frame = bytes(buf[:total])
            payload_at = head_len + self.length_bytes
            payload_end = payload_at + payload_len
            if self._tail_content:
                if frame[payload_end:payload_end + len(self._tail_content)] != self._tail_content:
                    self.errors += 1
                    del buf[:1]
                    continue
            if self.cksum_len:
                want = checksum_named(self.checksum, frame[:total - self.cksum_len])
                if want != frame[total - self.cksum_len:]:
                    self.errors += 1
                    del buf[:1]
                    continue
            out.append(frame[payload_at:payload_end])
            del buf[:total]
        return out

    def _feed_escaped(self) -> List[bytes]:
        out: List[bytes] = []
        buf = self._buf
        delim = self._delim
        while True:
            at = buf.find(delim)
            if at < 0:
                if buf:
                    self.dropped += len(buf)
                    buf.clear()
                break
            if at > 0:
                self.dropped += at
                del buf[:at]
            end = buf.find(delim, 1)
            if end < 0:
                if len(buf) > self.max_frame:
                    self.errors += 1
                    del buf[:1]
                    continue
                break
            content = bytes(buf[1:end])
            del buf[:end + 1]
            body = self._unescape(content)
            if body is None or len(body) < self.length_bytes + self.cksum_len:
                self.errors += 1
                continue
            value = int.from_bytes(body[:self.length_bytes], "big")
            payload_len = self._payload_len_from_field(value)
            if payload_len is None:
                continue
            total = self.length_bytes + payload_len + len(self._tail_content) + self.cksum_len
            if total != len(body):
                self.errors += 1
                continue
            if self.cksum_len:
                want = checksum_named(self.checksum, body[:total - self.cksum_len])
                if want != body[total - self.cksum_len:]:
                    self.errors += 1
                    continue
            out.append(body[self.length_bytes:self.length_bytes + payload_len])
        return out

    def flush(self) -> List[bytes]:
        # 帧协议不靠空闲切包，残留字节直接丢弃（等待后续字节补齐）
        return []

    def has_pending(self) -> bool:
        return bool(self._buf)

    def reset(self) -> None:
        self._buf.clear()


# ---------------------------------------------------------------- Modbus RTU
class ModbusRTUCodec(LinkCodec):
    """Modbus RTU：从机地址 + 功能码 + 数据 + CRC16(小端)。

    请求（01/02/03/04/05/06/0F/10）固定 8 字节；响应按功能码长度字段解析，
    异常响应固定 5 字节。CRC 不过就丢 1 字节重新同步。
    """

    name = "modbus"

    def __init__(self, max_frame: int = 260) -> None:
        self.max_frame = int(max_frame)
        self._buf = bytearray()
        self.errors = 0
        self.dropped = 0

    def encode(self, payload: bytes) -> bytes:
        data = bytes(payload)
        return data + crc16_modbus(data).to_bytes(2, "little")

    def feed(self, chunk: bytes) -> List[bytes]:
        if chunk:
            self._buf += chunk
        out: List[bytes] = []
        while True:
            frame = self._take()
            if frame is None:
                break
            out.append(frame)
        return out

    def _candidates(self, buf: bytearray) -> Optional[List[int]]:
        """按功能码给出可能的帧总长；未知功能码返回 None。"""
        func = buf[1]
        if func & 0x80:
            return [5]
        if func in (0x01, 0x02, 0x03, 0x04):
            lengths = [8]
            if len(buf) >= 3 and 1 <= buf[2] <= 250:
                lengths.append(3 + buf[2] + 2)
            return lengths
        if func in (0x05, 0x06, 0x0F, 0x10):
            return [8]
        return None

    def _match(self, buf: bytearray) -> tuple[str, int]:
        """返回 ("ok", 长度) / ("wait", 0) / ("bad", 0)。"""
        lengths = self._candidates(buf)
        if lengths is None:
            return ("bad", 0)
        wait = False
        for length in lengths:
            if length > self.max_frame:
                continue
            if len(buf) < length:
                wait = True
                continue
            crc = crc16_modbus(bytes(buf[:length - 2]))
            if crc == int.from_bytes(bytes(buf[length - 2:length]), "little"):
                return ("ok", length)
        return ("wait", 0) if wait else ("bad", 0)

    def _take(self) -> Optional[bytes]:
        buf = self._buf
        while len(buf) >= 2:
            if buf[0] > 247:  # 地址非法，当噪声
                self.errors += 1
                self.dropped += 1
                del buf[0]
                continue
            status, length = self._match(buf)
            if status == "wait":
                return None
            if status == "bad":
                self.errors += 1
                self.dropped += 1
                del buf[0]
                continue
            frame = bytes(buf[:length])
            del buf[:length]
            return frame
        return None

    def flush(self) -> List[bytes]:
        return []

    def has_pending(self) -> bool:
        return bool(self._buf)

    def reset(self) -> None:
        self._buf.clear()


# ---------------------------------------------------------------- AT 指令
class ATLineCodec(LineCodec):
    """AT 指令行协议：在行分帧基础上识别 OK / ERROR / +XXX: 前缀。

    feed() 返回去掉终止符的行；self.last_lines 保存最近 20 条
    (kind, text)，kind 取值 ok / error / prefix / prompt / ring / text。
    """

    name = "at"

    def __init__(self, terminator: bytes = b"\r\n", strip: bool = True,
                 max_line: int = 4096) -> None:
        super().__init__(terminator=terminator, strip=strip, max_line=max_line)
        self.last_lines: List[tuple[str, str]] = []

    @staticmethod
    def classify(line: bytes) -> str:
        """给一行响应分类。"""
        text = line.decode("utf-8", "replace").strip()
        upper = text.upper()
        if upper in ("OK", "OK."):
            return "ok"
        if upper.startswith("ERROR") or upper.startswith("+CME ERROR") or upper.startswith("+CMS ERROR"):
            return "error"
        if text.startswith("+"):
            return "prefix"
        if text.startswith(">"):
            return "prompt"
        if upper.startswith("RING") or upper.startswith("NO CARRIER"):
            return "ring"
        return "text"

    def _record(self, lines: List[bytes]) -> List[bytes]:
        """把行记入 last_lines（最多保留 20 条）。"""
        for line in lines:
            self.last_lines.append((self.classify(line), line.decode("utf-8", "replace")))
        if len(self.last_lines) > 20:
            del self.last_lines[:-20]
        return lines

    def feed(self, chunk: bytes) -> List[bytes]:
        return self._record(super().feed(chunk))

    def flush(self) -> List[bytes]:
        """冲刷残留：AT 的 ">" 提示符没有终止符，靠这里取出并分类。"""
        return self._record(super().flush())

    def reset(self) -> None:
        super().reset()
        self.last_lines.clear()


# ---------------------------------------------------------------- 注册表
CODECS: Dict[str, Type[LinkCodec]] = {
    "raw": RawCodec,
    "line": LineCodec,
    "frame": FrameCodec,
    "modbus": ModbusRTUCodec,
    "at": ATLineCodec,
}
