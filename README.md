# CAN Bench — MD-UCDL / C3CAN 四通道调试台

一块板子四个通道，一套界面：**CAN 协议分析**、**TTL 3.3V 串口**、**RS232**、**RS485**，
外加位定时求解与应用层解码工具台。打包产物是单文件 exe（`dist\CANBench.exe`），
目标机无需安装 Python。

---

## 一、通道能力

### A · CAN 协议分析
| 能力 | 说明 |
|---|---|
| 适配协议 | `slcan`（USB-CAN-A / CANable）、ECAN-S01 协议模式（13 字节定长帧）、ECAN-S01 透明模式（带帧信息 / 仅数据域两种）、**C3CAN 分析台文本协议（@CAN / !TX）**、自定义 AA/AB 二进制帧、原始字节透传 |
| 报文流 | 时间戳（HH:MM:SS.mmm）、方向 RX/TX、帧类型 STD/EXT/RTR、ID、DLC、HEX、ASCII、重复计数 |
| 过滤 | ID 白名单（逗号分隔十六进制）、关键字搜索（ID 或数据）、收发方向开关 |
| 合并重复 | 同 ID 同数据合并成一行并累计次数，适合看周期报文的稳定性 |
| 应用层解码 | **CANopen**：NMT / SYNC / TIME / TPDO1-4 / RPDO1-4 / SDO 上下行（含命令字与 abort code）/ EMCY 错误码表 / 心跳状态；**J1939**：P/EDP/DP/PF/PS/SA 拆分、PDU1/PDU2 的 PGN 计算、EEC1/EEC2/ET1/CCVS1/Request/TP.CM/TP.DT/DM1（DTC = SPN+FMI+OC+CM） |
| 通用信号 | 无 DBC 时按 u8/i8/u16/i16/u32/i32/f32 自动给出可读字段 |
| 发送 | 任意 ID（11/29 位）、RTR、DLC、8 字节格子编辑器、周期发送（后台线程调度，不卡界面） |
| 预设帧 | 常用帧保存成预设，双击即发；配置随程序保存 |
| 采集 | 暂停 / 清空 / 自动滚动 / 导出 CSV |
| 监测 | 实时帧率曲线、总线负载表盘（按实际位数 / 波特率计算）、错误计数 |
| ID 统计 | 每个 ID 的帧数、平均周期、抖动、速率，并按稳定性判定「周期帧 / 准周期 / 事件帧 / 稀疏」，同时标出哪些数据字节在变——逆向未知协议时一眼看出报文结构和信号位置 |

### B · TTL 串口（3.3V UART，直连单片机）
- 参数：波特率（1200~2 Mbps）、数据位 5~8、校验 N/E/O/M/S、停止位 1/1.5/2
- 分帧：文本行（CRLF/LF/CR/NUL 或自定义结尾）、原始字节流、定界帧（HEAD…TAIL + 校验）、Modbus RTU
- 监视：HEX / 文本双模式，时间戳，发送回显，自动滚动，落盘（.log，带 6 位小数时间戳）
- 发送：文本或 HEX、自动结尾、循环发送、三种快捷指令（PING / 读版本 / Modbus 读）
- 控制线：DTR / RTS 手动拉低、复位脉冲（120 ms）、BREAK（250 ms）—— 可做单片机复位与 Bootloader 进入

### C · RS232（232_T / 232_R，标准电平）
同一套串口引擎，默认 9600 8N1，面板里直接给出 DB9 的 2/3/5 脚与交叉接线说明。
适合工控设备、称重仪表、老式仪器的连续上报或命令应答。

### D · RS485（485A / 485B，差分工业总线）
默认 9600 8N1 + **Modbus RTU 分帧**：自动按功能码推算长度、校验 CRC16、坏帧只丢 1 字节重同步，
因此可以在一条总线上同时看到请求、响应和异常帧。面板给出 A/B 极性、共地与 120Ω 终端电阻的接线要求。

### ECAN-S01 的两个坑（已自动处理）

1. **透明模式默认只吐数据域**。实测模块输出的是「实际 DLC」长度字节（DLC=3 只吐 3 字节），
   而串口流里没有帧边界，所以总线上只要出现一个短帧，后面所有帧都会永久错位。
   打开链路时程序会自动走 `+++` → `AT+MSG=1,1` → `AT+EXAT`，让模块改成
   `[帧信息][帧 ID][数据]` 格式，ID 与 DLC 都能正确解析。
   这一步必须在接收线程启动前同步执行，否则 AT 应答会被 RX 线程读走。
2. **协议不能靠猜**。用 slcan 打 ECAN-S01 会一帧都收不到，还会把 `S6\rO\r` 当数据发到总线上。
   选择协议时状态栏给针对性提示；连上 6 秒仍无数据也会提示检查接线 / 终端电阻 / 波特率。

### 一键识别与后台任务
「一键识别」在后台线程并发试探（4 路并行，每个端口只试 921600/115200/9600 三档），
蓝牙串口直接跳过，单口打开超过 1.5 秒即放弃——整机扫描约 3 秒，界面全程可操作，
再点一次即取消。打开/关闭链路同样在后台线程执行，端口被占用或设备半掉线时
界面不会假死，只会在状态条给出原因。

