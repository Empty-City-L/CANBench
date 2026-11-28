"""CAN 报文统计：按 ID 聚合周期、抖动与数据变化，用于协议特征分析。

用途：判断某个 ID 是周期帧还是事件帧、周期是否稳定（抖动）、
哪些数据字节在变（哪几路信号在动），是逆向未知协议时最直接的入口。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple


@dataclass
class IdStat:
    can_id: int
    extended: bool
    kind: str
    count: int = 0
    first_ts: float = 0.0
    last_ts: float = 0.0
    periods: Deque[float] = field(default_factory=lambda: deque(maxlen=64))
    dlc: int = 0
    last_data: bytes = b""
    change_mask: int = 0        # 每一位表示该字节相对上一帧是否变化过
    bytes_seen: int = 0

    # ---- 派生量 ----
    @property
    def avg_period_ms(self) -> float:
        if not self.periods:
            return 0.0
        return sum(self.periods) / len(self.periods) * 1000.0

    @property
    def min_period_ms(self) -> float:
        return min(self.periods) * 1000.0 if self.periods else 0.0

    @property
    def max_period_ms(self) -> float:
        return max(self.periods) * 1000.0 if self.periods else 0.0

    @property
    def jitter_ms(self) -> float:
        if len(self.periods) < 2:
            return 0.0
        avg = self.avg_period_ms
        return max(abs(p * 1000.0 - avg) for p in self.periods)

    @property
    def rate_hz(self) -> float:
        span = self.last_ts - self.first_ts
        if span <= 0 or self.count < 2:
            return 0.0
        return (self.count - 1) / span

    def nature(self) -> str:
        """按周期稳定性给出帧性质判断。"""
        if self.count < 3:
            return "稀疏"
        avg = self.avg_period_ms
        if avg <= 0:
            return "突发"
        if self.jitter_ms <= max(1.0, avg * 0.05):
            return "周期帧"
        if self.jitter_ms <= avg * 0.5:
            return "准周期"
        return "事件帧"

    def changing_bytes(self) -> str:
        if not self.bytes_seen:
            return "—"
        marks = [str(i) for i in range(8) if self.change_mask >> i & 1]
        return ",".join(marks) if marks else "全静止"

    def id_text(self) -> str:
        return f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"


class CanStatistics:
    """累积统计，供表格展示。容量按 ID 数量自增，不做上限（CAN 最多 2048/536M 个 ID，实际远小于此）。"""

    def __init__(self) -> None:
        self._stats: Dict[Tuple[int, bool], IdStat] = {}
        self.total = 0

    def reset(self) -> None:
        self._stats.clear()
        self.total = 0

    def add(self, frame) -> None:
        key = (frame.can_id, frame.extended)
        st = self._stats.get(key)
        if st is None:
            st = IdStat(frame.can_id, frame.extended, frame.kind(), first_ts=frame.ts)
            self._stats[key] = st
        elif st.last_ts:
            st.periods.append(max(0.0, frame.ts - st.last_ts))
        st.count += 1
        st.last_ts = frame.ts
        st.dlc = frame.dlc
        data = bytes(frame.data)
        if st.last_data:
            for i in range(min(len(data), len(st.last_data))):
                if data[i] != st.last_data[i]:
                    st.change_mask |= 1 << i
        if data:
            st.bytes_seen = max(st.bytes_seen, len(data))
        st.last_data = data
        self.total += 1

    def rows(self) -> List[IdStat]:
        return sorted(self._stats.values(), key=lambda s: s.count, reverse=True)

    def __len__(self) -> int:
        return len(self._stats)
