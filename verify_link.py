import serial, time, sys, json
try: sys.stdout.reconfigure(encoding='utf-8')
except Exception: pass

A, BA = "COM17", 921600
D, BD = "COM22", 115200

a = serial.Serial(A, BA, timeout=0.05)
def cmd(c, w=0.4):
    a.reset_input_buffer(); a.write((c+'\n').encode()); time.sleep(w)
    return a.read(30000).decode('utf-8','replace')

# 1) 分析台 BUS A 状态（先清统计再跑）
cmd('!CLEAR')
st = cmd('!STAT')
info=None
for line in st.replace('@ACK,!STAT,','\n@STAT,').split('\n'):
    if '@STAT,' in line:
        try:
            j=json.loads(line[line.index('@STAT,')+6:].split('\n')[0])
            info=j
        except: pass
if info:
    for b in info.get('buses',[]):
        if b['bus']=='A':
            print(f"BUS A: ok={b.get('ok')} drv={b.get('drv')} bitrate={b.get('bitrate')} mode={b.get('mode')} rx={b.get('rx')} tx={b.get('tx')} tec={b.get('tec')} rec={b.get('rec')}")
else:
    print("STAT未解析到, 片段:", st[:200])

# 2) 启动模拟让分析台持续发帧
print("\n启动模拟 !SIM,t2can ...")
d = serial.Serial(D, BD, timeout=0.05)
d.reset_input_buffer()
print("SIM =>", cmd('!SIM,t2can')[:100])

# 3) 监听调试器 CAN 口 4 秒
buf=b''; t0=time.time()
while time.time()-t0 < 4.0:
    x=d.read(256)
    if x: buf+=x
print(f"\n调试器 COM22 收到 {len(buf)} 字节")
print("HEX:", buf[:96].hex())

# 4) 停模拟, 再读 TEC/REC 判物理层
print("\n停止模拟")
cmd('!SIM,off')
st2=cmd('!STAT')
for line in st2.replace('@ACK,!STAT,','\n@STAT,').split('\n'):
    if '@STAT,' in line:
        try:
            j=json.loads(line[line.index('@STAT,')+6:].split('\n')[0])
            for b in j.get('buses',[]):
                if b['bus']=='A':
                    print(f"发帧后 BUS A: rx={b.get('rx')} tx={b.get('tx')} tec={b.get('tec')} rec={b.get('rec')} busOff={b.get('busOff')}")
        except: pass
a.close(); d.close()
