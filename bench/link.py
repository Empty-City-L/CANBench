"""串口链路层：后台收发线程 + 热插拔监测 + 统计计数。

设计要点：
- 接收线程：ser.read(max(1, in_waiting)) + timeout 0.05，close 时 join 可靠退出；
- 发送线程：queue.Queue 聚合后批量写，不阻塞调用方（UI 线程）；
- 所有回调（on_packet / on_raw / on_log / on_closed）都在后台线程里触发，
  Qt 侧自己用信号转到主线程；
- 断开（用户关闭 / 设备拔出 / 读写异常）只会调用一次 on_closed；
- 只用标准库 + pyserial，不 import PySide6。pyserial 采用软导入：
  没装 pyserial 时模块仍可导入，list_ports() 返回空、open() 记录错误。
"""
from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

try:  # 软导入，便于无 pyserial 环境做单元测试
    import serial
    from serial.tools import list_ports as _list_ports
    _SERIAL_AVAILABLE = True
    _SERIAL_IMPORT_ERROR = ""
except Exception as _exc:  # pragma: no cover - 取决于环境
    serial = None  # type: ignore[assignment]
    _list_ports = None  # type: ignore[assignment]
    _SERIAL_AVAILABLE = False
    _SERIAL_IMPORT_ERROR = str(_exc)

from .codecs import LinkCodec

__all__ = [
    "PortInfo",
    "list_ports",
    "friendly_port_label",
    "SerialLink",
    "PortWatcher",
    "watch_port_presence",
    "port_present",
]

LogCallback = Callable[[str, str], None]
PacketCallback = Callable[[bytes, float], None]
ClosedCallback = Callable[[str], None]


def _noop_log(level: str, message: str) -> None:
    """默认日志回调：静默丢弃。"""


# ---------------------------------------------------------------- 端口枚举
@dataclass
class PortInfo:
    """一个串口端口的静态信息。"""

    device: str
    description: str = ""
    hwid: str = ""
    vid: Optional[int] = None
    pid: Optional[int] = None
    serial_number: Optional[str] = None
    manufacturer: Optional[str] = None
    is_serial: bool = True
    extra: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        """转成普通字典，方便写日志或存配置。"""
        return {
            "device": self.device,
            "description": self.description,
            "hwid": self.hwid,
            "vid": self.vid,
            "pid": self.pid,
            "serial_number": self.serial_number,
            "manufacturer": self.manufacturer,
            "is_serial": self.is_serial,
        }


_PORT_RE = re.compile(r"([A-Za-z]*)(\d+)$")


def _device_sort_key(device: str) -> tuple:
    """自然排序键：COM2 排在 COM10 前面。"""
    match = _PORT_RE.match(device or "")
    if match:
        return (match.group(1).upper(), int(match.group(2)), device)
    return (str(device or ""), 0, str(device or ""))


def list_ports() -> List[PortInfo]:
    """枚举本机串口，按设备名自然排序（COM2 < COM10）。

    没有 pyserial 或枚举异常时返回空列表，绝不抛异常。
    """
    if not _SERIAL_AVAILABLE or _list_ports is None:
        return []
    try:
        ports = list(_list_ports.comports())
    except Exception:
        return []
    result: List[PortInfo] = []
    for port in ports:
        vid = getattr(port, "vid", None)
        pid = getattr(port, "pid", None)
        result.append(
            PortInfo(
                device=str(getattr(port, "device", "") or ""),
                description=str(getattr(port, "description", "") or ""),
                hwid=str(getattr(port, "hwid", "") or ""),
                vid=int(vid) if isinstance(vid, int) else None,
                pid=int(pid) if isinstance(pid, int) else None,
                serial_number=getattr(port, "serial_number", None),
                manufacturer=getattr(port, "manufacturer", None),
                is_serial=True,
            )
        )
    result.sort(key=lambda info: _device_sort_key(info.device))
    return result


def friendly_port_label(p: PortInfo) -> str:
    """生成下拉框用的友好标签，例如 "COM22 · CH344-A (1A86:55D5)"。"""
    device = getattr(p, "device", "") or "?"
    desc = str(getattr(p, "description", "") or "").strip()
    vid = getattr(p, "vid", None)
    pid = getattr(p, "pid", None)
    usb = ""
    if isinstance(vid, int) and isinstance(pid, int):
        usb = " (%04X:%04X)" % (vid, pid)
    if desc and desc.upper() != device.upper():
        return "%s · %s%s" % (device, desc, usb)
    return "%s%s" % (device, usb)


