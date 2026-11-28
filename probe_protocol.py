"""协议自动探测：扫描所有串口，尝试 slcan/binary/raw 三种协议，
打印哪个口有响应，帮助用户确定设备的实际协议。

用法: python probe_protocol.py
"""
import sys, serial, time, serial.tools.list_ports
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass
from core.protocol import SlcanProtocol, BinaryProtocol

def probe():
    print("=" * 60)
    print("扫描串口并探测 CAN 协议")
    print("=" * 60)
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        print(f"\n[{p.device}] {p.description}  ({p.hwid})")
        for baud in [115200, 921600, 500000, 230400, 9600]:
            found = []
            try:
                s = serial.Serial(p.device, baud, timeout=0.12)
            except Exception as e:
                print(f"  @{baud}: 打开失败 ({e})")
                continue
            # 1) slcan 探测：版本/状态命令
            for cmd in [b"V\r", b"v\r", b"F\r", b"N\r"]:
                try:
                    s.reset_input_buffer()
                    s.write(cmd)
                    time.sleep(0.08)
                    resp = s.read(64)
                    if resp and any(c in resp for c in [b"\r", b"v", b"VL", b"OK"]):
                        found.append(f"slcan:{cmd.strip()!r}->{resp[:30]!r}")
                except Exception:
                    pass
            # 2) binary 探测：发一个标准数据帧（自环时可能回显）
            try:
                from core.models import CANFrame
                s.reset_input_buffer()
                s.write(bytes([0xAA, 0x01, 0x23, 0x02, 0xDE, 0xAD, 0xAA ^ 0x01 ^ 0x23 ^ 0x02 ^ 0xDE ^ 0xAD]))
                time.sleep(0.08)
                resp = s.read(32)
                if resp:
                    found.append(f"binary_hex->{resp[:20].hex()}")
            except Exception:
                pass
            s.close()
            if found:
                print(f"  @{baud}: " + " | ".join(found))
            else:
                print(f"  @{baud}: 无响应")
    print("\n提示：如果所有口都无文本响应，说明固件使用二进制协议或需要先进 CAN 模式。")
    print("      在 GUI 中切换协议为 binary 或 raw 再试。")

if __name__ == "__main__":
    probe()