### 工具台
- **位定时计算**：给定控制器时钟（48M/80M/8M/16M/24M 或手填）与目标速率，枚举全部 BRP/TSeg1/TSeg2，
  按误差与采样点排序给出候选，直接给出推荐值（例：48 MHz / 500 kbps → BRP=6 TSEG1=13 TSEG2=2 SJW=2 @87.5 %）
- **协议解码**：手输 ID + 数据即时解码 CANopen / J1939，看不懂的帧退回通用信号解读
- **帧与校验**：CRC16 Modbus / CRC16 CCITT / CRC8 / XOR / SUM8，附字节序提示

---

## 界面

| | |
|---|---|
| ![CAN](docs/screenshots/01-can.png) | ![ID 统计](docs/screenshots/06-can-idstats.png) |
| CAN 分析台：报文流 + 解码 + 曲线 | 每个 ID 的周期 / 抖动 / 变化字节统计 |
| ![TTL](docs/screenshots/02-ttl.png) | ![RS485](docs/screenshots/04-rs485.png) |
| TTL 3.3V 串口（AT 设备演示） | RS485 Modbus RTU 分帧 |

---

## 二、运行

### 直接跑 exe
```
dist\CANBench.exe
```

### 从源码跑
```powershell
python -m pip install PySide6-Essentials pyserial
python main.py
```

### 重新打包
```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```
产物：`dist\CANBench.exe`（单文件、无控制台、内置图标）。`build.ps1` 会先检查 PySide6 / pyserial / PyInstaller，
再清理 `build`/`dist` 后调用 `CANBench.spec`。国内网络装依赖可加
`-i https://pypi.tuna.tsinghua.edu.cn/simple`。

---

## 三、没有硬件也能试用

每个通道右上角有 **演示数据** 开关：
- CAN：注入一条模拟 500 kbps 总线（EEC1 / ET1 / CCVS1 的 J1939 帧、CANopen 心跳与 SDO、EMCY、自定义帧），
  报文表、解码面板、帧率曲线、负载表盘全部有数据。
- TTL / RS232 / RS485：模拟设备周期上报（传感器文本行 / 称重行 / Modbus RTU 响应），
  发送「AT+VER?」「Modbus 读」会收到对应的应答。

演示源和真实链路走同一条信号路径，因此界面行为与接硬件时一致。

---

## 四、工程结构

```
main.py                    启动器（DPI 感知、样式、图标）
CANBench.spec              PyInstaller 配置（单文件、排除多余 Qt 模块）
build.ps1                  一键打包
assets/app.ico             多尺寸图标
bench/
  theme.py                 色板与全局 QSS（深石墨底 + 通道强调色）
  canbus.py                CAN 传输层：6 种适配协议编解码 + 收发线程 + 周期任务 + 统计
  stats.py                 每个 ID 的周期 / 抖动 / 变化字节统计
  link.py                  串口链路：收/发线程、热插拔、控制线、参数热改
  codecs.py                分帧与校验：Raw / Line / Frame / ModbusRTU / AT + CRC 族
  serialscan.py            端口与协议自动识别（C3CAN / ECAN-S01 / slcan / AT）
  bitrate.py               CAN 位定时求解与总线负载计算
  decoders.py              CANopen / J1939 / DBC 精简信号解码
  demo.py                  演示数据源
  ui/
    widgets.py             卡片、指标、报文表模型、日志台、曲线、仪表盘、字节编辑器
    main_window.py         导航栏 + 页面堆栈 + 状态条 + 配置持久化
    can_page.py            CAN 页面
    serial_page.py         TTL / RS232 / RS485 页面（同一实现，元数据区分）
    tools_page.py          工具台
```

配置保存在 `%APPDATA%\CanBench\config.json`（端口、波特率、发送缓存、预设帧）。

## 五、快捷键

| 键 | 作用 |
|---|---|
| Ctrl+1 … Ctrl+5 | 切换 CAN / TTL / RS232 / RS485 / 工具台 |
| Ctrl+L | 清空当前页面数据 |
| F5 | 暂停 / 继续显示 |
| Ctrl+O | 打开 / 关闭当前通道 |
| Ctrl+C（报文表） | 复制选中行 |

---

## 六、现场接线备忘

**CAN**：分析台 CAN_H → 调试器 CANH，CAN_L → CANL，必须共地；总线两端各 120Ω（合计 60Ω）。
ECAN-S01 出厂是透明模式，串口发的数据进数据域、ID 固定 0；要发任意 ID 需切 `AT+MODE=PROTOL`，
上位机选「ECAN-S01 协议模式」。

**TTL**：TXD→RXD、RXD→TXD、GND 共地，3.3V 电平常识勿直连 5V 器件。

**RS232**：2/3/5，与 9 针对 9 针线缆需交叉；距离 ≤15 m。

**RS485**：A→A(+)、B→B(−)，共地，两端 120Ω；半双工切换由适配器自动完成。

---

## 七、历史脚本

`bench_link.py`、`probe_*.py`、`verify_link.py`、`reverse_test.py`、`can_gui.py` 是前期联调阶段留下的
命令行工具与旧版 Tk 界面，保留用于对照；新界面不依赖它们。联调结论见
[联调测试报告.md](联调测试报告.md) 与 [逻辑分析仪诊断报告.md](逻辑分析仪诊断报告.md)。
