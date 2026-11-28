import serial, time, sys
try: sys.stdout.reconfigure(encoding='utf-8')
except Exception: pass
s = serial.Serial('COM22', 115200, timeout=0.15)
time.sleep(0.2)
def tx(b):
    s.write(b); time.sleep(0.15)
    d=s.read(256)
    return d
# 进入 AT 模式: +++ (无换行) 然后 AT (无换行), 3秒内
s.write(b'+++'); time.sleep(0.12)
s.write(b'AT'); time.sleep(0.3)
r = s.read(200)
print('ENTER AT =>', repr(r))
if b'AT MODE' in r or b'+OK' in r or b'OK' in r:
    for cmd in [b'AT+VER?\r\n', b'AT+MODE?\r\n', b'AT+CAN?\r\n',
                b'AT+UART?\r\n', b'AT+CANLT?\r\n', b'AT+MSG?\r\n',
                b'AT+RANDOM?\r\n', b'AT+UDMHT?\r\n']:
        d = tx(cmd)
        print(cmd.decode().strip(), '=>', repr(d))
    s.write(b'AT+EXAT\r\n'); time.sleep(0.1)
    print('EXIT =>', repr(s.read(100)))
else:
    print('未进入AT模式, 原始响应:', repr(r))
s.close()
