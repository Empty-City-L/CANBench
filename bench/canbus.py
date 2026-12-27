"""CAN 通道传输层：串口 <-> CAN 协议编解码、收发线程、统计与记录。

支持的串口 CAN 适配协议
    slcan       标准文本协议（t/T/r/R 收发 + S/V/O/C 命令），兼容 CANable/USB-CAN-A
    ecan_protol 亿佰特 ECAN-S01 协议模式：13 字节定长帧（帧信息+ID+8 字节数据）
    ecan_trans  亿佰特 ECAN-S01 透明模式：仅数据域透传，帧 ID 由模块 AT 配置固定
    binary      自定义二进制帧 AA/AB + ID + DLC + DATA + XOR
    raw         原始字节，不做帧解析（抓未知适配器用）

设计：CanLink 内部起一个接收线程 + 一个发送线程，回调均在后台线程触发，
上层（Qt）自行跨线程投递。所有方法对未连接状态安全。
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

try:  # pyserial 允许缺省，便于无硬件环境做 UI 联调
    import serial
    from serial.tools import list_ports
except Exception:  # pragma: no cover
    serial = None  # type: ignore
    list_ports = None  # type: ignore


# ---------------------------------------------------------------- 数据模型
@dataclass
class CanFrame:
    """一帧 CAN 报文。"""
    ts: float
    can_id: int
    data: bytes = b""
    extended: bool = False
    rtr: bool = False
    dlc: int = 0
    channel: str = "CAN"
    tx: bool = False
    raw_error: str = ""

    def __post_init__(self) -> None:
        if not self.dlc:
            self.dlc = len(self.data)

    # ---- 展示辅助 ----
    @property
    def id_str(self) -> str:
        return f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"

    def data_hex(self, sep: str = " ") -> str:
        return sep.join(f"{b:02X}" for b in self.data)

    def ascii(self) -> str:
        return "".join(chr(b) if 32 <= b < 127 else "." for b in self.data)

    def kind(self) -> str:
        if self.rtr:
            return "EXT-RTR" if self.extended else "RTR"
        return "EXT" if self.extended else "STD"

    def key(self) -> Tuple[int, bool, bool]:
        return (self.can_id, self.extended, self.rtr)

    def __str__(self) -> str:
        return (f"[{self.ts:12.6f}] {'TX' if self.tx else 'RX'} {self.kind():7s} "
                f"{self.id_str} {self.dlc} {self.data_hex()}")


# ---------------------------------------------------------------- 协议编解码
class CanProtocol:
    name = "base"
    supports_open_cmd = False

    def open_cmd(self, bitrate_kbps: int) -> Optional[bytes]:
        return None

    def close_cmd(self) -> Optional[bytes]:
        return None

    def encode(self, frame: CanFrame) -> bytes:
        raise NotImplementedError

    def decode(self, buf: bytearray) -> List[CanFrame]:
        raise NotImplementedError

    def reset(self) -> None:
        pass


class SlcanProtocol(CanProtocol):
    """标准 slcan：t/T/r/R 帧，S0-S8 设波特率，O 打开，C 关闭。"""
    name = "slcan"
    supports_open_cmd = True

    def open_cmd(self, bitrate_kbps: int) -> bytes:
        code = {10: "1", 20: "2", 50: "3", 100: "3", 125: "4", 250: "5",
                500: "6", 800: "7", 1000: "8"}.get(int(bitrate_kbps), "6")
        return f"S{code}\rO\r".encode()

    def close_cmd(self) -> bytes:
        return b"C\r"

    def encode(self, frame: CanFrame) -> bytes:
        dlc = frame.dlc if frame.dlc else len(frame.data)
        if frame.rtr:
            head = "R" if frame.extended else "r"
            body = f"{frame.can_id:08X}" if frame.extended else f"{frame.can_id:03X}"
            return f"{head}{body}{min(dlc, 8):X}\r".encode()
        head = "T" if frame.extended else "t"
        body = f"{frame.can_id:08X}" if frame.extended else f"{frame.can_id:03X}"
        return f"{head}{body}{min(dlc, 8):X}{frame.data_hex('').upper()}\r".encode()

    def decode(self, buf: bytearray) -> List[CanFrame]:
        out: List[CanFrame] = []
        while True:
            idx = buf.find(b"\r")
            if idx < 0:
                if len(buf) > 4096:
                    del buf[:-256]
                break
            line = bytes(buf[:idx]).decode("ascii", "ignore").strip()
            del buf[:idx + 1]
            frame = self._parse(line)
            if frame is not None:
                out.append(frame)
        return out

    @staticmethod
    def _parse(line: str) -> Optional[CanFrame]:
        if not line:
            return None
        c = line[0]
        if c.lower() not in "tr":
            return None
        extended = c.isupper()
        idlen = 8 if c in "TR" else 3
        try:
            can_id = int(line[1:1 + idlen], 16)
            dlc = int(line[1 + idlen], 16)
            rest = line[2 + idlen:]
            data = bytes.fromhex(rest) if rest else b""
        except (ValueError, IndexError):
            return None
        return CanFrame(time.time(), can_id, data[:dlc], extended, c in "rR", dlc)


class ECANProtolProtocol(CanProtocol):
    """ECAN-S01 协议模式：帧信息(1) + ID(4 大端) + 数据(8)，固定 13 字节。"""
    name = "ecan_protol"
    supports_open_cmd = False
    LEN = 13

    def encode(self, frame: CanFrame) -> bytes:
        info = min(frame.dlc or len(frame.data), 8)
        if frame.extended:
            info |= 0x80
        if frame.rtr:
            info |= 0x40
        payload = bytes(frame.data[:8]).ljust(8, b"\x00")
        return bytes([info]) + frame.can_id.to_bytes(4, "big") + payload

    def decode(self, buf: bytearray) -> List[CanFrame]:
        out: List[CanFrame] = []
        while len(buf) >= self.LEN:
            packet = bytes(buf[:self.LEN])
            del buf[:self.LEN]
            info = packet[0]
            dlc = info & 0x0F
            if dlc > 8:
                continue
            extended = bool(info & 0x80)
            can_id = int.from_bytes(packet[1:5], "big")
            can_id &= 0x1FFFFFFF if extended else 0x7FF
            out.append(CanFrame(time.time(), can_id, packet[5:5 + dlc],
                                extended, bool(info & 0x40), dlc))
        return out


class ECANTransProtocol(CanProtocol):
    """ECAN-S01 透明模式（TRANS）。

    两种输出格式，由模块的 AT+MSG 决定：
      AT+MSG=0,0  → 只有数据域，长度等于实际 DLC（实测 DLC=3 只吐 3 字节）。
                    串口侧没有帧边界，也就无法从字节流恢复帧长，短帧一来就永久错位；
                    只适合总线全是 8 字节帧的场合。
      AT+MSG=1,1  → [帧信息 1B][帧 ID 2B/4B 大端][数据 DLC 字节]，
                    实测 ID=0x123 DLC=8 → 08 01 23 + 8 字节，可正确分帧。
    帧信息：bit7=扩展帧，bit6=远程帧，bit3..0=DLC。
    """
    name = "ecan_trans"

    def __init__(self, with_info: bool = True, data_len: int = 8) -> None:
        self.with_info = with_info
        self.data_len = max(1, min(8, data_len))

    def encode(self, frame: CanFrame) -> bytes:
        """发送方向：**永远只发数据域**。

        实测 AT+MSG=1,1 只影响 CAN→串口方向；串口→CAN 始终把收到的每个字节
        当数据域，DLC 由字节数决定，帧 ID 用 AT+CAN 里配的固定值。
        若在这里加帧头，模块会把帧头也当数据发出去（实测会拆成两帧）。
        """
        data = bytes(frame.data[:8])
        return data if data else bytes(self.data_len)

    def decode(self, buf: bytearray) -> List[CanFrame]:
        out: List[CanFrame] = []
        if self.with_info:
            while buf:
                info = buf[0]
                dlc = info & 0x0F
                extended = bool(info & 0x80)
                idlen = 4 if extended else 2
                need = 1 + idlen + dlc
                if len(buf) < need:
                    break
                packet = bytes(buf[:need])
                del buf[:need]
                can_id = int.from_bytes(packet[1:1 + idlen], "big")
                out.append(CanFrame(time.time(), can_id, packet[1 + idlen:],
                                    extended, bool(info & 0x40), dlc))
        else:
            while len(buf) >= self.data_len:
                data = bytes(buf[:self.data_len])
                del buf[:self.data_len]
                out.append(CanFrame(time.time(), 0, data, dlc=len(data)))
        return out


class BinaryProtocol(CanProtocol):
    """自定义二进制：0xAA(标准) / 0xAB(扩展) + ID + DLC + DATA + XOR。"""
    name = "binary"
    H_STD, H_EXT = 0xAA, 0xAB

    def encode(self, frame: CanFrame) -> bytes:
        if frame.extended:
            head, idb = self.H_EXT, frame.can_id.to_bytes(4, "big")
        else:
            head, idb = self.H_STD, frame.can_id.to_bytes(2, "big")
        payload = bytes([head]) + idb + bytes([min(frame.dlc, 8)]) + frame.data[:8]
        crc = 0
        for b in payload:
            crc ^= b
        return payload + bytes([crc])

    def decode(self, buf: bytearray) -> List[CanFrame]:
        out: List[CanFrame] = []
        while buf:
            if buf[0] not in (self.H_STD, self.H_EXT):
                del buf[0]
                continue
            extended = buf[0] == self.H_EXT
            idlen = 4 if extended else 2
            if len(buf) < idlen + 3:
                break
            dlc = buf[1 + idlen]
            if dlc > 8:
                del buf[0]
                continue
            total = 1 + idlen + 1 + dlc + 1
            if len(buf) < total:
                break
            packet = bytes(buf[:total])
            crc = 0
            for b in packet[:-1]:
                crc ^= b
            if crc != packet[-1]:
                del buf[0]
                continue
            can_id = int.from_bytes(packet[1:1 + idlen], "big")
            out.append(CanFrame(time.time(), can_id, packet[2 + idlen:2 + idlen + dlc],
                                extended, False, dlc))
            del buf[:total]
        return out


class C3CANProtocol(CanProtocol):
    """C3CAN 分析台文本协议（ESP32-C3 + MCP2515）。

    串口 -> 上位机（流式，每行一条）：
        @CAN,<seq>,<dir>,<ts_us>,<bus>,<flags>,<id_hex>,<dlc>,<data_hex>
        例：@CAN,0,1,2243115,A,4,399,8,0510000000A0000C
        flags: bit2=本机发送  bit1=RTR  bit0=扩展帧
    上位机 -> 串口（命令）：
        !TX,<bus>,<id_hex>,<dlc>,<data_hex>
        !PING / !STREAM,on|off / !BUS,<bus>,on|off
    """
    name = "c3can"

    def __init__(self) -> None:
        self._buf = bytearray()

    def encode(self, frame: CanFrame) -> bytes:
        bus = "A"
        payload = frame.data_hex("").upper()
        return f"!TX,{bus},{frame.can_id:03X},{min(frame.dlc, 8)},{payload}\n".encode()

    def decode(self, buf: bytearray) -> List[CanFrame]:
        out: List[CanFrame] = []
        while True:
            idx = buf.find(b"\n")
            if idx < 0:
                if len(buf) > 8192:
                    del buf[:-512]
                break
            line = bytes(buf[:idx]).decode("ascii", "ignore").strip()
            del buf[:idx + 1]
            frame = self._parse(line)
            if frame is not None:
                out.append(frame)
        return out

    @staticmethod
    def _parse(line: str) -> Optional[CanFrame]:
        if not line.upper().startswith("@CAN,"):
            return None
        parts = line.split(",")
        if len(parts) < 9:
            return None
        try:
            ts_us = int(parts[3])
            flags = int(parts[5])
            can_id = int(parts[6], 16)
            dlc = int(parts[7])
            data = bytes.fromhex(parts[8]) if len(parts) > 8 and parts[8] else b""
        except (ValueError, IndexError):
            return None
        # flags bit2 表示「分析台本机发出的帧」，在总线上它仍是可见报文，
        # 因此统一按 RX 显示，只在备注里标出自环来源。
        frame = CanFrame(ts_us / 1e6 if ts_us > 1e12 else time.time(),
                         can_id, data[:dlc], bool(flags & 1), bool(flags & 2), dlc)
        frame.raw_error = "self-tx" if flags & 4 else ""
        return frame


class RawProtocol(CanProtocol):
    """原始透传：按空闲时间切块，主要给未知适配器抓字节。"""
    name = "raw"

    def encode(self, frame: CanFrame) -> bytes:
        return bytes(frame.data)

    def decode(self, buf: bytearray) -> List[CanFrame]:
        if not buf:
            return []
        data = bytes(buf)
        buf.clear()
        return [CanFrame(time.time(), 0, data, dlc=len(data))]


PROTOCOLS: Dict[str, type[CanProtocol]] = {
    "slcan": SlcanProtocol,
    "ecan_protol": ECANProtolProtocol,
    "ecan_trans": ECANTransProtocol,
    "ecan_trans_raw": ECANTransProtocol,   # 同一实现，构造时传 with_info=False
    "binary": BinaryProtocol,
    "c3can": C3CANProtocol,
    "raw": RawProtocol,
}

#: 下拉框文本以键名开头，方便和旧版 Tk 界面里的 ecan_trans / slcan 一一对应
PROTOCOL_LABELS = {
    "slcan": "slcan · USB-CAN-A / CANable 文本协议",
    "ecan_protol": "ecan_protol · ECAN-S01 协议模式（13 字节帧，可发任意 ID）",
    "ecan_trans": "ecan_trans · ECAN-S01 透明模式：带帧信息 + ID（接收最完整）",
    "ecan_trans_raw": "ecan_trans_raw · ECAN-S01 透明模式：仅数据域（旧版行为，全 8 字节帧）",
    "binary": "binary · 自定义 AA/AB 二进制帧",
    "c3can": "c3can · C3CAN 分析台文本协议（@CAN / !TX）",
    "raw": "raw · 原始字节透传",
}


# ---------------------------------------------------------------- 统计
@dataclass
class CanStats:
    rx_frames: int = 0
    tx_frames: int = 0
    rx_bytes: int = 0
    tx_bytes: int = 0
    errors: int = 0
    started: float = field(default_factory=time.monotonic)
    _rx_window: List[float] = field(default_factory=list)

    def mark_rx(self, t: float, nbytes: int) -> None:
        self.rx_frames += 1
        self.rx_bytes += nbytes
        self._rx_window.append(t)
        if len(self._rx_window) > 4096:
            del self._rx_window[:2048]

    def rate(self, window: float = 2.0) -> float:
        now = time.time()
        self._rx_window = [t for t in self._rx_window if now - t <= window]
        return len(self._rx_window) / window


# ---------------------------------------------------------------- 链路
class CanLink:
    """CAN 串口链路。

    on_frame(CanFrame) 在接收线程触发；on_log(level, text) 在任何线程触发；
    on_closed(reason) 在链路关闭时触发一次。
    """

    def __init__(self, port: str, baudrate: int = 115200, protocol: str = "slcan",
                 bitrate_kbps: int = 500,
                 on_frame: Optional[Callable[[CanFrame], None]] = None,
                 on_log: Optional[Callable[[str, str], None]] = None,
                 on_closed: Optional[Callable[[str], None]] = None) -> None:
        self.port = port
        self.baudrate = baudrate
        self.protocol_name = protocol
        proto_cls = PROTOCOLS.get(protocol, SlcanProtocol)
        if protocol == "ecan_trans":
            self.protocol: CanProtocol = ECANTransProtocol(with_info=True)
        elif protocol == "ecan_trans_raw":
            self.protocol = ECANTransProtocol(with_info=False)
        else:
            self.protocol = proto_cls()
        self.bitrate_kbps = bitrate_kbps
        self.auto_configure = True
        self.on_frame = on_frame
        self.on_log = on_log or (lambda lvl, msg: None)
        self.on_closed = on_closed
        self.stats = CanStats()
        self.serial_port = None  # type: ignore
        self._running = False
        self._rx_thread: Optional[threading.Thread] = None
        self._txq: "queue.Queue[bytes]" = queue.Queue(maxsize=20000)
        self._tx_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._periodic: Dict[str, dict] = {}
        self._periodic_stop = threading.Event()
        self._periodic_thread: Optional[threading.Thread] = None
        self.last_error = ""

    # ---- 生命周期 ----
    def _open_guarded(self, timeout: float = 4.0):
        """带时限地打开串口，返回 (handle, 错误说明)。

        蓝牙串口、被占用的口、半掉线的 USB 转串口都可能让 Serial() 阻塞十几秒；
        这里把 open 放进子线程，超时就放弃，避免 UI 无响应。
        """
        if serial is None:
            return None, "未安装 pyserial"
        box: dict = {}
        gate = threading.Lock()

        def worker() -> None:
            try:
                if "://" in self.port:
                    handle = serial.serial_for_url(self.port, timeout=0.05)
                else:
                    handle = serial.Serial(
                        port=self.port, baudrate=self.baudrate, bytesize=8,
                        parity="N", stopbits=1, timeout=0.02,
                        rtscts=False, dsrdtr=False,
                    )
            except Exception as exc:  # noqa: BLE001
                with gate:
                    box["err"] = exc
                return
            with gate:
                if box.get("abandoned"):
                    try:
                        handle.close()
                    except Exception:
                        pass
                    return
                box["ser"] = handle

        thread = threading.Thread(target=worker, name="can-open", daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            with gate:
                box["abandoned"] = True
            return None, f"打开超时（{timeout:.0f} s）：端口被占用或是蓝牙/虚拟串口"
        with gate:
            if "ser" in box:
                return box["ser"], ""
            return None, self._friendly_error(box.get("err"))

    @property
    def is_open(self) -> bool:
        return bool(self.serial_port and getattr(self.serial_port, "is_open", False))

    def open(self) -> bool:
        if serial is None:
            self.last_error = "未安装 pyserial"
            self._safe_log("error", self.last_error)
            return False
        handle, err = self._open_guarded()
        if handle is None:
            self.last_error = err
            self._safe_log("error", f"打开 {self.port} 失败：{self.last_error}")
            self.serial_port = None
            return False
        self.serial_port = handle

        # 模块配置必须抢在接收线程启动之前：否则 RX 线程会把 AT 模式的
        # 应答（"AT MODE" / "+OK"）读走，配置判定必然失败。
        cmd = self.protocol.open_cmd(self.bitrate_kbps)
        if cmd:
            try:
                self.serial_port.write(cmd)
            except Exception:  # noqa: BLE001
                pass
        if self.protocol_name in ("ecan_trans", "ecan_trans_raw") and self.auto_configure:
            self._configure_ecan(with_info=(self.protocol_name == "ecan_trans"))

        self._running = True
        self._rx_thread = threading.Thread(target=self._rx_loop, name="can-rx", daemon=True)
        self._rx_thread.start()
        self._tx_thread = threading.Thread(target=self._tx_loop, name="can-tx", daemon=True)
        self._tx_thread.start()
        self._periodic_stop.clear()
        self._periodic_thread = threading.Thread(target=self._periodic_loop,
                                                 name="can-periodic", daemon=True)
        self._periodic_thread.start()

        self._safe_log("info", f"{self.port} @ {self.baudrate} 已打开，协议 {self.protocol_name}"
                            f"，CAN {self.bitrate_kbps} kbps")
        return True

    # ---- ECAN-S01 自动配置 ----
    def _configure_ecan(self, with_info: bool = True) -> None:
        """让 ECAN-S01 的输出格式和所选协议一致。

        with_info=True  → AT+MSG=1,1，输出 [帧信息][帧 ID][数据]，短帧也不会错位；
        with_info=False → AT+MSG=0,0，只输出数据域（旧版行为，要求全是 8 字节帧）。

        流程：+++ 进 AT → AT+MSG=x,x → AT+EXAT 退出。必须在接收线程启动前
        同步执行（RX 线程会抢占串口读）。失败只记日志，不影响后续接收。
        """
        try:
            ser = self.serial_port
            if ser is None:
                return

            def drain(seconds: float = 0.15) -> bytes:
                end = time.monotonic() + seconds
                buf = bytearray()
                while time.monotonic() < end:
                    n = getattr(ser, "in_waiting", 0) or 0
                    if n:
                        buf += ser.read(n)
                    else:
                        time.sleep(0.02)
                return bytes(buf)

            drain(0.1)
            ser.write(b"+++")
            time.sleep(0.12)
            ser.write(b"AT")
            time.sleep(0.25)
            hello = drain(0.2)
            if b"AT MODE" not in hello:
                self._safe_log("debug", "ECAN-S01 未进入 AT 模式，保持当前输出格式")
                return
            want = b"1,1" if with_info else b"0,0"
            ser.write(b"AT+MSG=" + want + b"\r\n")
            time.sleep(0.2)
            resp = drain(0.2)
            ser.write(b"AT+EXAT\r\n")
            time.sleep(0.2)
            drain(0.15)
            if b"+OK" in resp:
                what = "帧信息 + 帧 ID" if with_info else "仅数据域"
                self._safe_log("info", f"ECAN-S01 输出格式已设为：{what}（AT+MSG={want.decode()}）")
            else:
                self._safe_log("warn", f"设置 MSG 失败：{resp[:40]!r}")
        except Exception as exc:  # noqa: BLE001
            self._safe_log("debug", f"ECAN-S01 自动配置跳过：{exc}")

    def close(self, reason: str = "用户关闭") -> None:
        if not self._running and self.serial_port is None:
            return
        self._running = False
        self._periodic_stop.set()
        try:
            if self.serial_port and getattr(self.serial_port, "is_open", False):
                cmd = self.protocol.close_cmd()
                if cmd:
                    try:
                        self.serial_port.write(cmd)
                    except Exception:  # noqa: BLE001
                        pass
                self.serial_port.close()
        except Exception:  # noqa: BLE001
            pass
        for th in (self._rx_thread, self._tx_thread):
            if th and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=1.0)
        self.serial_port = None
        self.stats._rx_window.clear()
        self._safe_log("info", f"{self.port} 已关闭（{reason}）")
        if self.on_closed:
            self.on_closed(reason)

    # ---- 发送 ----
    def send(self, frame: CanFrame) -> bool:
        if not self.is_open:
            self._safe_log("warn", "发送失败：链路未打开")
            return False
        try:
            raw = self.protocol.encode(frame)
        except Exception as exc:  # noqa: BLE001
            self._safe_log("error", f"编码失败：{exc}")
            return False
        try:
            self._txq.put_nowait(raw)
            return True
        except queue.Full:
            self._safe_log("warn", "发送队列已满，丢弃一帧")
            return False

    def send_raw(self, data: bytes) -> bool:
        if not self.is_open:
            return False
        try:
            self._txq.put_nowait(data)
            return True
        except queue.Full:
            return False

    # ---- 周期发送 ----
    def add_periodic(self, name: str, frame: CanFrame, period_ms: int,
                     count: int = 0) -> None:
        self._periodic[name] = {"frame": frame, "period": max(1, period_ms) / 1000.0,
                                "next": time.time(), "count": count, "sent": 0}

    def remove_periodic(self, name: str) -> None:
        self._periodic.pop(name, None)

    def clear_periodic(self) -> None:
        self._periodic.clear()

    def _periodic_loop(self) -> None:
        while not self._periodic_stop.is_set():
            now = time.time()
            for name, item in list(self._periodic.items()):
                if now >= item["next"]:
                    item["next"] = now + item["period"]
                    frame = item["frame"]
                    self.send(CanFrame(frame.ts, frame.can_id, frame.data,
                                       frame.extended, frame.rtr, frame.dlc,
                                       frame.channel, tx=True))
                    item["sent"] += 1
                    if item["count"] and item["sent"] >= item["count"]:
                        self._periodic.pop(name, None)
            time.sleep(0.002)

    # ---- 线程 ----
    def _rx_loop(self) -> None:
        buf = bytearray()
        while self._running and self.serial_port is not None:
            try:
                waiting = self.serial_port.in_waiting
                chunk = self.serial_port.read(max(1, min(waiting, 8192)))
            except Exception as exc:  # noqa: BLE001
                if self._running:
                    self.last_error = self._friendly_error(exc)
                    self.stats.errors += 1
                    self._safe_log("error", f"接收异常：{self.last_error}")
                    self.close(f"串口异常：{self.last_error}")
                return
            if not chunk:
                continue
            buf.extend(chunk)
            self.stats.rx_bytes += len(chunk)
            try:
                frames = self.protocol.decode(buf)
            except Exception as exc:  # noqa: BLE001
                self.stats.errors += 1
                self._safe_log("error", f"解析异常：{exc}")
                continue
            for frame in frames:
                frame.channel = self.port
                self.stats.mark_rx(frame.ts, len(frame.data))
                if not self._safe_emit(self.on_frame, frame):
                    return   # 上层已销毁（程序退出），线程自行收工
        return

    def _tx_loop(self) -> None:
        while self._running:
            try:
                raw = self._txq.get(timeout=0.1)
            except queue.Empty:
                continue
            if not self.is_open:
                continue
            try:
                self.serial_port.write(raw)
                self.stats.tx_frames += 1
                self.stats.tx_bytes += len(raw)
            except Exception as exc:  # noqa: BLE001
                self.stats.errors += 1
                self._safe_log("error", f"发送异常：{self._friendly_error(exc)}")

    # ---- 回调保护 ----
    def _safe_emit(self, fn, *args) -> bool:
        """调用上层回调；回调宿主已销毁时返回 False，让线程安静退出。

        Qt 里回调通常是 signal.emit，窗口关闭后 QObject 被析构，
        再 emit 会抛 RuntimeError("Signal source has been deleted")。
        这不是错误状态，而是「该收工了」。
        """
        if fn is None:
            return True
        try:
            fn(*args)
            return True
        except RuntimeError:
            self._running = False
            return False
        except Exception:  # noqa: BLE001
            return True

    def _safe_log(self, level: str, text: str) -> None:
        self._safe_emit(self.on_log, level, text)

    # ---- 工具 ----
    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        text = str(exc)
        mapping = {
            "拒绝访问": "串口被其它程序占用（关闭调试器/串口助手后重试）",
            "Access is denied": "串口被其它程序占用（关闭调试器/串口助手后重试）",
            "系统找不到指定的文件": "串口不存在，检查 USB 线或端口号",
            "FileNotFoundError": "串口不存在，检查 USB 线或端口号",
            "could not open port": "串口无法打开：不存在或被占用",
        }
        for key, friendly in mapping.items():
            if key in text:
                return friendly
        return text or exc.__class__.__name__


# ---------------------------------------------------------------- 端口枚举
@dataclass
class PortEntry:
    device: str
    description: str = ""
    hwid: str = ""

    @property
    def label(self) -> str:
        return f"{self.device} · {self.description}" if self.description else self.device


def enumerate_ports() -> List[PortEntry]:
    if list_ports is None:
        return []
    out: List[PortEntry] = []
    for p in list_ports.comports():
        out.append(PortEntry(p.device, p.description or "", p.hwid or ""))
    out.sort(key=lambda e: e.device)
    return out


def frame_bits(dlc: int, extended: bool, rtr: bool = False) -> int:
    """估算单帧总线占用位数（最坏填充系数 1.15，含 3 bit 帧间隔）。"""
    if rtr:
        base = 47 - 0 + (20 if extended else 0)
        return int(base * 1.15) + 3
    base = 47 + 8 * dlc + (20 if extended else 0)
    return int(base * 1.15) + 3
