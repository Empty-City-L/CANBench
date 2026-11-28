"""CAN 2.0 位定时计算与总线负载统计（纯逻辑模块，无 UI 依赖）。

本模块只依赖标准库，供上位机在"位定时参数枚举 / 总线负载显示"处调用：
- BitTiming：一组位定时参数及其派生量（tq、总 tq 数、波特率、采样点）
- solve_timing / timing_candidates：按目标波特率枚举 BRP/TSeg1/TSeg2，给出误差最小解与候选列表
- timing_error_ppm：实际波特率相对目标的误差（ppm）
- frame_bits：单帧总线占用位数估算（含帧间隔与最坏情况填充位）
- BusLoadMeter：滑动窗口帧率 / 总线负载统计
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

__all__ = [
    "BitTiming",
    "solve_timing",
    "timing_candidates",
    "timing_error_ppm",
    "frame_bits",
    "BusLoadMeter",
]

# 位定时参数合法范围（与常见 CAN 控制器寄存器一致）
_BRP_MIN, _BRP_MAX = 1, 1024
_TSEG1_MIN, _TSEG1_MAX = 1, 16
_TSEG2_MIN, _TSEG2_MAX = 1, 8
_SJW_MIN, _SJW_MAX = 1, 4

# solve_timing 接受的相对误差上限；超出认为"该时钟无法得到有效解"
_MAX_REL_ERROR = 0.05

# 最坏情况填充位估算系数：CAN 位填充每 5 个同极性位插入 1 位，
# 理论最坏约 +25%，工程上取 1.15 作为常见帧型的保守估算。
_STUFF_FACTOR = 0.15

# rate_hz 使用的长窗口长度（秒）
_LONG_WINDOW_S = 5.0


@dataclass(frozen=True)
class BitTiming:
    """一组 CAN 位定时参数。"""

    clock_hz: int          # CAN 控制器时钟，如 48_000_000
    prescaler: int         # BRP，1..1024
    tseg1: int             # 单位 tq，1..16
    tseg2: int             # 单位 tq，1..8
    sjw: int               # 1..4

    def __post_init__(self) -> None:
        if self.clock_hz <= 0:
            raise ValueError("clock_hz 必须为正")
        if not _BRP_MIN <= self.prescaler <= _BRP_MAX:
            raise ValueError("prescaler 超出 1..1024")
        if not _TSEG1_MIN <= self.tseg1 <= _TSEG1_MAX:
            raise ValueError("tseg1 超出 1..16")
        if not _TSEG2_MIN <= self.tseg2 <= _TSEG2_MAX:
            raise ValueError("tseg2 超出 1..8")
        if not _SJW_MIN <= self.sjw <= _SJW_MAX:
            raise ValueError("sjw 超出 1..4")

    @property
    def tq_ns(self) -> float:
        """一个时间份额的长度（纳秒）。"""
        return 1000.0 * 1000.0 * 1000.0 / (self.clock_hz / self.prescaler)

    @property
    def total_tq(self) -> int:
        """一个位时间包含的 tq 数（SyncSeg 固定 1 tq）。"""
        return 1 + self.tseg1 + self.tseg2

    @property
    def bitrate(self) -> float:
        """实际波特率（bit/s）。"""
        return self.clock_hz / (self.prescaler * self.total_tq)

    @property
    def sample_point(self) -> float:
        """采样点位置（0..1）。"""
        return (1 + self.tseg1) / self.total_tq

    def to_dict(self) -> dict:
        """转为可序列化字典（浮点量保留 6 位小数）。"""
        return {
            "clock_hz": self.clock_hz,
            "prescaler": self.prescaler,
            "tseg1": self.tseg1,
            "tseg2": self.tseg2,
            "sjw": self.sjw,
            "total_tq": self.total_tq,
            "bitrate": round(self.bitrate, 6),
            "sample_point": round(self.sample_point, 6),
            "tq_ns": round(self.tq_ns, 6),
        }

    @staticmethod
    def from_dict(d: dict) -> "BitTiming":
        """从 to_dict() 的结果还原（忽略派生字段）。"""
        try:
            return BitTiming(
                clock_hz=int(d["clock_hz"]),
                prescaler=int(d["prescaler"]),
                tseg1=int(d["tseg1"]),
                tseg2=int(d["tseg2"]),
                sjw=int(d.get("sjw", 1)),
            )
        except KeyError as exc:
            raise ValueError(f"缺少字段: {exc}") from exc


def timing_error_ppm(t: BitTiming, target_bitrate: float) -> float:
    """实际波特率相对目标波特率的误差，单位 ppm（正数表示偏快）。"""
    if target_bitrate <= 0:
        raise ValueError("target_bitrate 必须为正")
    return (t.bitrate - target_bitrate) / target_bitrate * 1.0e6


def _iter_timings(clock_hz: int, max_prescaler: int):
    """枚举全部合法 BRP/TSeg1/TSeg2 组合；SJW 取 min(4, TSeg2)。"""
    for brp in range(_BRP_MIN, max_prescaler + 1):
        for tseg1 in range(_TSEG1_MIN, _TSEG1_MAX + 1):
            for tseg2 in range(_TSEG2_MIN, _TSEG2_MAX + 1):
                yield BitTiming(
                    clock_hz=clock_hz,
                    prescaler=brp,
                    tseg1=tseg1,
                    tseg2=tseg2,
                    sjw=min(_SJW_MAX, tseg2),
                )


def solve_timing(clock_hz: int,
                 target_bitrate: float,
                 sample_point: float = 0.875,
                 max_prescaler: int = 1024) -> BitTiming:
    """枚举所有合法 BRP/TSeg1/TSeg2，返回误差最小者。

    排序键为 (相对波特率误差, 采样点偏差, BRP)，即先保证波特率，再靠近
    期望采样点，最后优先较小的分频值（SJW 容错更大）。无解时抛 ValueError。
    """
    if clock_hz <= 0:
        raise ValueError("clock_hz 必须为正")
    if target_bitrate <= 0:
        raise ValueError("target_bitrate 必须为正")
    if not 0.0 < sample_point < 1.0:
        raise ValueError("sample_point 必须位于 (0, 1)")
    if max_prescaler < _BRP_MIN:
        raise ValueError("max_prescaler 必须 >= 1")

    best: BitTiming | None = None
    best_key: tuple[float, float, int] | None = None
    for cand in _iter_timings(clock_hz, max_prescaler):
        rel_err = abs(cand.bitrate - target_bitrate) / target_bitrate
        if rel_err > _MAX_REL_ERROR:
            continue
        key = (rel_err, abs(cand.sample_point - sample_point), cand.prescaler)
        if best_key is None or key < best_key:
            best_key = key
            best = cand
    if best is None:
        raise ValueError(
            f"clock_hz={clock_hz} 无法得到 {target_bitrate:.0f} bit/s 附近的合法位定时"
        )
    return best


def timing_candidates(clock_hz: int,
                      target_bitrate: float,
                      sample_point: float = 0.875,
                      limit: int = 12) -> list[BitTiming]:
    """按 |bitrate-target| 再按 |sp-sample_point| 排序返回若干候选，供 UI 列表展示。

    相同 (波特率, 采样点) 的重复组合只保留 BRP 最小的一组。
    """
    if clock_hz <= 0:
        raise ValueError("clock_hz 必须为正")
    if target_bitrate <= 0:
        raise ValueError("target_bitrate 必须为正")
    if limit <= 0:
        return []

    rows: list[tuple[tuple[float, float, int], BitTiming]] = []
    for cand in _iter_timings(clock_hz, _BRP_MAX):
        rel_err = abs(cand.bitrate - target_bitrate) / target_bitrate
        if rel_err > _MAX_REL_ERROR:
            continue
        rows.append(((rel_err, abs(cand.sample_point - sample_point), cand.prescaler), cand))
    rows.sort(key=lambda item: item[0])

    out: list[BitTiming] = []
    seen: set[tuple[int, int, int]] = set()
    for _, cand in rows:
        sig = (round(cand.bitrate), cand.tseg1, cand.tseg2)
        if sig in seen:
            continue
        seen.add(sig)
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def frame_bits(dlc: int, extended: bool, rtr: bool = False) -> int:
    """单帧在总线上占用的位数（含 3 bit 帧间隔与最坏情况填充位估算）。

    固定开销取标准值（已含 3 bit 帧间隔与 EOF/ACK 等全部位）：
        标准帧 47 bit（SOF..CRC..ACK..EOF 44 + 帧间隔 3）
        扩展帧 67 bit（多出 18 bit 仲裁/IDE/r0/r1 与扩展 ID）
    数据域：每字节 8 bit，dlc 截断到 0..8；远程帧无数据域。
    填充位：CAN 位填充最坏约 +25%，工程上按 1.15 系数估算，
        即 stuff = ceil(base * 0.15)，返回 base + stuff（向上取整）。
    """
    if dlc < 0:
        dlc = 0
    if dlc > 8:
        dlc = 8
    base = 67 if extended else 47
    if not rtr:
        base += 8 * dlc
    stuff = math.ceil(base * _STUFF_FACTOR)
    return base + stuff


@dataclass
class BusLoadMeter:
    """滑动窗口总线负载统计。

    add() 传入 time.monotonic() 时间戳与帧参数；rate_hz() 用 5 秒长窗口，
    load_percent() 用 window_s 窗口按实际位数/时长计算。
    窗口尚未填满时按已覆盖时长归一，避免启动阶段读数偏低。
    """

    bitrate_bps: float = 500_000.0
    window_s: float = 1.0
    _events: deque = field(default_factory=deque, init=False, repr=False)
    _frames: int = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.bitrate_bps <= 0:
            raise ValueError("bitrate_bps 必须为正")
        if self.window_s <= 0:
            raise ValueError("window_s 必须为正")

    def reset(self) -> None:
        """清空统计窗口。"""
        self._events.clear()
        self._frames = 0

    def add(self, dlc: int, extended: bool, rtr: bool, t: float) -> None:
        """记录一帧；t 为 time.monotonic() 时间戳（秒）。"""
        bits = frame_bits(dlc, extended, rtr)
        ts = float(t)
        self._events.append((ts, bits))
        self._frames += 1
        horizon = max(_LONG_WINDOW_S, self.window_s)
        cutoff = ts - horizon
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def _now(self) -> float | None:
        return self._events[-1][0] if self._events else None

    def _window_bits(self, span_s: float) -> int:
        now = self._now()
        if now is None:
            return 0
        cutoff = now - span_s
        return sum(bits for ts, bits in self._events if ts >= cutoff)

    def rate_hz(self) -> float:
        """5 秒长窗口的平均帧率（Hz）。"""
        now = self._now()
        if now is None:
            return 0.0
        span = now - self._events[0][0]
        if span <= 0.0:
            return 0.0
        denom = min(_LONG_WINDOW_S, span)
        if denom <= 0.0:
            return 0.0
        return len(self._events) / denom

    def load_percent(self) -> float:
        """总线负载百分比（0..100），按窗口内实际位数 / (时长 * 波特率)。"""
        now = self._now()
        if now is None:
            return 0.0
        bits = self._window_bits(self.window_s)
        span = now - self._events[0][0]
        denom = self.window_s if span <= 0.0 else min(self.window_s, span)
        return bits / (denom * self.bitrate_bps) * 100.0

    def snapshot(self) -> dict:
        """当前统计快照：{"fps":..., "load":..., "bits":...}。"""
        return {
            "fps": round(self.rate_hz(), 3),
            "load": round(self.load_percent(), 3),
            "bits": self._window_bits(self.window_s),
        }
