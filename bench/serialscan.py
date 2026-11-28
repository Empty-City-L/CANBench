"""串口与协议自动识别：给上位机「一键识别」按钮用。

识别优先级（高 -> 低）：
  1. 收到 @CAN / !PING 关键字  -> C3CAN 分析台（ESP32-C3 @CAN），典型 921600
  2. 收到 VER= / AT MODE       -> ECAN-S01 AT 模式
  3. 收到 V1.0 / V9.9 版本号   -> slcan
  4. 收到 OK / ERROR           -> AT 设备
  5. 有字节但可打印率低        -> 可能为二进制协议
  6. 完全没有字节              -> 无响应

所有探测都在 finally 里关串口，不会留下占用。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

try:  # 与 link.py 一致的软导入
    import serial
    _SERIAL_AVAILABLE = True
    _SERIAL_IMPORT_ERROR = ""
except Exception as _exc:  # pragma: no cover
    serial = None  # type: ignore[assignment]
    _SERIAL_AVAILABLE = False
    _SERIAL_IMPORT_ERROR = str(_exc)

from .link import list_ports

__all__ = [
    "ScanResult",
    "identify_port",
    "scan_all",
    "probe_ecan_at",
    "probe_slcan",
    "BAUD_QUICK",
    "BAUD_FULL",
]

#: quick 扫描用的 3 个常用波特率（C3CAN 是 921600，ECAN-S01/AT 多为 115200）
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


@dataclass
class ScanResult:
    """单个端口的识别结果。"""

    port: str
    baud: int
    score: float
    verdict: str
    sample: str

    def as_dict(self) -> dict:
        """转成普通字典，方便打印或存 JSON。"""
        return {
            "port": self.port,
            "baud": self.baud,
            "score": round(self.score, 3),
            "verdict": self.verdict,
            "sample": self.sample,
        }

    def __str__(self) -> str:
        return "%-8s %7d %5.2f  %s" % (self.port, self.baud, self.score, self.verdict)


# ---------------------------------------------------------------- 内部工具
def _open(port: str, baud: int, timeout: float = 0.2):
    """打开串口（8N1、无流控），失败抛异常由调用方兜住。"""
    if not _SERIAL_AVAILABLE:
        raise RuntimeError("pyserial 不可用: %s" % _SERIAL_IMPORT_ERROR)
    return serial.Serial(
        port=port,
        baudrate=int(baud),
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=timeout,
        write_timeout=0.5,
        rtscts=False,
        dsrdtr=False,
    )


def _read_for(ser, seconds: float, cap: int = 2048) -> bytes:
    """在给定时间窗内尽量读完串口数据，最多 cap 字节。"""
    buf = bytearray()
    deadline = time.monotonic() + max(0.0, seconds)
    while len(buf) < cap:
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
    """安全写串口，失败返回 False。"""
    try:
        ser.write(data)
        flush = getattr(ser, "flush", None)
        if callable(flush):
            flush()
        return True
    except Exception:
        return False


def _printable_ratio(data: bytes) -> float:
    """可打印字符（含 CR/LF/TAB）占比。"""
    if not data:
        return 0.0
    good = 0
    for byte in data:
        if 32 <= byte < 127 or byte in (9, 10, 13):
            good += 1
    return good / float(len(data))


def _sample_text(data: bytes, limit: int = 120) -> str:
    """生成可读样本：文本直接用，二进制转 HEX，最多 limit 字符。"""
    if not data:
        return ""
    if _printable_ratio(data) >= 0.75:
        text = data.decode("utf-8", "replace")
        text = "".join(ch if (ch.isprintable() or ch in "\r\n\t") else "." for ch in text)
        text = text.replace("\r", "\\r").replace("\n", "\\n")
        return text.strip()[:limit]
    return " ".join("%02X" % b for b in data[: max(1, limit // 3)])[:limit]


def _classify(data: bytes, baud: int) -> Tuple[float, str]:
    """按识别规则给 (score, verdict)。"""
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
def identify_port(port: str, bauds: Optional[List[int]] = None,
                  timeout: float = 0.6) -> ScanResult:
    """在若干波特率上试探单个端口，返回得分最高的识别结果。

    先被动监听，没数据再主动发 CR 和 V 命令触发回应；每轮结束都关串口。
    """
    trials = list(bauds) if bauds else list(BAUD_QUICK)
    best = ScanResult(port=port, baud=trials[0], score=0.0, verdict="无响应", sample="")
    for baud in trials:
        ser = None
        data = b""
        try:
            ser = _open(port, baud, timeout=0.15)
            time.sleep(0.05)
            data = _read_for(ser, timeout * 0.5)
            if not data:
                _write(ser, b"\r")
                data = _read_for(ser, timeout * 0.3)
            if not data:
                _write(ser, b"V\r")
                data = _read_for(ser, timeout * 0.4)
        except Exception:
            data = b""
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass
        score, verdict = _classify(data, baud)
        if verdict.startswith("C3CAN") and baud == 921600:
            score = min(1.0, score + 0.01)   # C3CAN 约定 921600，命中加权
        sample = _sample_text(data)
        if score > best.score:
            best = ScanResult(port=port, baud=baud, score=score, verdict=verdict, sample=sample)
        if score >= 0.9:
            break   # 高置信命中，不必再试其它波特率
    return best


def scan_all(quick: bool = True) -> List[ScanResult]:
    """逐个端口识别；quick=True 只试 3 个常用波特率。结果按得分降序。"""
    bauds = list(BAUD_QUICK) if quick else list(BAUD_FULL)
    results: List[ScanResult] = []
    for info in list_ports():
        try:
            results.append(identify_port(info.device, bauds=bauds))
        except Exception:
            results.append(
                ScanResult(port=info.device, baud=bauds[0], score=0.0,
                           verdict="无响应", sample="")
            )
    results.sort(key=lambda item: item.score, reverse=True)
    return results


# ---------------------------------------------------------------- 专项探测
_ECAN_CMDS: List[Tuple[str, bytes]] = [
    ("ver", b"AT+VER?\r\n"),
    ("mode", b"AT+MODE?\r\n"),
    ("can", b"AT+CAN?\r\n"),
    ("uart", b"AT+UART?\r\n"),
]


def probe_ecan_at(port: str, baud: int = 115200) -> Dict[str, str]:
    """ECAN-S01 AT 模式探测。

    流程：+++ 进 AT 模式 -> AT+VER? / AT+MODE? / AT+CAN? / AT+UART? ->
    最后 AT+EXAT 退出 AT 模式。返回 {命令: 响应文本}，并附带 raw 原始流。
    所有异常都吞掉，串口一定在 finally 关闭。
    """
    result: Dict[str, str] = {}
    ser = None
    raw = bytearray()
    try:
        ser = _open(port, baud, timeout=0.2)
        time.sleep(0.05)
        _read_for(ser, 0.1)   # 清掉上电噪声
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
    except Exception as exc:
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
    result["raw"] = raw.decode("utf-8", "replace")
    return result


def probe_slcan(port: str, baud: int = 115200) -> bool:
    """slcan 探测：发 V CR，看是否回 "Vxxxx" 版本号。"""
    ser = None
    try:
        ser = _open(port, baud, timeout=0.2)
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
    except Exception:
        return False
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass


def _demo() -> None:  # pragma: no cover - 手工运行用
    """命令行入口：python -m bench.serialscan"""
    for row in scan_all(quick=True):
        print(row)


if __name__ == "__main__":  # pragma: no cover
    _demo()