def port_present(device: str) -> bool:
    """判断某个串口设备当前是否存在（设备名精确匹配，忽略大小写）。"""
    target = str(device or "").strip().lower()
    if not target:
        return False
    return any(info.device.strip().lower() == target for info in list_ports())


# ---------------------------------------------------------------- 错误翻译
_ACCESS_DENIED = (
    "拒绝访问",
    "access is denied",
    "errno 13",
    "permissionerror",
    "permission denied",
    "clearcommerror",
)


def _friendly_open_error(port: str, exc: BaseException) -> str:
    """把打开串口失败的异常翻译成中文说明（占用 / 不存在 / 无效）。"""
    text = "%s" % (exc,)
    low = text.lower()
    name = type(exc).__name__
    if any(key in low for key in _ACCESS_DENIED) or name == "PermissionError":
        return "拒绝访问 %s：端口被其它程序占用（关闭串口助手或其它上位机后重试）" % port
    if "filenotfound" in low or "file not found" in low or "系统找不到" in text or "cannot find" in low:
        return "端口不存在 %s：设备未插入或已被拔出" % port
    if "busy" in low or "占用" in text:
        return "端口 %s 被占用，请关闭占用该串口的程序" % port
    if "invalid" in low and "port" in low:
        return "端口名无效 %s：请使用 COM1 这类名称" % port
    if name == "SerialException":
        return "串口 %s 打开失败：%s" % (port, text)
    return "串口 %s 打开失败：%s: %s" % (port, name, text)


