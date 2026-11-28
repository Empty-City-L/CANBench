import serial, time, sys, json
try: sys.stdout.reconfigure(encoding='utf-8')
except Exception: pass
A,BA="COM17",921600
D,BD="COM22",115200
a=serial.Serial(A,BA,timeout=0.05)
d=serial.Serial(D,BD,timeout=0.05)
def acmd(c,w=0.3):
    a.reset_input_buffer(); a.write((c+'\n').encode()); time.sleep(w)
    return a.read(30000).decode('utf-8','replace')

# 1) 再读 ECAN CAN 配置,确认波特率
print("=== ECAN-S01 CAN 配置 ===")
d.reset_input_buffer()
d.write(b'+++'); time.sleep(0.1); d.write(b'AT'); time.sleep(0.25); d.read(200)
d.write(b'AT+CAN?\r\n'); time.sleep(0.15)
print("  ", repr(d.read(200)))
d.write(b'AT+MODE?\r\n'); time.sleep(0.15)
print("  ", repr(d.read(200)))
d.write(b'AT+EXAT\r\n'); time.sleep(0.1); d.read(100)

# 2) 反向测试: 调试器发 -> 分析台收
print("\n=== 反向测试: 调试器(ECAN)发 -> 分析台收 ===")
acmd('!STREAM,on'); acmd('!CLEAR')
time.sleep(0.2); a.reset_input_buffer()
payload=bytes.fromhex('1122334455667788')
d.write(payload)  # TRANS模式: 串口数据->CAN帧(ID=0)
d.flush()
time.sleep(0.8)
data=a.read(20000).decode('utf-8','replace')
can=[l for l in data.split('\n') if l.startswith('@CAN')]
print("分析台收到 @CAN 帧:",len(can))
for l in can[:5]: print("  ",l)
# 统计
st=acmd('!STAT')
for line in st.replace('@ACK,!STAT,','\n@STAT,').split('\n'):
    if '@STAT,' in line:
        try:
            j=json.loads(line[line.index('@STAT,')+6:].split('\n')[0])
            for b in j.get('buses',[]):
                if b['bus']=='A':
                    print(f"BUS A: rx={b.get('rx')} tx={b.get('tx')} tec={b.get('tec')} rec={b.get('rec')}")
        except Exception as e: pass
a.close(); d.close()
