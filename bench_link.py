#!/usr/bin/env python3
"""C3CAN 分析台 <-> MD-UCDL 调试器 CAN 联调测试台。

拓扑（需要手动接线）：
  分析台 BUS A (MCP2515)  CANH/CANL  <---->  调试器 CANH/CANL (ECAN-S01)
  两板必须共地 GND
  总线两端合计 60Ω 终端电阻

若两块板没接在同一总线，脚本会给出清晰提示（收不到帧）。

用法：
  python bench_link.py              # 全自动联调
  python bench_link.py --loopback   # 只测分析台自发自收（不需要接线）
  python bench_link.py --at         # 只探测调试器 ECAN-S01 配置
"""
from __future__ import annotations
import argparse, json, re, sys, time
try: sys.stdout.reconfigure(encoding='utf-8')
except Exception: pass
import serial

ANALYZER = "COM17"   # C3CAN 分析台 USB-CDC
BAUD_A = 921600
DEBUGGER = "COM22"   # MD-UCDL 调试器 CAN 通道 (CH344-A -> ECAN-S01)
BAUD_D = 115200
TEST_ID = 0x399
TEST_DATA = bytes.fromhex("0510000000A0000C")


def analyzer_cmd(ser, cmd, wait=0.4):
    ser.reset_input_buffer()
    ser.write((cmd + "\n").encode())
    time.sleep(wait)
    return ser.read(20000).decode("utf-8", "replace")


def probe_at(port=DEBUGGER, baud=BAUD_D):
    """读取 ECAN-S01 配置"""
    s = serial.Serial(port, baud, timeout=0.1)
    time.sleep(0.15)
    s.write(b"+++"); time.sleep(0.1)
    s.write(b"AT"); time.sleep(0.25)
    r = s.read(200)
    print(f"  进入AT模式: {r!r}")
    if b"AT MODE" not in r:
        s.close()
        return False
    for c in [b"AT+VER?\r\n", b"AT+MODE?\r\n", b"AT+CAN?\r\n", b"AT+UART?\r\n"]:
        s.write(c); time.sleep(0.12)
        print(f"  {c.decode().strip():14s} -> {s.read(200)!r}")
    s.write(b"AT+EXAT\r\n"); time.sleep(0.1)
    s.read(100)
    s.close()
    return True


def loopback_test():
    """分析台自发自收，不需要接调试器"""
    print("[分析台自发自收测试]")
    a = serial.Serial(ANALYZER, BAUD_A, timeout=0.05)
    time.sleep(0.2)
    analyzer_cmd(a, "!STREAM,on")
    a.reset_input_buffer()
    a.write(f"!TX,A,{TEST_ID:03X},8,{TEST_DATA.hex().upper()}\n".encode())
    time.sleep(0.5)
    data = a.read(5000).decode("utf-8", "replace")
    frames = [l for l in data.split("\n") if l.startswith("@CAN")]
    hit = [l for l in frames if f",{TEST_ID:X}," in l.upper()]
    print(f"  收到 @CAN 帧 {len(frames)} 条，其中 0x{TEST_ID:X}: {len(hit)} 条")
    for l in hit[:2]: print("   ", l)
    a.close()
    return len(hit) > 0


def link_test():
    """分析台发帧，调试器收帧"""
    print("[联调：分析台发 -> 调试器收]")
    a = serial.Serial(ANALYZER, BAUD_A, timeout=0.05)
    d = serial.Serial(DEBUGGER, BAUD_D, timeout=0.05)
    time.sleep(0.2)
    analyzer_cmd(a, "!STREAM,on")
    a.reset_input_buffer(); d.reset_input_buffer()
    # 发带特征字节的帧，便于在透传数据里辨认
    payload = bytes.fromhex("AA55010203040506")
    a.write(f"!TX,A,{TEST_ID:03X},8,{payload.hex().upper()}\n".encode())
    time.sleep(0.6)
    rx = d.read(500)
    a.close(); d.close()
    print(f"  调试器 COM22 收到 {len(rx)} 字节: {rx[:64].hex()}")
    if len(rx) == 0:
        print("  [提示] 收不到帧的最可能原因：")
        print("    1. 两块板的 CANH/CANL 没有接到同一条总线")
        print("    2. 两板没有共地 GND")
        print("    3. 缺少 120Ω 终端电阻（或总电阻不是 60Ω）")
        print("    4. 调试器 CAN 波特率(500k)与分析台 BUS A(500k)不一致")
        print("    5. 分析台 BUS A 未启用 —— 控制台发 !BUS,A,on")
        return False
    if payload in rx:
        print("  [PASS] 收到匹配的透传数据帧！")
    else:
        print("  [?] 收到字节但未匹配，检查 ECAN-S01 是否配置 MSG=1,1 (带帧信息/ID)")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loopback", action="store_true")
    ap.add_argument("--at", action="store_true")
    args = ap.parse_args()
    if args.at:
        print("[ECAN-S01 AT 配置探测]")
        probe_at(); return
    if args.loopback:
        ok = loopback_test()
        print("结果:", "PASS" if ok else "FAIL")
        return
    # 全自动
    print("=" * 56)
    print("MD-UCDL 调试器 <-> C3CAN 分析台 联调测试")
    print("=" * 56)
    print("\n[0] 分析台 PING")
    a = serial.Serial(ANALYZER, BAUD_A, timeout=0.05)
    print("   ", analyzer_cmd(a, "!PING").strip()[:100])
    a.close()
    print()
    print("[1] ECAN-S01 配置")
    probe_at()
    print()
    ok1 = loopback_test()
    print()
    ok2 = link_test()
    print("\n" + "=" * 56)
    print(f"分析台自发自收: {'PASS' if ok1 else 'FAIL'}")
    print(f"两板联调收帧  : {'PASS' if ok2 else 'FAIL (检查接线)'}")
    print("=" * 56)


if __name__ == "__main__":
    main()