# ---------------------------------------------------------------- SerialLink
class SerialLink:
    """后台收线程 + 发送队列的串口链路。

    典型用法::

        link = SerialLink("COM22", 921600, codec=FrameCodec(b"\xAA"),
                          on_packet=on_packet, on_log=on_log,
                          on_closed=on_closed)
        if link.open():
            link.send(b"hello")
            ...
            link.close("user")
    """

    #: 发送队列上限，队满时 send 直接失败，避免内存无界增长
    TX_QUEUE_MAX = 4096
    #: 接收线程 read 超时（秒）
    RX_TIMEOUT = 0.05
    #: 单次批量写的最大块数
    TX_BATCH = 32

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: float = 1.0,
        codec: Optional[LinkCodec] = None,
        on_packet: Optional[PacketCallback] = None,
        on_raw: Optional[PacketCallback] = None,
        on_log: Optional[LogCallback] = None,
        on_closed: Optional[ClosedCallback] = None,
        read_chunk: int = 4096,
    ) -> None:
        self.port = str(port)
        self.baudrate = int(baudrate)
        self.bytesize = int(bytesize)
        self.parity = str(parity)
        self.stopbits = float(stopbits)
        self.codec: Optional[LinkCodec] = codec
        self.read_chunk = max(64, int(read_chunk))

        self.on_packet = on_packet
        self.on_raw = on_raw
        self.on_log = on_log or _noop_log
        self.on_closed = on_closed

        # 统计计数：CPython 下 int 自增是原子的，无需加锁
        self.rx_bytes = 0
        self.tx_bytes = 0
        self.rx_packets = 0
        self.tx_packets = 0
        self.errors = 0
        self.last_error: Optional[str] = None
        self.connected_at: Optional[float] = None
        self.closed_at: Optional[float] = None

        self._ser: Any = None
        self._lock = threading.RLock()
        self._open = False
        self._closed_notified = False
        self._rx_thread: Optional[threading.Thread] = None
        self._tx_thread: Optional[threading.Thread] = None
        self._txq: "queue.Queue[Optional[bytes]]" = queue.Queue(maxsize=self.TX_QUEUE_MAX)

    # -------------------------------------------------- 基础属性
    @property
    def is_open(self) -> bool:
        """链路是否处于打开状态。"""
        return self._open

    @property
    def ser(self) -> Any:
        """底层 pyserial 对象（仅供查询，不要直接读写）。"""
        return self._ser

    def _log(self, level: str, message: str) -> None:
        """安全触发日志回调（回调异常不影响链路）。"""
        try:
            self.on_log(level, message)
        except Exception:
            pass

    def set_codec(self, codec: Optional[LinkCodec]) -> None:
        """运行中切换编解码器（线程安全，旧 codec 缓冲会被重置）。"""
        with self._lock:
            if self.codec is not None:
                try:
                    self.codec.reset()
                except Exception:
                    pass
            self.codec = codec

    # -------------------------------------------------- 打开 / 关闭
    def open(self) -> bool:
        """打开串口并启动收发线程；失败返回 False，原因写 last_error 与 on_log。"""
        if not _SERIAL_AVAILABLE:
            self.last_error = "pyserial 不可用: %s" % _SERIAL_IMPORT_ERROR
            self._log("error", self.last_error)
            return False

        def factory() -> Any:
            # URL 形式（loop:// socket:// rfc2217:// 等）走 serial_for_url，
            # 实体串口（COMx）走标准 Serial；两者都能用同一个打开流程。
            if "://" in self.port:
                return serial.serial_for_url(
                    self.port,
                    baudrate=self.baudrate,
                    bytesize=self.bytesize,
                    parity=self.parity,
                    stopbits=self.stopbits,
                    timeout=self.RX_TIMEOUT,
                    write_timeout=1.0,
                )
            return serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=self.bytesize,
                parity=self.parity,
                stopbits=self.stopbits,
                timeout=self.RX_TIMEOUT,
                write_timeout=1.0,
                rtscts=False,
                dsrdtr=False,
            )

        return self._open_with(factory)

    def attach_url(self, url: str, **kwargs: Any) -> bool:
        """用 serial.serial_for_url 打开（例如 loop://），供自测与虚拟串口使用。"""
        if not _SERIAL_AVAILABLE:
            self.last_error = "pyserial 不可用: %s" % _SERIAL_IMPORT_ERROR
            self._log("error", self.last_error)
            return False

        def factory() -> Any:
            params: Dict[str, Any] = dict(
                baudrate=self.baudrate,
                bytesize=self.bytesize,
                parity=self.parity,
                stopbits=self.stopbits,
                timeout=self.RX_TIMEOUT,
                write_timeout=1.0,
            )
            params.update(kwargs)
            return serial.serial_for_url(url, **params)

        return self._open_with(factory)

    def _open_with(self, factory: Callable[[], Any], timeout: float = 4.0) -> bool:
        """公共打开流程：factory 负责真正创建 serial 对象。

        打开动作放在子线程里跑，超过 timeout 秒视为阻塞（蓝牙串口、半掉线的
        USB 转串口、被驱动挂住的端口都会这样），直接报错返回，绝不让调用方
        （通常是 UI 线程）卡死。超时后被放弃的句柄由子线程自己关掉。
        """
        if self._open:
            self._log("warn", "串口 %s 已经打开" % self.port)
            return True
        box: Dict[str, Any] = {}
        gate = threading.Lock()

        def worker() -> None:
            try:
                handle = factory()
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

        opener = threading.Thread(target=worker, name="SerialLink-open-%s" % self.port,
                                  daemon=True)
        opener.start()
        opener.join(timeout)
        if opener.is_alive():
            with gate:
                box["abandoned"] = True
            self.errors += 1
            self.last_error = ("打开 %s 超时（%.1f s）：端口可能被占用或是蓝牙/虚拟串口"
                               % (self.port, timeout))
            self._log("error", self.last_error)
            return False
        with gate:
            if "ser" not in box:
                exc = box.get("err")
                self.errors += 1
                self.last_error = _friendly_open_error(self.port, exc)  # type: ignore[arg-type]
                self._log("error", self.last_error)
                return False
            ser = box["ser"]

        with self._lock:
            self._ser = ser
            self._open = True
            self._closed_notified = False
            self.connected_at = time.time()
            self.closed_at = None
            if self.codec is not None:
                try:
                    self.codec.reset()
                except Exception:
                    pass

        self._drain_tx_queue()   # 清掉上一轮残留

        self._rx_thread = threading.Thread(
            target=self._rx_loop, name="SerialLink-rx-%s" % self.port, daemon=True
        )
        self._tx_thread = threading.Thread(
            target=self._tx_loop, name="SerialLink-tx-%s" % self.port, daemon=True
        )
        self._rx_thread.start()
        self._tx_thread.start()
        self._log(
            "info",
            "已打开 %s @ %d %d%s%.0f" % (self.port, self.baudrate, self.bytesize, self.parity, self.stopbits),
        )
        return True

    def close(self, reason: str = "user") -> None:
        """关闭链路；可重复调用，on_closed 只会触发一次。"""
        self._shutdown(reason, join=True)

    def _shutdown(self, reason: str, join: bool = True) -> None:
        """内部关闭流程：停标志 -> 关句柄 -> 停线程 -> 通知一次。"""
        with self._lock:
            was_open = self._open
            self._open = False
            ser = self._ser
        try:
            self._txq.put_nowait(None)   # 叫醒发送线程退出
        except queue.Full:
            pass
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        if join:
            current = threading.current_thread()
            for thread in (self._rx_thread, self._tx_thread):
                if thread is not None and thread is not current:
                    thread.join(timeout=1.5)
        with self._lock:
            self._ser = None
            self.closed_at = time.time()
        if was_open:
            self._notify_closed(reason or "user")

    def _notify_closed(self, reason: str) -> None:
        """保证 on_closed 全生命周期只调用一次。"""
        with self._lock:
            if self._closed_notified:
                return
            self._closed_notified = True
        self._log("info", "串口 %s 已关闭（%s）" % (self.port, reason))
        if self.on_closed is not None:
            try:
                self.on_closed(reason)
            except Exception:
                pass

    def _drain_tx_queue(self) -> None:
        """丢弃发送队列中残留待发数据。"""
        while True:
            try:
                self._txq.get_nowait()
            except queue.Empty:
                return

    # -------------------------------------------------- 接收线程
    def _rx_loop(self) -> None:
        """后台接收循环：读原始字节 -> codec 分帧 -> 触发回调。"""
        try:
            while self._open:
                ser = self._ser
                if ser is None:
                    break
                try:
                    waiting = int(getattr(ser, "in_waiting", 0) or 0)
                except Exception:
                    waiting = 0
                size = min(max(1, waiting), self.read_chunk)
                try:
                    chunk = ser.read(size)
                except Exception as exc:
                    self.errors += 1
                    self.last_error = "读串口失败: %s" % (exc,)
                    self._log("error", self.last_error)
                    self._shutdown("read-error", join=False)
                    return
                now = time.monotonic()
                if chunk:
                    self.rx_bytes += len(chunk)
                    self._dispatch_raw(chunk, now)
                    self._dispatch_packets(chunk, now)
                else:
                    self._flush_idle()
        except Exception as exc:  # pragma: no cover - 兜底
            self.errors += 1
            self.last_error = "接收线程异常: %s" % (exc,)
            self._log("error", self.last_error)
            self._shutdown("rx-error", join=False)

    def _dispatch_raw(self, chunk: bytes, ts: float) -> None:
        """触发 on_raw 回调（原始字节 + 单调时间戳）。"""
        if self.on_raw is None:
            return
        try:
            self.on_raw(bytes(chunk), ts)
        except Exception as exc:
            self.errors += 1
            self._log("error", "on_raw 回调异常: %s" % (exc,))

    def _dispatch_packets(self, chunk: bytes, ts: float) -> None:
        """把原始字节交给 codec 分帧，并逐个触发 on_packet 回调。

        没有 codec 时退化为「每次读取即一包」，保证未配置分帧也能看到数据。
        """
        codec = self.codec
        if codec is None:
            if self.on_packet is not None and chunk:
                self.rx_packets += 1
                try:
                    self.on_packet(bytes(chunk), time.monotonic())
                except Exception as exc:
                    self.errors += 1
                    self._log("error", "on_packet 回调异常: %s" % (exc,))
            return
        try:
            packets = codec.feed(bytes(chunk))
        except Exception as exc:
            self.errors += 1
            self.last_error = "codec 解析异常: %s" % (exc,)
            self._log("error", self.last_error)
            return
        for packet in packets:
            self.rx_packets += 1
            if self.on_packet is not None:
                try:
                    self.on_packet(packet, time.monotonic())
                except Exception as exc:
                    self.errors += 1
                    self._log("error", "on_packet 回调异常: %s" % (exc,))

    def _flush_idle(self) -> None:
        """空闲时冲刷 codec 缓存（RawCodec 的 idle_timeout 依赖它）。"""
        codec = self.codec
        if codec is None:
            return
        if float(getattr(codec, "idle_timeout", 0.0) or 0.0) <= 0:
            return
        try:
            if not codec.has_pending():
                return
            packets = codec.flush()
        except Exception:
            return
        for packet in packets:
            self.rx_packets += 1
            if self.on_packet is not None:
                try:
                    self.on_packet(packet, time.monotonic())
                except Exception:
                    pass

    # -------------------------------------------------- 发送线程
    def _tx_loop(self) -> None:
        """后台发送循环：从队列取数据并批量写。"""
        while True:
            try:
                first = self._txq.get(timeout=0.1)
            except queue.Empty:
                if not self._open:
                    return
                continue
            if first is None:
                return
            batch: List[bytes] = [first]
            stop = False
            for _ in range(self.TX_BATCH - 1):
                try:
                    item = self._txq.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    stop = True
                    break
                batch.append(item)
            if not self._write_batch(batch):
                return
            if stop:
                return

    def _write_batch(self, batch: List[bytes]) -> bool:
        """合并一批字节一次写出；返回 False 表示链路已断。"""
        data = b"".join(batch)
        if not data:
            return True
        ser = self._ser
        if ser is None or not self._open:
            self._log("warn", "发送丢弃：串口已关闭")
            return False
        try:
            written = ser.write(data)
            flush = getattr(ser, "flush", None)
            if callable(flush):
                flush()
            count = int(written) if isinstance(written, int) else len(data)
            self.tx_bytes += count
            self.tx_packets += len(batch)
            return True
        except Exception as exc:
            self.errors += 1
            self.last_error = "写串口失败: %s" % (exc,)
            self._log("error", self.last_error)
            self._shutdown("write-error", join=False)
            return False

    # -------------------------------------------------- 发送接口
    def send(self, payload: bytes) -> bool:
        """经 codec.encode 编码后写入发送队列。"""
        if not self._open:
            self.last_error = "发送失败：串口未打开"
            self._log("warn", self.last_error)
            return False
        data = bytes(payload)
        codec = self.codec
        if codec is not None:
            try:
                data = codec.encode(data)
            except Exception as exc:
                self.errors += 1
                self.last_error = "编码失败: %s" % (exc,)
                self._log("error", self.last_error)
                return False
        return self.send_raw(data)

    def send_raw(self, data: bytes) -> bool:
        """不经 codec，直接把字节塞进发送队列。"""
        if not self._open:
            self.last_error = "发送失败：串口未打开"
            self._log("warn", self.last_error)
            return False
        try:
            self._txq.put(bytes(data), timeout=0.5)
            return True
        except queue.Full:
            self.errors += 1
            self.last_error = "发送队列已满，数据丢弃"
            self._log("error", self.last_error)
            return False
        except Exception as exc:
            self.errors += 1
            self.last_error = "入队失败: %s" % (exc,)
            self._log("error", self.last_error)
            return False

    # -------------------------------------------------- 控制线
    def _ctrl(self, name: str, value: Any) -> bool:
        """控制线通用写操作：best effort，失败返回 False 不抛异常。"""
        ser = self._ser
        if ser is None or not self._open:
            return False
        try:
            setattr(ser, name, value)
            return True
        except Exception as exc:
            self.last_error = "%s 设置失败: %s" % (name, exc)
            self._log("warn", self.last_error)
            return False

    def set_dtr(self, v: bool) -> bool:
        """设置 DTR 电平。"""
        return self._ctrl("dtr", bool(v))

    def set_rts(self, v: bool) -> bool:
        """设置 RTS 电平。"""
        return self._ctrl("rts", bool(v))

    def set_break(self, v: bool) -> bool:
        """进入/退出 BREAK 状态。"""
        return self._ctrl("break_condition", bool(v))

    def pulse_dtr(self, ms: int = 100) -> None:
        """后台线程拉低再拉高 DTR，用于复位单片机；立即返回，不阻塞调用方。"""

        def worker() -> None:
            delay = max(0.0, float(ms) / 1000.0)
            try:
                self.set_dtr(False)
                time.sleep(delay)
            finally:
                self.set_dtr(True)

        threading.Thread(
            target=worker, name="pulse-dtr-%s" % self.port, daemon=True
        ).start()

    def input_waiting(self) -> int:
        """底层接收缓冲中的字节数；串口未打开时返回 0。"""
        ser = self._ser
        if ser is None or not self._open:
            return 0
        try:
            return int(getattr(ser, "in_waiting", 0) or 0)
        except Exception:
            return 0

    # -------------------------------------------------- 统计
    def stats(self) -> dict:
        """返回收发字节/包计数与错误统计快照。"""
        codec_errors = 0
        if self.codec is not None:
            try:
                codec_errors = int(getattr(self.codec, "errors", 0) or 0)
            except Exception:
                codec_errors = 0
        now = time.time()
        if self.connected_at:
            uptime = (self.closed_at or now) - self.connected_at
        else:
            uptime = 0.0
        return {
            "port": self.port,
            "baudrate": self.baudrate,
            "is_open": self._open,
            "rx_bytes": self.rx_bytes,
            "tx_bytes": self.tx_bytes,
            "rx_packets": self.rx_packets,
            "tx_packets": self.tx_packets,
            "errors": self.errors,
            "codec_errors": codec_errors,
            "codec": getattr(self.codec, "name", None),
            "last_error": self.last_error,
            "uptime_s": round(max(0.0, uptime), 3),
            "tx_pending": self._txq.qsize(),
        }

    # -------------------------------------------------- 参数热改
    def reconfigure(self, **kwargs: Any) -> bool:
        """改波特率/校验/数据位等：close -> 改参数 -> open。

        支持 baudrate / bytesize / parity / stopbits / codec / read_chunk。
        串口原本没打开时只改参数，返回 True。
        """
        was_open = self._open
        if was_open:
            self.close("reconfigure")
        codec_changed = "codec" in kwargs
        for key in ("baudrate", "bytesize", "parity", "stopbits", "read_chunk", "codec"):
            if key in kwargs:
                setattr(self, key, kwargs[key])
        if codec_changed and self.codec is not None:
            try:
                self.codec.reset()
            except Exception:
                pass
        if was_open:
            ok = self.open()
            if ok:
                self._log("info", "已切换为 %s @ %d" % (self.port, self.baudrate))
            return ok
        return True


