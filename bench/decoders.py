"""CAN 应用层解码与通用信号（精简 DBC）解码（纯逻辑模块，无 UI 依赖）。

提供三类能力：
- CANopenDecoder：按 11 位 ID 的功能码分段解析 NMT / SYNC / EMCY / TIME /
  PDO / SDO / heartbeat，覆盖 SDO 命令字、EMCY 错误码表、NMT 命令字、心跳状态。
- J1939Decoder：29 位帧拆分为 优先级/EDP/DP/PF/PS/SA 并计算 PGN，覆盖
  EEC1/EEC2/ET1/CCVS1/TCO1/Request/TP.CM/TP.DT/DM1，DM1 解析 DTC 四元组。
- 通用信号：SignalDef + extract_signal/decode_signals 按 DBC 位规则取值，
  DEFAULT_SIGNAL_SETS 提供示例信号组，guess_signals 在无 DBC 时做字节级启发式解读。

全部函数只依赖标准库；不确定的取值一律以十六进制或数值原文呈现，不臆造含义。
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

__all__ = [
    "DecodeField",
    "DecodedMessage",
    "CANopenDecoder",
    "J1939Decoder",
    "SignalDef",
    "extract_signal",
    "decode_signals",
    "DEFAULT_SIGNAL_SETS",
    "guess_signals",
]


# ---------------------------------------------------------------- 通用数据结构

@dataclass
class DecodeField:
    """解码结果中的一个字段。"""

    name: str
    value: str        # 已格式化的值，如 "0x1A" "32.50 mm" "-12"
    unit: str = ""
    note: str = ""


@dataclass
class DecodedMessage:
    """一条完整报文的解码结果。"""

    protocol: str          # "CANopen" / "J1939" / "Signals" / "Raw"
    title: str             # 例如 "SDO upload response  index=0x2000 sub=1"
    fields: list[DecodeField]
    severity: str = "info"  # "info" | "warn" | "error"
    raw: str = ""


def _hex_bytes(data: bytes) -> str:
    """字节序列转 "00 1A 2B" 形式。"""
    return " ".join(f"{b:02X}" for b in data)


def _u16le(lo: int, hi: int) -> int:
    return lo | (hi << 8)


def _u32le(b: bytes) -> int:
    return int.from_bytes(bytes(b), "little")


def _s32le(b: bytes) -> int:
    return int.from_bytes(bytes(b), "little", signed=True)


# ================================================================ CANopen

# EMCY 错误码表：只收录常见条目，未收录时原样给十六进制
_EMCY_CODES: dict[int, str] = {
    0x0000: "错误复位 / 无错误",
    0x1000: "通用错误",
    0x2000: "电流 / 模块错误",
    0x2100: "电流过大",
    0x2200: "电流过小 / 内部电流",
    0x2300: "电流传感器故障",
    0x3000: "电压错误",
    0x3100: "供电电压过高",
    0x3200: "供电电压过低",
    0x3300: "DC/DC 输出异常",
    0x4000: "温度错误",
    0x4100: "温度过高",
    0x4200: "温度过低",
    0x4210: "器件过热（硬件报警）",
    0x5000: "设备硬件错误",
    0x5100: "位置反馈错误",
    0x5200: "编码器通讯错误",
    0x5300: "增量传感器错误",
    0x6000: "设备软件错误",
    0x6100: "软件复位",
    0x6200: "参数存储错误",
    0x6300: "参数校验错误",
    0x7000: "附加模块错误",
    0x8000: "监视错误（通用）",
    0x8100: "通讯错误",
    0x8110: "CAN 过载（缓冲区满）",
    0x8120: "CAN 被动错误",
    0x8130: "心跳 / 生命周期错误",
    0x8140: "总线断线（bus off）",
    0x8150: "RPDO 超时",
    0x8200: "协议错误",
    0x8210: "PDO 长度不匹配",
    0x8220: "PDO 超长",
    0x9000: "外部错误",
    0x9100: "外部电压过低",
    0x9200: "外部电压过高",
}

# SDO abort code（0x80 响应第 4..7 字节）
_SDO_ABORT_CODES: dict[int, str] = {
    0x0503_0000: "存储区数据错误",
    0x0504_0000: "普通错误",
    0x0504_0001: "对象不支持该访问",
    0x0601_0000: "对象不支持该访问",
    0x0602_0000: "对象不存在",
    0x0604_0000: "参数不兼容",
    0x0606_0000: "硬件错误",
    0x0607_0000: "数据类型不匹配 / 长度不匹配",
    0x0609_0000: "子索引不存在",
    0x060A_0000: "对象不存在",
    0x0800_0000: "通用 SDO 错误",
    0x0800_0001: "数据无法写入",
    0x0800_0002: "数据无法读取",
}

# NMT 命令字
_NMT_COMMANDS: dict[int, str] = {
    0x01: "Start Remote Node（启动）",
    0x02: "Stop Remote Node（停止）",
    0x80: "Enter Pre-Operational（进入预操作）",
    0x81: "Reset Node（复位节点）",
    0x82: "Reset Communication（复位通讯）",
}

# NMT 状态机
_NMT_STATES: dict[int, str] = {
    0x00: "Boot-up（启动）",
    0x04: "Stopped（停止）",
    0x05: "Operational（操作态）",
    0x7F: "Pre-Operational（预操作态）",
}


def _sdo_index_sub(data: bytes) -> tuple[int, int]:
    """SDO 报文中的 index / subindex（第 2..4 字节）。"""
    idx = _u16le(data[1], data[2])
    sub = data[3]
    return idx, sub


class CANopenDecoder:
    """按 11 位 ID 的功能码解析 CANopen 报文。

    功能码划分：
        NMT(0x000) SYNC(0x080) EMCY(0x080+node) TIME(0x100)
        TPDO1..4(0x180/0x280/0x380/0x480+node)  RPDO1..4(0x200/0x300/0x400/0x500+node)
        SDO tx(0x580+node)  SDO rx(0x600+node)  NMT error control / heartbeat(0x700+node)
    """

    PROTOCOL = "CANopen"

    def decode(self, can_id: int, data: bytes, extended: bool = False) -> DecodedMessage | None:
        """解析一帧；扩展帧或 ID 超出 11 位时返回 None（不是 CANopen）。"""
        if extended or can_id < 0 or can_id > 0x7FF:
            return None
        data = bytes(data)
        raw = _hex_bytes(data)
        node = can_id & 0x7F
        func = can_id & 0x780

        # NMT：ID 固定 0x000
        if can_id == 0x000:
            return self._decode_nmt(data, raw)

        # SYNC / EMCY 共用 0x080 段，靠 node 是否为 0 区分
        if func == 0x080:
            if node == 0:
                return DecodedMessage(
                    protocol=self.PROTOCOL,
                    title="SYNC",
                    fields=[DecodeField("counter", str(data[0]) if data else "-",
                                        note="0 表示无计数器")],
                    raw=raw,
                )
            return self._decode_emcy(node, data, raw)

        if can_id == 0x100:
            return self._decode_time(data, raw)

        # PDO：0x180/0x280/0x380/0x480 为 TPDO1..4
        if func in (0x180, 0x280, 0x380, 0x480):
            num = {0x180: 1, 0x280: 2, 0x380: 3, 0x480: 4}[func]
            fields = [
                DecodeField("node_id", str(node)),
                DecodeField("payload", f"[{len(data)}] {raw}"),
            ]
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"TPDO{num}  node={node}",
                fields=fields,
                raw=raw,
            )

        # RPDO：0x200/0x300/0x400/0x500 为 RPDO1..4
        if func in (0x200, 0x300, 0x400, 0x500):
            num = {0x200: 1, 0x300: 2, 0x400: 3, 0x500: 4}[func]
            fields = [
                DecodeField("node_id", str(node)),
                DecodeField("payload", f"[{len(data)}] {raw}"),
            ]
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"RPDO{num}  node={node}",
                fields=fields,
                raw=raw,
            )

        if func == 0x580:
            return self._decode_sdo(node, data, raw, response=True)
        if func == 0x600:
            return self._decode_sdo(node, data, raw, response=False)

        if func == 0x700:
            return self._decode_heartbeat(node, data, raw)

        return DecodedMessage(
            protocol=self.PROTOCOL,
            title=f"未识别功能码  0x{can_id:03X}",
            fields=[DecodeField("id", f"0x{can_id:03X}"), DecodeField("data", raw)],
            raw=raw,
        )

    # ---- 各功能码实现 ----

    def _decode_nmt(self, data: bytes, raw: str) -> DecodedMessage:
        if not data:
            return DecodedMessage(self.PROTOCOL, "NMT（空报文）",
                                  [DecodeField("data", raw, note="缺少命令字")],
                                  severity="warn", raw=raw)
        cmd = data[0]
        target = data[1] if len(data) > 1 else 0
        cmd_txt = _NMT_COMMANDS.get(cmd, f"未定义命令 0x{cmd:02X}")
        target_txt = "all nodes（广播）" if target == 0 else str(target)
        return DecodedMessage(
            protocol=self.PROTOCOL,
            title=f"NMT {cmd_txt}",
            fields=[
                DecodeField("command", f"0x{cmd:02X}", note=cmd_txt),
                DecodeField("node", target_txt),
            ],
            raw=raw,
        )

    def _decode_emcy(self, node: int, data: bytes, raw: str) -> DecodedMessage:
        if len(data) < 3:
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"EMCY  node={node}（长度不足）",
                fields=[DecodeField("data", raw)],
                severity="error",
                raw=raw,
            )
        code = _u16le(data[0], data[1])
        err_reg = data[2]
        desc = _EMCY_CODES.get(code, "未收录错误码")
        fields = [
            DecodeField("node_id", str(node)),
            DecodeField("error_code", f"0x{code:04X}", note=desc),
            DecodeField("error_register", f"0x{err_reg:02X}"),
        ]
        if len(data) > 3:
            fields.append(DecodeField("manufacturer", _hex_bytes(data[3:]),
                                      note="厂商自定义附加数据"))
        return DecodedMessage(
            protocol=self.PROTOCOL,
            title=f"EMCY  node={node}  code=0x{code:04X} {desc}",
            fields=fields,
            severity="error" if code != 0x0000 else "warn",
            raw=raw,
        )

    def _decode_time(self, data: bytes, raw: str) -> DecodedMessage:
        if len(data) < 6:
            return DecodedMessage(self.PROTOCOL, "TIME（长度不足）",
                                  [DecodeField("data", raw)], severity="warn", raw=raw)
        ms = _u32le(data[0:4])
        days = _u16le(data[4], data[5])
        total_s = ms / 1000.0
        return DecodedMessage(
            protocol=self.PROTOCOL,
            title="TIME 时间戳",
            fields=[
                DecodeField("ms_of_day", f"{ms} ms", note=f"{total_s:.3f} s 当日毫秒"),
                DecodeField("days", str(days), note="自 1984-01-01 起的天数"),
                DecodeField("clock", f"{int(total_s // 3600):02d}:"
                                      f"{int(total_s % 3600 // 60):02d}:"
                                      f"{int(total_s % 60):02d}.{ms % 1000:03d}"),
            ],
            raw=raw,
        )

    def _decode_sdo(self, node: int, data: bytes, raw: str, response: bool) -> DecodedMessage:
        direction = "tx（从站→主站）" if response else "rx（主站→从站）"
        if not data:
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO {direction}  node={node}（空报文）",
                fields=[DecodeField("data", raw)],
                severity="warn",
                raw=raw,
            )
        cmd = data[0]
        severity = "info"

        # 中止
        if cmd == 0x80:
            idx = sub = None
            if len(data) >= 8:
                idx, sub = _sdo_index_sub(data)
            abort = _s32le(data[4:8]) if len(data) >= 8 else None
            fields = [DecodeField("node_id", str(node))]
            if idx is not None:
                fields.append(DecodeField("index", f"0x{idx:04X}"))
                fields.append(DecodeField("sub", str(sub)))
            if abort is not None:
                code = abort & 0xFFFF_FFFF
                fields.append(DecodeField(
                    "abort_code", f"0x{code:08X}",
                    note=_SDO_ABORT_CODES.get(code, "未收录中止码"),
                ))
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO abort  node={node}"
                      + (f"  index=0x{idx:04X} sub={sub}" if idx is not None else ""),
                fields=fields,
                severity="error",
                raw=raw,
            )

        # 上传请求
        if cmd == 0x40:
            idx, sub = _sdo_index_sub(data) if len(data) >= 4 else (0, 0)
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO upload request  index=0x{idx:04X} sub={sub}",
                fields=[
                    DecodeField("node_id", str(node)),
                    DecodeField("index", f"0x{idx:04X}"),
                    DecodeField("sub", str(sub)),
                ],
                raw=raw,
            )

        # 加速下载（写对象）：0x2F/0x2B/0x27/0x23 = 4-n 字节
        if cmd in (0x2F, 0x2B, 0x27, 0x23):
            if len(data) < 4:
                return DecodedMessage(self.PROTOCOL, f"SDO download  node={node}（长度不足）",
                                      [DecodeField("data", raw)], severity="warn", raw=raw)
            idx, sub = _sdo_index_sub(data)
            size = 4 - ((cmd >> 2) & 0x03)
            payload = data[4:4 + size]
            val = int.from_bytes(payload, "little")
            value = f"0x{val:0{max(2, size * 2)}X}" if payload else "-"
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO download  index=0x{idx:04X} sub={sub}  ({size} 字节)",
                fields=[
                    DecodeField("node_id", str(node)),
                    DecodeField("index", f"0x{idx:04X}"),
                    DecodeField("sub", str(sub)),
                    DecodeField("size", f"{size} byte"),
                    DecodeField("value", value),
                ],
                raw=raw,
            )

        # 加速上传应答（读对象）
        if cmd in (0x4F, 0x4B, 0x47, 0x43):
            if len(data) < 4:
                return DecodedMessage(self.PROTOCOL, f"SDO upload response  node={node}（长度不足）",
                                      [DecodeField("data", raw)], severity="warn", raw=raw)
            idx, sub = _sdo_index_sub(data)
            size = 4 - ((cmd >> 2) & 0x03)
            payload = data[4:4 + size]
            val = int.from_bytes(payload, "little")
            value = f"0x{val:0{max(2, size * 2)}X}" if payload else "-"
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO upload response  index=0x{idx:04X} sub={sub}  ({size} 字节)",
                fields=[
                    DecodeField("node_id", str(node)),
                    DecodeField("index", f"0x{idx:04X}"),
                    DecodeField("sub", str(sub)),
                    DecodeField("size", f"{size} byte"),
                    DecodeField("value", value, note=f"十进制 {int.from_bytes(payload, 'little') if payload else 0}"),
                ],
                raw=raw,
            )

        if cmd == 0x21:
            if len(data) < 4:
                return DecodedMessage(self.PROTOCOL, f"SDO  node={node}（长度不足）",
                                      [DecodeField("data", raw)], severity="warn", raw=raw)
            idx, sub = _sdo_index_sub(data)
            size = _u32le(data[4:8]) if len(data) >= 8 else 0
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO segmented download init  index=0x{idx:04X} sub={sub}",
                fields=[
                    DecodeField("index", f"0x{idx:04X}"),
                    DecodeField("sub", str(sub)),
                    DecodeField("size", f"{size} byte"),
                ],
                raw=raw,
            )

        if cmd == 0x41:
            if len(data) < 4:
                return DecodedMessage(self.PROTOCOL, f"SDO  node={node}（长度不足）",
                                      [DecodeField("data", raw)], severity="warn", raw=raw)
            idx, sub = _sdo_index_sub(data)
            size = _u32le(data[4:8]) if len(data) >= 8 else 0
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO segmented upload response  index=0x{idx:04X} sub={sub}",
                fields=[
                    DecodeField("index", f"0x{idx:04X}"),
                    DecodeField("sub", str(sub)),
                    DecodeField("size", f"{size} byte"),
                ],
                raw=raw,
            )

        if cmd in (0x60, 0x50, 0x70):
            idx_txt = ""
            if len(data) >= 4 and cmd in (0x60, 0x50):
                idx, sub = _sdo_index_sub(data)
                idx_txt = f"  index=0x{idx:04X} sub={sub}"
            return DecodedMessage(
                protocol=self.PROTOCOL,
                title=f"SDO segment {'request' if cmd == 0x60 else 'response'}  node={node}{idx_txt}",
                fields=[
                    DecodeField("node_id", str(node)),
                    DecodeField("payload", raw, note="分段传输数据 / 确认"),
                ],
                raw=raw,
            )

        # 未识别命令字：给出原始十六进制
        return DecodedMessage(
            protocol=self.PROTOCOL,
            title=f"SDO {direction}  node={node}  命令字 0x{cmd:02X}",
            fields=[
                DecodeField("node_id", str(node)),
                DecodeField("command", f"0x{cmd:02X}", note="未收录命令字"),
                DecodeField("payload", raw),
            ],
            severity="warn",
            raw=raw,
        )

    def _decode_heartbeat(self, node: int, data: bytes, raw: str) -> DecodedMessage:
        if not data:
            return DecodedMessage(self.PROTOCOL, f"heartbeat  node={node}（空）",
                                  [DecodeField("data", raw)], severity="warn", raw=raw)
        state = data[0]
        state_txt = _NMT_STATES.get(state, f"未知状态 0x{state:02X}")
        return DecodedMessage(
            protocol=self.PROTOCOL,
            title=f"heartbeat  node={node}  {state_txt}",
            fields=[
                DecodeField("node_id", str(node)),
                DecodeField("state", f"0x{state:02X}", note=state_txt),
            ],
            raw=raw,
        )


# ================================================================ J1939

_PGN_NAMES: dict[int, str] = {
    59904: "Request 请求",
    60160: "TP.DT 传输协议数据",
    60416: "TP.CM 传输协议连接管理",
    61443: "EEC2 加速踏板/负载",
    61444: "EEC1 发动机转速/扭矩",
    65132: "TCO1 车速/行驶记录",
    65226: "DM1 当前故障码",
    65227: "DM2 历史故障码",
    65228: "DM3 清除历史故障码",
    65262: "ET1 发动机温度",
    65265: "CCVS1 车速/里程",
    65266: "LFE1 燃油经济性",
    65269: "AMB 环境条件",
    65271: "VDC2 车辆动态控制",
}

# DM1 中的 FMI（故障模式标识）常见值
_FMI_NAMES: dict[int, str] = {
    0: "数据有效但高于正常范围（最严重）",
    1: "数据有效但低于正常范围（最严重）",
    2: "数据不稳定/间歇/不正确",
    3: "电压高于正常值或对高电平短路",
    4: "电压低于正常值或对低电平短路",
    5: "电流低于正常值或开路",
    6: "电流高于正常值或对地短路",
    7: "机械系统无响应/偏离",
    8: "频率/脉宽/周期异常",
    9: "更新速率异常",
    10: "变化率异常",
    11: "根因未知",
    12: "器件损坏",
    13: "标定失效",
    14: "特殊指令",
    15: "数据有效但高于正常范围（最轻微）",
    16: "数据有效但高于正常范围（中等）",
    17: "数据有效但低于正常范围（最轻微）",
    18: "数据有效但低于正常范围（中等）",
    19: "接收网络数据错误",
    20: "数据漂移过高",
    31: "状态条件未知",
}

# DM1 的 lamp 状态（第 1 字节）
_DM1_LAMPS: dict[int, str] = {
    0b00: "off",
    0b01: "on",
    0b10: "保留",
    0b11: "不可用",
}


def _dm1_lamp(bits: int) -> str:
    return _DM1_LAMPS.get(bits & 0b11, "未知")


class J1939Decoder:
    """29 位 J1939 帧解析。

    位布局（29 位 ID，bit28..bit0）：
        优先级 P(3) | EDP(1) | DP(1) | PF(8) | PS(8) | SA(8)
    PGN = (EDP<<17) | (DP<<16) | (PF<<8) | (PS if PF < 240 else 0)
    PF < 240 为 PDU1 格式，PS 字段为目标地址 DA；PF >= 240 为 PDU2，PS 为组扩展。
    """

    PROTOCOL = "J1939"

    def decode(self, can_id: int, data: bytes, extended: bool = True) -> DecodedMessage | None:
        """解析一帧；非扩展帧或 ID 超出 29 位时返回 None。"""
        if not extended or can_id < 0 or can_id > 0x1FFF_FFFF:
            return None
        data = bytes(data)
        raw = _hex_bytes(data)

        prio = (can_id >> 26) & 0x07
        edp = (can_id >> 25) & 0x01
        dp = (can_id >> 24) & 0x01
        pf = (can_id >> 16) & 0xFF
        ps = (can_id >> 8) & 0xFF
        sa = can_id & 0xFF

        pdu1 = pf < 240
        pgn = (edp << 17) | (dp << 16) | (pf << 8) | (0 if pdu1 else ps)
        da = ps if pdu1 else None
        name = _PGN_NAMES.get(pgn, "未收录 PGN")

        title = f"PGN 0x{pgn:05X} ({pgn}) {name}  SA={sa}"
        if da is not None:
            title += f"  DA={da}"

        if pgn == 65226 or pgn == 65227:
            return self._decode_dm(data, raw, pgn, name, prio, edp, dp, pf, ps, sa, da, pdu1)
        if pgn in (60160, 60416):
            return self._decode_tp(data, raw, pgn, name, prio, edp, dp, pf, ps, sa, da, pdu1)
        if pgn in (61444, 61443, 65262, 65265, 65132):
            return self._decode_common_pgn(data, raw, pgn, name, prio, edp, dp, pf, ps, sa, da, pdu1)
        if pgn == 59904:
            return self._decode_request(data, raw, prio, edp, dp, pf, ps, sa, da, pdu1)

        fields = [
            DecodeField("priority", str(prio)),
            DecodeField("edp", str(edp)),
            DecodeField("dp", str(dp)),
            DecodeField("pf", f"0x{pf:02X}", note="PDU1 格式" if pdu1 else "PDU2 格式"),
            DecodeField("ps", f"0x{ps:02X}", note="目标地址 DA" if pdu1 else "组扩展"),
            DecodeField("sa", str(sa)),
            DecodeField("pgn", f"0x{pgn:05X}", note=name),
            DecodeField("data", f"[{len(data)}] {raw}"),
        ]
        return DecodedMessage(
            protocol=self.PROTOCOL,
            title=title,
            fields=fields,
            raw=raw,
        )

    # ---- 子解析 ----

    def _base_fields(self, prio: int, edp: int, dp: int, pf: int, ps: int,
                     sa: int, da: int | None, pgn: int, name: str) -> list[DecodeField]:
        fields = [
            DecodeField("priority", str(prio)),
            DecodeField("pgn", f"0x{pgn:05X}", note=name),
            DecodeField("sa", str(sa)),
        ]
        if da is not None:
            fields.append(DecodeField("da", str(da)))
        return fields

    def _decode_request(self, data: bytes, raw: str, prio: int, edp: int, dp: int,
                        pf: int, ps: int, sa: int, da: int | None,
                        pdu1: bool) -> DecodedMessage:
        pgn = 59904
        fields = self._base_fields(prio, edp, dp, pf, ps, sa, da, pgn, "Request 请求")
        if len(data) >= 3:
            req = data[0] | (data[1] << 8) | (data[2] << 16)
            fields.append(DecodeField(
                "request_pgn", f"0x{req:05X}",
                note=_PGN_NAMES.get(req, "未收录 PGN"),
            ))
        else:
            fields.append(DecodeField("data", raw, note="请求 PGN 长度不足"))
        return DecodedMessage(self.PROTOCOL, "Request 请求", fields, raw=raw)

    def _decode_tp(self, data: bytes, raw: str, pgn: int, name: str, prio: int,
                   edp: int, dp: int, pf: int, ps: int, sa: int, da: int | None,
                   pdu1: bool) -> DecodedMessage:
        fields = self._base_fields(prio, edp, dp, pf, ps, sa, da, pgn, name)
        if pgn == 60416 and data:
            ctrl = data[0]
            ctrl_map = {
                16: "RTS 请求发送",
                17: "CTS 允许发送",
                19: "EOM_ACK 传输结束确认",
                32: "BAM 广播宣告",
                255: "Abort 中止",
            }
            fields.append(DecodeField("control", f"0x{ctrl:02X}",
                                      note=ctrl_map.get(ctrl, "未收录控制字")))
            if len(data) >= 8:
                size = data[1] | (data[2] << 8)
                pkt = data[3]
                tp_pgn = data[5] | (data[6] << 8) | (data[7] << 16)
                fields.append(DecodeField("msg_size", f"{size} byte"))
                fields.append(DecodeField("packets", str(pkt)))
                fields.append(DecodeField(
                    "tp_pgn", f"0x{tp_pgn:05X}",
                    note=_PGN_NAMES.get(tp_pgn, "未收录 PGN"),
                ))
            severity = "warn" if ctrl == 255 else "info"
        elif pgn == 60160 and data:
            seq = data[0]
            fields.append(DecodeField("sequence", str(seq)))
            fields.append(DecodeField("payload", _hex_bytes(data[1:])))
            severity = "info"
        else:
            fields.append(DecodeField("data", raw))
            severity = "warn"
        return DecodedMessage(self.PROTOCOL, f"TP {'CM' if pgn == 60416 else 'DT'}  SA={sa}",
                              fields, severity=severity, raw=raw)

    def _decode_common_pgn(self, data: bytes, raw: str, pgn: int, name: str,
                           prio: int, edp: int, dp: int, pf: int, ps: int,
                           sa: int, da: int | None, pdu1: bool) -> DecodedMessage:
        fields = self._base_fields(prio, edp, dp, pf, ps, sa, da, pgn, name)

        # J1939 的多字节参数一律小端（Intel），下面按 0 基字节下标取值
        if pgn == 61444:  # EEC1
            if len(data) >= 5:
                fields.append(DecodeField("torque_mode", str(data[0] & 0x0F)))
                fields.append(DecodeField("driver_demand", f"{data[1] - 125} %"))
                rpm = _u16le(data[2], data[3]) * 0.125
                fields.append(DecodeField("engine_rpm", f"{rpm:.2f} rpm"))
                fields.append(DecodeField("actual_torque", f"{data[4] - 125} %"))
            else:
                fields.append(DecodeField("data", raw, note="长度不足"))
        elif pgn == 61443:  # EEC2
            if len(data) >= 3:
                fields.append(DecodeField("accel_pedal_low_idle", str(data[0] & 0x03)))
                fields.append(DecodeField("accel_pedal_pos", f"{data[1] * 0.4:.1f} %"))
                fields.append(DecodeField("load_pct", f"{data[2] * 0.4:.1f} %"))
            else:
                fields.append(DecodeField("data", raw, note="长度不足"))
        elif pgn == 65262:  # ET1
            if len(data) >= 2:
                fields.append(DecodeField("coolant_temp", f"{data[0] - 40} °C"))
                fields.append(DecodeField("fuel_temp", f"{data[1] - 40} °C"))
            if len(data) >= 4:
                oil = _u16le(data[2], data[3]) * 0.03125 - 273.0
                fields.append(DecodeField("oil_temp", f"{oil:.2f} °C"))
            if len(data) >= 6:
                fields.append(DecodeField("oil_pressure", f"{_u16le(data[4], data[5]) * 4} kPa"))
            if len(data) >= 8:
                fields.append(DecodeField("intercooler_temp", f"{data[7] - 40} °C"))
        elif pgn == 65265:  # CCVS1
            if len(data) >= 3:
                speed = _u16le(data[1], data[2]) / 256.0
                fields.append(DecodeField("wheel_speed", f"{speed:.3f} km/h"))
            if len(data) >= 5:
                fields.append(DecodeField("two_speed_switch", str((data[4] >> 1) & 0x03),
                                          note="byte5 bit2-1"))
            fields.append(DecodeField("data", raw, note="未解析字节"))
        elif pgn == 65132:  # TCO1：不同厂家布局差异较大，只做低位字段提示
            if len(data) >= 2:
                fields.append(DecodeField("byte1_raw", str(data[1]),
                                          note="车速相关字节，布局依厂商定义"))
            fields.append(DecodeField("data", raw))
        else:
            fields.append(DecodeField("data", raw))
        return DecodedMessage(self.PROTOCOL, f"{name}  SA={sa}", fields, raw=raw)

    def _decode_dm(self, data: bytes, raw: str, pgn: int, name: str, prio: int,
                   edp: int, dp: int, pf: int, ps: int, sa: int, da: int | None,
                   pdu1: bool) -> DecodedMessage:
        fields = self._base_fields(prio, edp, dp, pf, ps, sa, da, pgn, name)
        if len(data) >= 2:
            b0, b1 = data[0], data[1]
            fields.append(DecodeField(
                "lamp_mil", f"{_dm1_lamp((b0 >> 6) & 0b11)} / {_dm1_lamp((b0 >> 4) & 0b11)}",
                note="MIL / RSL(红色停止灯)",
            ))
            fields.append(DecodeField(
                "lamp_awl_pl", f"{_dm1_lamp((b0 >> 2) & 0b11)} / {_dm1_lamp(b0 & 0b11)}",
                note="AWL(琥珀警告灯) / PL(保护灯)",
            ))
            fields.append(DecodeField("flash", f"{'慢闪' if b1 & 0x0F == 0 else '未闪'}"
                                      f" (0x{b1:02X})", note="闪光状态"))
        else:
            fields.append(DecodeField("data", raw, note="长度不足，无故障码"))
            return DecodedMessage(self.PROTOCOL, f"{name}  SA={sa}", fields,
                                  severity="warn", raw=raw)

        dtcs: list[DecodeField] = []
        # 每个 DTC 占 4 字节，从第 3 字节开始
        for off in range(2, len(data) - 3, 4):
            chunk = data[off:off + 4]
            if chunk == b"\x00\x00\x00\x00":
                continue
            spn = chunk[0] | (chunk[1] << 8) | ((chunk[2] & 0xE0) << 11)
            fmi = chunk[2] & 0x1F
            oc = (chunk[3] >> 1) & 0x7F
            cm = chunk[3] & 0x01
            spn &= 0x7FFFF
            dtcs.append(DecodeField(
                f"DTC{len(dtcs) + 1}",
                f"SPN={spn} FMI={fmi} OC={oc} CM={cm}",
                note=_FMI_NAMES.get(fmi, "未收录 FMI"),
            ))
        if not dtcs:
            dtcs.append(DecodeField("DTC", "无故障码", note="全部字节为 0"))
        fields.extend(dtcs)

        return DecodedMessage(
            protocol=self.PROTOCOL,
            title=f"DM{'1' if pgn == 65226 else '2'}  SA={sa}  DTC 数量={len(dtcs) if dtcs[0].value != '无故障码' else 0}",
            fields=fields,
            severity="error" if any(d.value != "无故障码" for d in dtcs) else "info",
            raw=raw,
        )


# ================================================================ 通用信号（精简 DBC）

@dataclass
class SignalDef:
    """一个信号在报文中的位布局与物理量换算定义。"""

    name: str
    start_bit: int
    length: int
    little_endian: bool = True
    signed: bool = False
    scale: float = 1.0
    offset: float = 0.0
    unit: str = ""
    minimum: float | None = None
    maximum: float | None = None
    values: dict[int, str] | None = None    # 枚举值表


def _data_bit(data: bytes, bit: int) -> int:
    """取 data 中第 bit 位（bit 0 = 第 0 字节最低位）。越界返回 0。"""
    byte_idx = bit // 8
    if byte_idx >= len(data):
        return 0
    return (data[byte_idx] >> (bit % 8)) & 1


def extract_signal(data: bytes, sig: SignalDef) -> float:
    """按 DBC 规则提取原始值并换算为物理量（未做 min/max 截断）。

    Intel（小端）：start_bit 是信号最低位（LSB）的位号，位号从 0 开始按
        字节内 LSB 递增、跨字节连续递增。
    Motorola（大端）：start_bit 是信号最高位（MSB）的位号，使用 DBC 的
        "锯齿轮"顺序，即按位号递增读取，但字节内由 MSB 向 LSB 递进
        （bit7 → bit0 → 下一字节 bit15 → bit8 ...）。
    """
    if sig.length <= 0:
        raise ValueError("SignalDef.length 必须为正")
    if sig.start_bit < 0:
        raise ValueError("SignalDef.start_bit 不能为负")

    raw = 0
    if sig.little_endian:
        for i in range(sig.length):
            raw |= _data_bit(data, sig.start_bit + i) << i
    else:
        # DBC 锯齿轮：位号先减后跳，跨字节时 +15 落到下一字节的 MSB
        pos = sig.start_bit
        for _ in range(sig.length):
            raw = (raw << 1) | _data_bit(data, pos)
            pos = pos + 15 if pos % 8 == 0 else pos - 1

    if sig.signed and sig.length > 0:
        sign_bit = 1 << (sig.length - 1)
        if raw & sign_bit:
            raw -= 1 << sig.length

    value = raw * sig.scale + sig.offset
    if sig.minimum is not None and value < sig.minimum:
        value = sig.minimum
    if sig.maximum is not None and value > sig.maximum:
        value = sig.maximum
    return value


def _fmt_scaled(value: float) -> str:
    """按数值大小选择小数位，避免 32.500000000 之类噪声。"""
    if not math.isfinite(value):
        return str(value)
    if abs(value - round(value)) < 1e-9 and abs(value) >= 1:
        return str(int(round(value)))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def decode_signals(data: bytes, sigs: list[SignalDef]) -> list[DecodeField]:
    """批量解码信号，返回 DecodeField 列表（枚举值优先显示文本）。"""
    out: list[DecodeField] = []
    for sig in sigs:
        try:
            value = extract_signal(data, sig)
        except ValueError as exc:
            out.append(DecodeField(sig.name, "<err>", unit=sig.unit, note=str(exc)))
            continue
        note = ""
        if sig.values is not None:
            key = int(round(value))
            if key in sig.values:
                note = sig.values[key]
        out.append(DecodeField(
            name=sig.name,
            value=_fmt_scaled(value),
            unit=sig.unit,
            note=note,
        ))
    return out


DEFAULT_SIGNAL_SETS: dict[str, list[SignalDef]] = {
    # 车速 / 转速类（8 字节报文）
    "vehicle": [
        SignalDef("vehicle_speed", 0, 16, True, False, 0.01, 0.0, "km/h", 0.0, 655.35),
        SignalDef("engine_rpm", 16, 16, True, False, 0.125, 0.0, "rpm", 0.0, 8000.0),
        SignalDef("gear", 32, 4, True, False, 1.0, 0.0, "",
                  values={0: "P", 1: "R", 2: "N", 3: "D", 4: "1", 5: "2"}),
        SignalDef("throttle_pct", 40, 8, True, False, 0.4, 0.0, "%", 0.0, 100.0),
        SignalDef("brake_switch", 48, 1, True, False, 1.0, 0.0, "",
                  values={0: "released", 1: "pressed"}),
        SignalDef("coolant_temp", 56, 8, True, False, 1.0, -40.0, "°C", -40.0, 215.0),
    ],
    # 电池电压 / 电流类（8 字节报文）
    "battery": [
        SignalDef("pack_voltage", 0, 16, True, False, 0.1, 0.0, "V", 0.0, 600.0),
        SignalDef("pack_current", 16, 16, True, True, 0.1, 0.0, "A", -500.0, 500.0),
        SignalDef("soc", 32, 8, True, False, 0.5, 0.0, "%", 0.0, 100.0),
        SignalDef("cell_temp_max", 40, 8, True, False, 1.0, -40.0, "°C", -40.0, 125.0),
        SignalDef("cell_temp_min", 48, 8, True, False, 1.0, -40.0, "°C", -40.0, 125.0),
        SignalDef("charge_enable", 56, 1, True, False, 1.0, 0.0, "",
                  values={0: "disabled", 1: "enabled"}),
        SignalDef("fault_level", 57, 3, True, False, 1.0, 0.0, "",
                  values={0: "none", 1: "warning", 2: "derate", 3: "shutdown"}),
    ],
}


def guess_signals(data: bytes) -> list[DecodeField]:
    """无 DBC 时的启发式解读：按偏移给出 u8/i8/u16/i16/u32/f32 各口径。"""
    data = bytes(data)
    out: list[DecodeField] = []
    raw_hex = _hex_bytes(data)
    out.append(DecodeField("length", f"{len(data)} byte", note=raw_hex))

    for off in range(min(len(data), 8)):
        b = data[off]
        out.append(DecodeField(f"u8@{off}", str(b), note=f"0x{b:02X}"))
        out.append(DecodeField(f"i8@{off}", str(b - 256 if b > 127 else b)))

    for off in range(0, max(0, min(len(data), 8) - 1)):
        u16 = data[off] | (data[off + 1] << 8)
        i16 = u16 - 0x1_0000 if u16 > 0x7FFF else u16
        out.append(DecodeField(f"u16le@{off}", str(u16)))
        out.append(DecodeField(f"i16le@{off}", str(i16)))

    if len(data) >= 4:
        u32 = _u32le(data[0:4])
        i32 = u32 - 0x1_0000_0000 if u32 > 0x7FFF_FFFF else u32
        out.append(DecodeField("u32le@0", str(u32)))
        out.append(DecodeField("i32le@0", str(i32)))
        f32 = struct.unpack("<f", data[0:4])[0]
        if math.isfinite(f32) and abs(f32) < 1e12:
            out.append(DecodeField("f32le@0", _fmt_scaled(f32)))
        else:
            out.append(DecodeField("f32le@0", "<non-finite>", note="按浮点解读无意义"))
    if len(data) >= 8:
        f32b = struct.unpack("<f", data[4:8])[0]
        if math.isfinite(f32b) and abs(f32b) < 1e12:
            out.append(DecodeField("f32le@4", _fmt_scaled(f32b)))
        else:
            out.append(DecodeField("f32le@4", "<non-finite>", note="按浮点解读无意义"))
    return out
