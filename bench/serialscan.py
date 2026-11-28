"""串口识别：单口试探、整机扫描、ECAN-S01 AT 探测。

识别规则（高 -> 低）
    @CAN / !PING        C3CAN 分析台（ESP32-C3 + MCP2515），典型 921600
    VER= / AT MODE      ECAN-S01 AT 模式
    V1.0 这类版本号      slcan
    OK / ERROR          AT 设备
    低可打印率           可能为二进制协议
    无字节              无响应

两个工程要点
1) 打开串口可能阻塞：Windows 上蓝牙串口、被占用的口、半掉线的 USB 转串口
   都可能让 Serial() 卡住十几秒。这里统一用「带截止时间的打开」：
   实际 open 放到子线程，超时就放弃并让子线程自己把句柄关掉。
2) 扫描必须是可中断的：stop_event 一旦置位，逐波特率之间立即收工。
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # 与 link.py 一致的软导入
    import serial
    _SERIAL_AVAILABLE = True
    _SERIAL_IMPORT_ERROR = ""
except Exception as _exc:  # pragma: no cover
    serial = None  # type: ignore[assignment]
    _SERIAL_AVAILABLE = False
    _SERIAL_IMPORT_ERROR = str(_exc)

from .link import PortInfo, list_ports

__all__ = [
    "ScanResult",
    "identify_port",
    "scan_all",
    "probe_ecan_at",
    "probe_slcan",
    "skip_reason",
    "BAUD_QUICK",
    "BAUD_FULL",
]

#: quick 扫描用的 3 个常用波特率（C3CAN 921600，ECAN-S01/AT 多为 115200）
BAUD_QUICK: List[int] = [921600, 115200, 9600]

#: 完整扫描覆盖的波特率
BAUD_FULL: List[int] = [
    1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200,
    230400, 460800, 921600, 1000000, 1500000, 2000000,
]

#: 关键字 -> (分数, 判定)，按优先级从高到低
_KEYWORD_RULES: List[Tuple[Tuple[str, ...], float, str]] = [
    (("!PING",), 0.98, "C3CAN 分析台 (ESP32-C3 @CAN)"),
    (("@CAN",), 0.95, "C3CAN 分析台 (ESP32-C3 @CAN)"),
    (("VER=",), 0.85, "ECAN-S01 AT 模式"),
    (("AT MODE", "AT+MODE"), 0.80, "ECAN-S01 AT 模式"),
    (("AT+VER", "AT+UART", "AT+CAN"), 0.78, "ECAN-S01 AT 模式"),
    (("OK",), 0.45, "AT 设备"),
    (("ERROR",), 0.40, "AT 设备"),
]

_SLCAN_VER = re.compile(r"V([0-9])[.]([0-9])")

#: 单个端口的打开时限（秒）；超过就认为它在阻塞，直接跳过
OPEN_TIMEOUT = 1.5


@dataclass
class ScanResult:
    """单个端口的识别结果。"""

    port: str
    baud: int
    score: float
    verdict: str
    sample: str
    elapsed: float = 0.0

    def as_dict(self) -> dict:
        return {
            "port": self.port,
            "baud": self.baud,
            "score": round(self.score, 3),
            "verdict": self.verdict,
            "sample": self.sample,
            "elapsed": round(self.elapsed, 2),
        }

    def __str__(self) -> str:
        return "%-8s %7d %5.2f  %s" % (self.port, self.baud, self.score, self.verdict)


# ---------------------------------------------------------------- 跳过规则
def skip_reason(info: PortInfo) -> Optional[str]:
    """不该去试探的端口，返回原因；能试的返回 None。

    - 蓝牙串口（BTHENUM）：open() 经常阻塞十几秒，且与本工程用途无关
    - 明显不是设备的空名
    """
    device = (getattr(info, "device", "") or "").strip()
    if not device:
        return "端口名为空"
    hwid = (getattr(info, "hwid", "") or "").upper()
    desc = (getattr(info, "description", "") or "").upper()
    if "BTHENUM" in hwid or "蓝牙" in desc or "BLUETOOTH" in desc:
        return "蓝牙串口，跳过"
    return None


# ---------------------------------------------------------------- 带时限打开
def _open_guarded(port: str, baud: int, read_timeout: float = 0.15,
                  open_timeout: float = OPEN_TIMEOUT):
    """在子线程里打开串口，超过 open_timeout 就放弃。

    返回 Serial 对象；打不开或超时返回 (None, 原因)。超时后被放弃的句柄
    由子线程自己关闭，不会泄漏。
    """
    if not _SERIAL_AVAILABLE:
        return None, "pyserial 不可用: %s" % _SERIAL_IMPORT_ERROR
    state: Dict[str, object] = {}
    lock = threading.Lock()

    def worker() -> None:
        try:
            handle = serial.Serial(
                port=port, baudrate=int(baud), bytesize=8, parity="N",
                stopbits=1, timeout=read_timeout, write_timeout=0.5,
                rtscts=False, dsrdtr=False,
            )
        except Exception as exc:  # noqa: BLE001
            with lock:
                state["err"] = exc
            return
        with lock:
            if state.get("abandoned"):
                try:
                    handle.close()
                except Exception:
                    pass
                return
            state["ser"] = handle

    thread = threading.Thread(target=worker, name="scan-open-%s" % port, daemon=True)
    thread.start()
    thread.join(open_timeout)
    if thread.is_alive():
        with lock:
            state["abandoned"] = True
            handle = state.get("ser")
        if handle is not None:
            try:
                handle.close()  # type: ignore[union-attr]
            except Exception:
                pass
        return None, "打开超时（端口可能被占用或是蓝牙串口）"
    with lock:
        if "ser" in state:
            return state["ser"], ""
        return None, "打开失败: %s" % (state.get("err"),)


def _read_for(ser, seconds: float, cap: int = 2048,
              stop_event: Optional[threading.Event] = None) -> bytes:
    """在给定时间窗内尽量读完串口数据，最多 cap 字节。"""
    buf = bytearray()
    deadline = time.monotonic() + max(0.0, seconds)
    while len(buf) < cap:
        if stop_event is not None and stop_event.is_set():
            break
        if deadline - time.monotonic() <= 0:
            break
        try:
            waiting = int(getattr(ser, "in_waiting", 0) or 0)
        except Exception:
            waiting = 0
        try:
            chunk = ser.read(min(max(1, waiting), cap - len(buf)))
        except Exception:
            break
        if chunk:
            buf += chunk
        else:
            time.sleep(0.01)
    return bytes(buf)


def _write(ser, data: bytes) -> bool:
    try:
        ser.write(data)
        flush = getattr(ser, "flush", None)
        if callable(flush):
            flush()
        return True
    except Exception:
        return False


def _printable_ratio(data: bytes) -> float:
    if not data:
        return 0.0
    good = 0
    for byte in data:
        if 32 <= byte < 127 or byte in (9, 10, 13):
            good += 1
    return good / float(len(data))


def _sample_text(data: bytes, limit: int = 120) -> str:
    if not data:
        return ""
    if _printable_ratio(data) >= 0.75:
        text = data.decode("utf-8", "replace")
        text = "".join(ch if (ch.isprintable() or ch in "\r\n\t") else "." for ch in text)
        text = text.replace("\r", "\\r").replace("\n", "\\n")
        return text.strip()[:limit]
    return " ".join("%02X" % b for b in data[: max(1, limit // 3)])[:limit]


def _classify(data: bytes, baud: int) -> Tuple[float, str]:
    if not data:
        return 0.0, "无响应"
    text = data.decode("utf-8", "replace")
    upper = text.upper()
    for keys, score, verdict in _KEYWORD_RULES:
        for key in keys:
            if key.upper() in upper:
                return score, verdict
    if _SLCAN_VER.search(text):
        return 0.70, "slcan"
    if _printable_ratio(data) >= 0.75:
        return 0.30, "AT 设备"
    return 0.35, "可能为二进制协议"


# ---------------------------------------------------------------- 单口识别
def identify_port(port: str, bauds: Optional[Sequence[int]] = None,
                  timeout: float = 0.16,
                  stop_event: Optional[threading.Event] = None,
                  on_try: Optional[Callable[[str, int], None]] = None,
                  open_timeout: float = OPEN_TIMEOUT) -> ScanResult:
    """在若干波特率上试探单个端口，返回得分最高的结果。

    每个波特率最多约 0.3+0.2+0.2 秒；打不开或超时的端口立即计入「无响应」。
    """
    trials = list(bauds) if bauds else list(BAUD_QUICK)
    best = ScanResult(port=port, baud=trials[0], score=0.0, verdict="无响应", sample="")
    started = time.monotonic()
    for baud in trials:
        if stop_event is not None and stop_event.is_set():
            break
        if on_try is not None:
            on_try(port, baud)
        ser = None
        data = b""
        try:
            ser, err = _open_guarded(port, baud, read_timeout=0.12,
                                     open_timeout=open_timeout)
            if ser is None:
                # 打不开也要把原因带出来：被占用 / 蓝牙 / 超时 与"没信号"是两回事
                verdict = "无法打开：%s" % (err.split("（")[0] or "未知原因")
                if best.verdict == "无响应":
                    best = ScanResult(port, baud, 0.0, verdict, "",
                                      time.monotonic() - started)
                continue
            time.sleep(0.02)
            # 一段被动监听 + 两个触发命令；每段都不长，保证整机扫描几十秒内结束
            data = _read_for(ser, timeout, stop_event=stop_event)
            if not data:
                _write(ser, b"\r")
                data = _read_for(ser, timeout, stop_event=stop_event)
            if not data:
                _write(ser, b"V\r")
                data = _read_for(ser, timeout, stop_event=stop_event)
        except Exception:  # noqa: BLE001
            data = b""
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass
        score, verdict = _classify(data, baud)
        if verdict.startswith("C3CAN") and baud == 921600:
            score = min(1.0, score + 0.01)
        if score > best.score:
            best = ScanResult(port, baud, score, verdict, _sample_text(data),
                              time.monotonic() - started)
        if score >= 0.9:
            break
    best.elapsed = time.monotonic() - started
    return best


def _rank_key(row: "ScanResult") -> Tuple[int, float, str]:
    """排序键：真实应答 > 有响应无特征 > 无响应 > 跳过/打不开。"""
    verdict = row.verdict
    if verdict.startswith("蓝牙") or verdict.startswith("正在使用"):
        tier = 9
    elif verdict.startswith("无法打开"):
        tier = 5
    elif verdict == "无响应":
        tier = 3
    elif verdict.startswith("可能为二进制"):
        tier = 4
    else:
        tier = 0
    return (tier, -row.score, row.port)


def scan_all(quick: bool = True,
             ports: Optional[Iterable[PortInfo]] = None,
             stop_event: Optional[threading.Event] = None,
             on_try: Optional[Callable[[str, int], None]] = None,
             on_result: Optional[Callable[[ScanResult], None]] = None,
             on_port: Optional[Callable[[str, int, int], None]] = None,
             skip_busy: Iterable[str] = (),
             open_timeout: float = OPEN_TIMEOUT) -> List[ScanResult]:
    """逐个端口识别。

    quick=True 只试 3 个常用波特率。skip_busy 里的端口（本程序正在使用）直接跳过。
    通过 on_try / on_result 可以把进度实时抛给界面。
    """
    bauds = list(BAUD_QUICK) if quick else list(BAUD_FULL)
    infos = list(ports) if ports is not None else list_ports()
    busy = {str(p).upper() for p in skip_busy}
    results: List[ScanResult] = []
    lock = threading.Lock()
    total = len(infos)

    # 先分流：能试的排队，不能试的直接给结论
    todo: List[PortInfo] = []
    for index, info in enumerate(infos, start=1):
        reason = skip_reason(info)
        if reason is None and info.device.upper() in busy:
            reason = "正在使用，跳过"
        if reason:
            row = ScanResult(info.device, bauds[0], 0.0, reason, "")
            results.append(row)
            if on_result is not None:
                on_result(row)
        else:
            todo.append(info)

    # 端口彼此独立，4 路并发：整机扫描从「端口数 × 2.6 s」降到 3 s 左右
    workers = max(1, min(4, len(todo)))
    done = [0]

    def probe(info: PortInfo) -> None:
        if stop_event is not None and stop_event.is_set():
            return
        with lock:
            done[0] += 1
            index = done[0]
        if on_port is not None:
            on_port(info.device, index, len(todo))
        try:
            row = identify_port(info.device, bauds=bauds, stop_event=stop_event,
                                on_try=on_try, open_timeout=open_timeout)
        except Exception:  # noqa: BLE001
            row = ScanResult(info.device, bauds[0], 0.0, "识别异常", "")
        with lock:
            results.append(row)
        if on_result is not None:
            on_result(row)

    if todo:
        with ThreadPoolExecutor(max_workers=workers,
                                thread_name_prefix="scan") as pool:
            list(pool.map(probe, todo))
    # 排序：真实得分高者优先；跳过/无法打开的排到最后，避免它们占住"最佳匹配"
    results.sort(key=_rank_key)
    return results


# ---------------------------------------------------------------- 专项探测
_ECAN_CMDS: List[Tuple[str, bytes]] = [
    ("ver", b"AT+VER?\r\n"),
    ("mode", b"AT+MODE?\r\n"),
    ("can", b"AT+CAN?\r\n"),
    ("uart", b"AT+UART?\r\n"),
]


def probe_ecan_at(port: str, baud: int = 115200) -> Dict[str, str]:
    """ECAN-S01 AT 模式探测：+++ 进模式，读四条配置，再 AT+EXAT 退出。"""
    result: Dict[str, str] = {}
    raw = bytearray()
    ser, err = _open_guarded(port, baud, read_timeout=0.2)
    if ser is None:
        result["error"] = err
        result["raw"] = ""
        return result
    try:
        time.sleep(0.05)
        _read_for(ser, 0.1)
        _write(ser, b"+++")
        time.sleep(0.3)
        raw += _read_for(ser, 0.3)
        for key, cmd in _ECAN_CMDS:
            _write(ser, cmd)
            resp = _read_for(ser, 0.35)
            raw += resp
            result[key] = resp.decode("utf-8", "replace").strip()
        _write(ser, b"AT+EXAT\r\n")
        raw += _read_for(ser, 0.2)
    except Exception as exc:  # noqa: BLE001
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        try:
            ser.close()
        except Exception:
            pass
    result["raw"] = raw.decode("utf-8", "replace")
    return result


def probe_slcan(port: str, baud: int = 115200) -> bool:
    """slcan 探测：发 V CR，看是否回 "Vxxxx" 版本号。"""
    ser, _err = _open_guarded(port, baud, read_timeout=0.2)
    if ser is None:
        return False
    try:
        time.sleep(0.05)
        _read_for(ser, 0.08)
        if not _write(ser, b"V\r"):
            return False
        data = _read_for(ser, 0.4)
        if not data:
            return False
        text = data.decode("utf-8", "replace").strip()
        if len(text) >= 2 and text.upper().startswith("V"):
            return True
        return bool(_SLCAN_VER.search(text))
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            ser.close()
        except Exception:
            pass


def _demo() -> None:  # pragma: no cover
    for row in scan_all(quick=True):
        print(row)


if __name__ == "__main__":  # pragma: no cover
    _demo()
