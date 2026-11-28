# MD-UCDL-V1 CAN 上位机

针对立创开源 MD-UCDL-V1 多功能调试器的 CAN 通道（CH344-A，当前电脑为 COM22）设计的串口 CAN 调试工具。

## 文件
- `can_gui.py` — 图形界面主程序
- `core/protocol.py` — 协议编解码（slcan / binary / raw）
- `core/device.py` — 串口设备封装（后台接收线程）
- `core/models.py` — 帧数据结构
- `probe_protocol.py` — 协议自动探测脚本

## 运行

```powershell
# 1. 安装 pyserial（已装可跳过）
& "C:\Users\foam\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" -m pip install pyserial

# 2. 先探测协议（可选，确认用哪种）
& "..." probe_protocol.py

# 3. 启动 GUI
& "..." can_gui.py
```

## 界面说明
- **连接设置**：串口选 COM22（CH344-A = CAN），串口波特率默认 115200，协议先试 slcan，CAN 波特率设成目标总线的（通常 500kbps）。
- **接收帧**：实时显示时间戳、帧类型（STD/EXT/RTR）、ID、DLC、HEX 数据、ASCII；点击行看详情。
- **过滤**：输入十六进制 ID（逗号分隔）只看这些 ID。
- **发送**：填 ID（HEX）和数据（HEX 空格分隔），可勾扩展帧/远程帧；周期发送填 ms 数。
- **保存日志**：把接收帧存到 .log 文件。

## 协议选择
固件协议未在项目页写明，程序支持三种：
1. **slcan**：标准文本协议（t/T/r/R 帧 + V/O/C 命令）。若探测脚本看到 `V\r` 有版本回显就用这个。
2. **binary**：自定义二进制帧 `AA ID_hi ID_lo DLC data CRC`（扩展帧头 AB + 4字节ID）。若固件是私有协议可调整 `core/protocol.py`。
3. **raw**：原始 HEX 透传，不解析帧，直接显示收到的字节。