# ---------------------------------------------------------------- 热插拔
class PortWatcher:
    """端口在线监测（轮询）：拔出触发 on_lost，重新插入触发 on_found。"""

    def __init__(
        self,
        device: str,
        on_lost: Optional[Callable[[str], None]] = None,
        on_found: Optional[Callable[[str], None]] = None,
        interval: float = 1.5,
        on_log: Optional[LogCallback] = None,
    ) -> None:
        self.device = str(device)
        self.on_lost = on_lost
        self.on_found = on_found
        self.on_log = on_log or _noop_log
        self.interval = max(0.1, float(interval))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._present: Optional[bool] = None
        self._lock = threading.Lock()

    @property
    def present(self) -> Optional[bool]:
        """最近一次轮询结果；None 表示还没轮询过。"""
        return self._present

    @property
    def running(self) -> bool:
        """监测线程是否在运行。"""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> "PortWatcher":
        """启动监测线程（重复 start 安全）。"""
        with self._lock:
            if self.running:
                return self
            self._stop.clear()
            self._present = port_present(self.device)
            self._thread = threading.Thread(
                target=self._loop, name="PortWatcher-%s" % self.device, daemon=True
            )
            self._thread.start()
        return self

    def stop(self, timeout: float = 2.0) -> None:
        """停止监测线程并等待退出。"""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._thread = None

    def poll_once(self) -> Optional[bool]:
        """立即轮询一次，返回当前是否存在。"""
        self._present = port_present(self.device)
        return self._present

    def _loop(self) -> None:
        """轮询循环：状态变化时各触发一次回调。"""
        while not self._stop.wait(self.interval):
            try:
                now_present = port_present(self.device)
            except Exception:
                continue
            previous = self._present
            if previous is None:
                self._present = now_present
                continue
            if previous and not now_present:
                self._present = False
                self._fire(self.on_lost, "lost")
            elif not previous and now_present:
                self._present = True
                self._fire(self.on_found, "found")

    def _fire(self, callback: Optional[Callable[[str], None]], kind: str) -> None:
        """安全触发一次回调，异常只记日志。"""
        word = "已拔出" if kind == "lost" else "已插入"
        try:
            self.on_log("info", "端口 %s %s" % (self.device, word))
        except Exception:
            pass
        if callback is None:
            return
        try:
            callback(self.device)
        except Exception as exc:
            try:
                self.on_log("error", "端口监测回调异常: %s" % (exc,))
            except Exception:
                pass


def watch_port_presence(
    device: str,
    interval: float = 1.5,
    on_lost: Optional[Callable[[str], None]] = None,
    on_found: Optional[Callable[[str], None]] = None,
    on_log: Optional[LogCallback] = None,
) -> threading.Thread:
    """便捷函数：启动端口在线监测线程，直接返回该线程对象。

    需要能 stop 的监测请改用 PortWatcher。线程一直运行到进程结束。
    """
    watcher = PortWatcher(
        device, on_lost=on_lost, on_found=on_found, interval=interval, on_log=on_log
    )
    thread = threading.Thread(
        target=watcher._loop, name="watch_port_presence-%s" % device, daemon=True
    )
    thread.start()
    return thread
