import serial, time, sys
try: sys.stdout.reconfigure(encoding='utf-8')
except Exception: pass
a=serial.Serial("COM17",921600,timeout=0.05)
def cmd(c,w=3.5):
    a.reset_input_buffer(); a.write((c+'\n').encode()); time.sleep(w)
    return a.read(40000).decode('utf-8','replace')
print("=== !PROBE,A 物理层探测 (约3秒) ===")
r=cmd('!PROBE,A',4.0)
# 过滤出判定行
for ln in r.split('\n'):
    if ln.strip() and not ln.startswith('@CAN'):
        print("  ",ln[:200])
a.close()
