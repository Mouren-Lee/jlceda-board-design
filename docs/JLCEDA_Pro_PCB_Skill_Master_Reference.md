# 嘉立创 EDA 专业版（JLCEDA Pro）硬件与 PCB 自动化设计 Skill 知识库总成

- **文档版本**：V1.4（2026-12-29 V4.1.148 基线更新）
- **实测软件基线**：嘉立创 EDA 专业版 `V4.1.148`（`HALF_OFFLINE` 半离线模式）+ `lceda-pro.exe` CLI + Windows 平台；兼容 `V4.1.140` 与 `V4.1.128`
- **提炼来源**：`USB_TTL_232_485` 四层三合一串口工具板（45 × 32 mm，58 器件 / 38 网络）与 `STM32F103C8T6_MinSys` 最小系统核心板（27 × 53 mm，V1~V3 原理图与四层 PCB 深度审查复盘）全过程提炼的**硬件电路选型隐患、电容直流偏压与 ESR 机理、流经式 TVS 原理图表达、四层 PCB 几何/电磁/DFM/盘中孔防坑铁律、泪滴处理策略及 JLCEDA Pro API 实战避坑经验**。
- **用途**：可直接喂给用于开发 **“嘉立创 EDA 自动画原理图与 PCB Skill”** 的 Agent 作为核心领域规则、工作流 SOP 与 API 护栏知识库。
- **归档说明**：本文为历史总成，不纳入 Agent 默认路由；若与 `references/` 冲突，以 `references/` 为准。过孔尺寸统一按“外径/孔径”阅读。

---

## 目录

1. [Skill 核心架构与安全工作流（半离线闭环流水线）](#第一章skill-核心架构与安全工作流半离线闭环流水线)
2. [元器件选型与电容工程铁律（含 MLCC 封装/直流偏压/耐压/ESR 专题）](#第二章元器件选型与电容工程铁律含-mlcc-封装直流偏压耐压esr-专题)
3. [原理图自动化构建、排版与网表零差异校验](#第三章原理图自动化构建排版与网表零差异校验)
4. [PCB 离线无碰撞布局与可制造性（DFM / 手工焊 & SMT）规范](#第四章pcb-离线无碰撞布局与可制造性dfm--手工焊--smt规范)
5. [纯 135° 走线算法、真差分阻抗与四层电源/地平面拓扑](#第五章纯-135-走线算法真差分阻抗与四层电源地平面拓扑)
6. [死铜孤岛治理（Gerber G36 反解析）与泪滴（Teardrop）专项策略](#第六章死铜孤岛治理gerber-g36-反解析与泪滴teardrop专项策略)
7. [双面功能丝印防遮挡规范与多模态截图视觉终检](#第七章双面功能丝印防遮挡规范与多模态截图视觉终检)
8. [JLCEDA Pro V4.1.148 API 踩坑速查总表与投板出厂 CheckList](#第八章jlceda-pro-v41148-api-踩坑速查总表与投板出厂-checklist)

---

## 第一章：Skill 核心架构与安全工作流（半离线闭环流水线）

### 1.1 为什么必须强制使用 `HALF_OFFLINE`（半离线模式）
- **血泪事故（在线模式假保存）**：在 `ONLINE` 云端模式下，仅调用 `eda.sch_Document.waitForAllDocsConsistent()` **完全不会保存**；即便显式调用 `await eda.sch_Document.save()` 且返回 `true`，官方接口备注亦明示“返回 `true` 未必已完成云端上传/持久化”。实测在 `ONLINE` 模式下一旦遇到大图导出卡死或客户端重启，整页百余条导线可能瞬间回退清零。
- **灾难恢复路径**：若用户在 `ONLINE` 模式下发生丢线，第一时间检查本地自动备份目录：
  `C:\Users\<用户名>\Documents\LCEDA-Pro\online-projects-backup\<工程名>\*.zip`（内含各历史时刻的 `SCH_PAGE` 与 `WIRE` 数据）。
- **Skill 强制铁律**：
  1. 启动前先执行 `lceda-pro.exe mode query`，确保处于 **`HALF_OFFLINE`** 模式，并以本地 `.eprj2` / `.eprj3` 工程作为唯一事实源；
  2. 每次写操作前先在文件系统级备份 `.eprj2` 文件或整个 `.eprj3` 工程目录（如 `backup/<project>_before_<step>.eprj2` 或同名目录）；
  3. `.eprj2` 本质是 **SQLite 3 数据库**（绝非 ZIP），只读核查可用 `sqlite3.connect('file:...?mode=ro', uri=True)`；`.eprj3` 是索引 + 源文件记录流，可只读审计，但本 Skill 的变更统一经由 EDA API 并调用 `await eda.sch_Document.save()` / `await eda.pcb_Document.save()`；
  4. `save()` 返回 `true` 后，必须在外部用 `os.stat` 核对磁盘 `.eprj2` 或 `.eprj3` 源文件的 `st_mtime` 与 `st_size` 确实更新，且在 `eda.dmt_EditorControl.getSplitScreenTree()` 中确认所有图页 `isUnSaved === 0`（注：若用户从欢迎页手动点击打开工程导致 `session list` 中 `origin: "user", path: null`，建议通过 `lceda-pro.exe open --path <绝对路径.eprj2|.eprj3>` 绑定确切磁盘路径）。

### 1.2 “离线几何计算 → 数学不变量 100% 通过 → 一次性批量注入”架构
不要让 Agent 一边调 EDA API 一边试错挪线！嘉立创 IPC 单次调用有数毫秒开销且画布中途状态极易残留脏图元。**标准 Skill 应当采用“Python 离线求解 + JS 幂等全量刷入”双层架构**：
1. **读取快照**：用 1 次 `invoke` 导出当前画布所有器件、封装 `fullBBox`、全部焊盘精确坐标/网络/层属性至本地 JSON；
2. **Python 离线规划与全量几何断言**：在 Python 内完成元件布局碰撞检测、电源平面多边形拓扑间距断言、纯 135° A* 走线与 5 大几何不变量核验（耗时仅 `5~20 秒`）；只有当所有错误计数严格为 **`0`** 时才输出 `verified_plan.json`；
3. **JS 幂等注入与保存**：JS 脚本先清空旧走线/旧铺铜/旧自定义文本（保留板框 `layer === 11` 与固定连接器），再按 `verified_plan.json` 批量创建过孔、走线、禁铺区、覆铜、阻焊环与丝印，执行 `rebuildAllCopperRegions()` + `save()`；
4. **独立会话终检与 Gerber 反解析**：在新的 `invoke` 中切到多层板 DRC 规则跑 `checkDetailed()` + `getRatlines()` + 导出真实 Gerber ZIP，用 Python 解析 `G36..G37` 多边形确认 0 孤岛，最后导出分层渲染图做多模态视觉复查。

### 1.3 Windows CLI 调用与 PowerShell 传参护栏
- **命令行长度上限**：不要用 `lceda-pro.exe invoke --args "<几十KB的JSON>"` 传布局或走线数据，极易撞上 Windows 命令行长度上限被截断。应由 Python 直接把 JSON 渲染进临时 `.js` 文件顶部（`const plan = {...};`），再用 `lceda-pro.exe invoke --session <sid> --code-file <script.js> --timeout 120000` 执行。
- **避免内联复杂引号**：在 PowerShell 或 `fastsh` 中内联 `python -c "..."` 极易因双引号/反斜杠触发解析错误，所有检查与生成逻辑一律写成独立 `.py` / `.js` 脚本文件执行。

---

## 第二章：元器件选型与电容工程铁律（含 MLCC 封装/直流偏压/耐压/ESR 专题）

开发画板 Skill 时，Agent 不能只会“把线连通”，必须内置老硬件工程师的**物理器件选型与降额审查规则**：

### 2.1 MLCC 多层陶瓷电容的封装选择与“直流偏压衰减（DC Bias Derating）”铁律
**典型问题**：为什么板上 17 颗 `100nF` 全用 `0603`，而 `VBUS` 入口电容 `C2` 与 `+5V` 主母线储能电容 `C4`（均为 `10µF`）必须升一档选用 **`0805` 封装 / `25V` 耐压**（如三星 `CL21A106KAYNNNE`，立创基础库 `C15850`），不能为了统一封装全改成 `0603 10µF`？

1. **核心机理——直流偏压容量暴跌（Class II X5R/X7R 铁电介质饱和）**：
   - 二类陶瓷电容的实际有效容量随介质层内部直流电场强度 $E = V_{\text{DC}} / d$ 增大而急剧下降。封装越小，单层介质厚度 $d$ 越薄，衰减越剧烈。
   - **反面教材（`0603 10µF`）**：市面常规 `0603 10µF` 额定耐压多为 `6.3V` 或 `10V`。一旦工作在 **`5V` 直流电源轨**上，其实测有效容量会直接缩水 **60% ~ 75%**，只剩 **`2.5 ~ 4.0 µF`**！
   - **正确选型（`0805 10µF / 25V`）**：大一档封装允许更厚的介质层与 `25V` 高额定耐压（5 倍电压裕量），在 `5V` 直流偏压下衰减极小，仍能实打实保留 **`7 ~ 8 µF` 以上**的真实有效储能容量，稳压与抗负载阶跃能力高出 2~3 倍。
2. **USB 热插拔 LC 振铃抗浪涌要求**：
   - USB 接口入口存在长线缆寄生电感（约 `0.5 ~ 1.5 µH`）。当带电快速插拔 Type-C 线时，$L_{\text{cable}}$ 与输入陶瓷电容发生欠阻尼串联谐振，瞬间电压尖峰可冲至 **`8V ~ 12V`**（接近 `2 × VBUS`）。
   - `0603` 的 `6.3V/10V` 耐压长期处于过压击穿临界点，极易微裂纹漏电甚至短路烧毁上级电脑 USB 口；`0805 / 25V` 则拥有充裕的安全边际（同时注意 USB 2.0 规范要求设备 `VBUS` 直接并联容值控制在 **`1 ~ 10 µF`** 以内，避免浪涌电流过大触发主机限流，更大容量应放在限流开关/磁珠之后）。
3. **小容量高频去耦 vs 大容量储能的分工准则（写进 Skill 规则）**：
   - **高频去耦（`10nF ~ 100nF`）**：优先选 **`0402 / 0603`、`50V X7R`**（如 `C14663`）。小封装焊盘间距短、安装回路寄生电感（ESL）更低，高频退耦阻抗更小；且 `50V` 高耐压在 `3.3V`、`5V` 乃至 RS-232 电荷泵 `±10V` 倍压引脚上可全板通吃，大幅精简 BOM 种类。
   - **母线储能（`4.7µF ~ 22µF`）**：`5V` 轨至少选 **`0805`（耐压 `≥ 16V~25V`）**；`12V` 轨至少选 **`1206`（耐压 `≥ 25V~50V`）**；严禁按“标称耐压刚够工作电压”去选最小封装 MLCC！

### 2.2 传统 LDO（如 `AMS1117`）输出电容 ESR 稳定窗口与钽电容极性陷阱
- **自激振荡风险**：`AMS1117-3.3` 等经典 NPN 调整管 LDO 的内部补偿依赖输出电容具备 **`0.3 Ω ~ 5 Ω` 的等效串联电阻（ESR）** 来产生左半平面零点维持相位裕度。若输出端全部换成超低 ESR（`< 10 mΩ`）的大容量 MLCC，特定负载下极易引发几十 kHz 的环路自激振荡！
- **Skill 选型规则**：
  - 若选用 `AMS1117`，输出端应搭配一颗 **`10µF~22µF / 16V` 钽电容**（如 `TAJA106K016RNJ` `C7171`，自带合适 ESR）并联一颗 `100nF` 高频陶瓷电容；若想全板纯 MLCC 无钽电容，则应在选型阶段直接改用原生支持低 ESR 陶瓷电容的现代 CMOS LDO（如 `ME6211 / XC6206 / TLV75533 / RT9013`）。
  - **钽电容极性丝印强警示**：贴片钽电容封装上**带横杠色带的一端是正极（`+`）**，与贴片二极管/LED 阴极标线**完全相反**！钽电容一旦焊反通电即会冒烟起火，PCB 丝印必须留出清晰 `+` 号且在焊接文档中重点提示。

### 2.3 对外电源排针“真·防倒灌” vs 单管 P-MOS“假防倒灌”陷阱
- **致命设计误区**：很多参考图用单颗 P-MOS（如 `AO3401A`，`S` 接板内 `+5V/+3V3`、`D` 接对外排针）声称“防倒灌”。实际上 P-MOS 寄生体二极管**阳极在 `D`（外部排针）、阴极在 `S`（板内电源轨）**：
  1. 本板未插 USB、外部目标板带正电接入排针时，电流直接顺体二极管正向毫无阻碍地倒灌进整板；
  2. 本板插着 USB（P-MOS 沟道导通）时，若外部 `5V/12V` 误触本板 `3.3V` 排针，沟道双向导通，高压直接灌入烧毁全板 3.3V 芯片。
  3. 甚至普通单向配电开关（如 `MT9700 / SY6280`）也**只在 `EN=0` 关断态防倒灌**，`EN=1` 导通态依然无法阻断外部高压倒灌！
- **Skill 标准方案**：凡工具板对外输出供电引脚，一律优先选用**内置实时反向电压比较器的真·防倒灌限流配电开关**（如 **`TPS2553DBVR`** `C55266` 或国产 Pin-to-Pin **`SGM2553YN6G/TR`**，`SOT-23-6` 大脚距手焊友好）。无论 `EN` 状态如何，只要 $V_{\text{OUT}} - V_{\text{IN}} > 135\text{ mV}$ 即在微秒级主动关断；`ILIM` 脚接 `100kΩ 1%` 到地，按公式：
  $$I_{OS\text{nom}} = \frac{23950}{R_{\text{ILIM}}^{0.977}}$$
  可将短路电流精准锁在 **`~266 mA`**，短路自恢复且绝不拖垮电脑 USB 口。

### 2.4 多接口合路、跳线脱落防锁死（Fail-Safe）与 Type-C CC 规范
1. **跳线帽脱落防连带锁死**：当多路接收信号（RS-485 / RS-232 / UART）合路进主控 `RXD` 时，任何一路的空闲上拉电阻（如 `UART_RX` 上拉 `R7`）**必须接在常驻固定电源轨（`+3V3`）**，严禁接在可被跳线帽断开且带下拉电阻的 `VIO` 轨上——否则一旦跳线帽脱落，`VIO=0V` 会将 `RXD` 拉死在低电平长 Break 态，导致其余所有接口同步瘫痪。
2. **肖特基二极管线与合路的速率 vs 容限平衡**：采用 `BAT54TW` 多路肖特基隔离合路时，总寄生电容约 `45 pF`。`10kΩ` 上拉上升沿约 `1.0 µs`（`≥ 921600 bps` 易丢包），但上拉过小又增大正向压降 $V_F$ 挤压 $V_{IL\max}=0.8\text{ V}$ 容限；推荐上拉取 **`4.7kΩ`**，或对 `2 Mbps+` 高速场景直接同封装（`SOT-363-6`）升级为 **`74LVC1G11`**（3.3V 供电、输入 5.5V 耐压三输入与门推挽输出）。
3. **Type-C 母座 C-to-C 线取电铁律**：16P/8P Type-C 母座的 `CC1 (A5)` 与 `CC2 (B5)` **必须各自独立接一颗 `5.1kΩ` 电阻到地**，严禁短接共用一颗电阻，否则带 E-Marker 芯片的 C-to-C 数据线将拒绝输出 5V。

### 2.5 MCU 最小系统与通用核心板六大硬件防坑铁律（STM32 实战提炼）
1. **`BOOT0` 严禁 `0 Ω` 硬短接 `+3V3`**：STM32 `BOOT0` 内部复用高压编程/测试电路（ST `AN2586`），跳线高电平侧**必须串接 `10 kΩ` 限流电阻**防上电浪涌与 ESD 闩锁击穿；`PB2 (BOOT1)` 若弱下拉并同时引出排针，须注明 `BOOT0=1` 串口 ISP 期间排针端禁接外部强上拉。
2. **晶振负载电容匹配公式与临界跨导 $g_{m\text{crit}}$ 校验**：严禁不查料号规格盲目给 `8 MHz` 套 `20 pF`、给 `32.768 kHz` 套 `12 pF`！必须读取立创属性 `Load Capacitance (CL)` 与 `ESR`，按 $C_{1,2} = 2(C_L - C_{\text{stray}})$（$C_{\text{stray}} \approx 3\sim 5\text{ pF}$）计算，并核验 $g_{m\text{crit}} = 4 \cdot \text{ESR} \cdot (2\pi f)^2 \cdot (C_0 + C_L)^2$（如 STM32F103 HSE 要求 $g_{m\text{crit}} \le 1.0\text{ mA/V}$，优选 `ESR ≤ 60~80 Ω`、`±10 ppm` 的 4 脚金属壳接地基础库晶振如 `C9002 8MHz 12pF` 配 `15~18 pF`；LSE 严选 `CL = 6~7 pF` 晶振配 `6.8~8.2 pF`）。
3. **低速 `32.768 kHz` LSE 引脚（`PC14/PC15`）隔离与备份域规范**：LSE 驱动功率 `< 1 µW`，**严禁既焊晶振又直接长线引出扩展排针**（去排针支路须串 `0 Ω` 默认 DNP 选择电阻隔离）；若焊有 RTC 晶振，推荐 `VBAT` 经 `BAT54C` 共阴双肖特基合路 `+3V3` 与外接电池脚；`PC13~PC15` 备份域引脚最大源/灌电流仅 `±3 mA`。
4. **多电源入口防倒灌与 PTC 预算自洽**：核心板同时含 USB `VBUS`、排针 `+5V/+3V3`、`SWD +3V3` 时，`VBUS → PTC → +5V` 之间必须串接低压降肖特基（如 `B5819W / SS14 C8598`）防外部 `5V` 倒灌电脑主板；上游 PTC 保持电流 $I_{\text{hold}}$（推荐 `500 mA`）必须与 `Notes` 标注的整板连续输出能力自洽（严禁 `300 mA` PTC 配 `800 mA` 备注）。
5. **`3.3V` 低压轨 LED 正向压降 $V_F$ 陷阱**：翠绿（`525 nm`）/蓝/白光 InGaN LED 标称 $V_F \approx 3.1\text{ V}$，挂 `+3V3` 配 `1 kΩ` 仅剩 `0.2 mA` 微弱电流；`+3V3` 轨优先选 $V_F \approx 1.8\sim 2.1\text{ V}$ 的黄绿（`C72043`）/红/橙/黄光 LED，或将翠绿灯限流降至 `220~330 Ω`。
6. **原生 USB Full-Speed 与多脚排针地回流比**：`D+` `1.5 kΩ` 死接 `+3V3` 时须提示固件拉低 `PA12 ≥ 20 ms` 软重枚举；对外 `20P` 排针严禁 `0` 根 `GND`（每 `8~10` 信号至少配 `1~2` 根 `GND`），`SWD` 推荐在 `SWCLK/SWDIO` 间夹 `GND`。

### 2.6 通用中低速嵌入式五大扩展子系统铁律（宽压/锂电/总线/模拟/功率驱动）
1. **工业 `12V / 24V` 输入与单节锂电路径管理**：`> 12V` 高边 P-MOS 防反接必须在 `S-G` 并 `10~12V` 稳压管防 `24V` 击穿栅极；`12V` 选 `SMBJ15A`、`24V` 选 `SMBJ28A/30A`（禁选 `SMBJ24A`）并配 `≥ 40V` Buck + 铝电解电容阻尼热插拔两倍压谐振；锂电采用 `AO3401A + SS14 + G极下拉` 电源路径管理防边充边放，后级配 `< 200 mV` 低压差 CMOS LDO（禁用 `AMS1117`）。
2. **通用通信总线（`I2C / SPI / RS-485 / CAN / WS2812`）**：`I2C` 必配 `2.2~4.7 kΩ` 上拉；多从机 `SPI` 每个 `CS` 必加 `10~47 kΩ` 上拉防复位高阻冲突；`CAN` 注意 `5V` 收发器 `RXD` 电平兼容（3.3V 优选 `SN65HVD230 / TJA1051T/3`），`120 Ω` 终端串跳线帽可拆卸；`3.3V` 驱 `5V WS2812B` 加 `74HCT1G125` 抬升电平。
3. **传感器模拟前端与 ADC 采样**：带模拟复用的非 `FT` 引脚（耐压 `≤ 3.6V`）严禁直入 `5V / 4.2V`；`> 10 kΩ` 高阻分压进 SAR ADC 必须紧贴并联 `10~100 nF` 电荷桶采样电容；毫欧检流电阻执行内侧中心对称引出的开尔文（Kelvin）四线采样。
4. **感性负载续流、逻辑电平 MOS 与强弱电隔离**：继电器/电磁阀/电机/电磁蜂鸣器两端必并反向续流二极管；`3.3V` 直驱 MOS 必选 `V_GS = 2.5V/3.3V` 低阻逻辑电平管（如 `AO3400A`）+ 栅极串阻 + `G-S` 下拉防复位暴走；光耦隔离两侧电源与地（`GND` vs `ISO_GND`）必须 100% 独立，AC 220V 强弱电保持 `≥ 6~8 mm` 爬电距离并开铣槽。
5. **主流无线/MCU 特例与立创基础库优先**：`ESP32-C3/S3` 的 `EN` 必加 `10kΩ + 1µF` RC 延迟且电源留 `≥ 500 mA` 峰值、核对 Strapping 脚；`FPC` 排线座双重核对上接/下接镜像脚序；阻容/分立/LDO/晶振优先选嘉立创 **`Basic Part` 基础库**免 SMT 换料费。

---

## 第三章：原理图自动化构建、排版与网表零差异校验

### 3.0 模块化分区版面架构与“三级连线”强制铁律（防止 Agent 偷懒画成满屏短桩飞标！）
> **真实反面案例警示**：若只给 Agent 提供底层连线 API 而不强制规定原理图版面架构，模型（尤其轻量/Flash 模型）极易偷懒把整张图所有器件硬塞在默认 A4 页内，给全部一两百个引脚各拉一根 `20` 单位孤立短桩贴上 `"GND"` / `"+3V3"` 文字标签——既无功能分区框，也无任何真实电路连线与电源/地符号，还会导致阻容参数文字（`10uF / 5.1kΩ`）压在下方导线上。

1. **图幅自动升幅阈值（`≥ 20` 颗器件强制扩 A3）**：
   - 凡总器件数 `≥ 20` 颗、或含 `≥ 32` 脚 MCU、或含双排引出排针、或功能区块 `≥ 5` 个，开工第一步必须用 `DMT_Schematic.modifySchematicPageTitleBlock(undefined, { Size: { showTitle: false, showValue: false, value: "A3" } })` 正式接口改图幅，并回读实际图框 BBox 断言（V4.1.148 实测 `1655×1170`，旧版可能为 `1650×1170`）；禁止只改图框属性文字。
   - 右下角标题栏宽约 `670`、高 `200`，先按 `titleBlock.x0 = pageW - 670` 扣除标题栏，再划分功能区；Notes 框放在标题栏左侧，底带分区不得跨过 `x0 - 25`，避免说明区域与标题栏重叠。
2. **彩色圆角虚线功能分区框 + 编号粗体标题 + 底部设计备注框（必画）**：
   - 按信号流（左→右、上→下：输入与 ESD → 电源滤波与稳压 → 主控核心 → 时钟/复位/通信外设 → 状态指示灯/引出排针 + **底部独立的 `使用说明与设计备注 (Notes)` 框**）划分为 2~4 行对齐区块；
   - 分区框调用 `eda.sch_PrimitiveRectangle.create(x, topY, w, h, 6, 0, color, null, 1, 1 /* 虚线 */, 0)` —— **注意 `topY` 是矩形顶部左上角 Y，框体向下覆盖 `[topY - h, topY]`**，框内四周留 `≥ 25~35` 单位内边距；
   - 模块标题调用 `eda.sch_PrimitiveText.create(x + 4, topY + 6, title, 0, color, null, 13, true, false, false, 0)`；设计备注框内用字号 `11` 写清供电预算/限流值、跳线/BOOT 档位定义与接口线序说明。
3. **三级连线分层铁律（严禁全图短桩 + 纯文字电源飞标）**：
   - **第一级（同分区内部电路 → 正交绿线直连）**：同框上下游器件（如 `USB1→ESD`、`VBUS→保险丝→磁珠→LDO→滤波电容`、`晶振↔负载电容`、`复位按键↔RC`、`LED↔限流电阻`）必须用导线直接连通；内部无标号局部网在一段主导线传 `netName` 并隐藏其 `Name` 属性文字；
   - **第二级（全局电源与地 → 强制使用标准 `Power` 横杠与 `Ground` 接地符号）**：`GND / +3V3 / +5V / VBUS / VDDA` 严禁用纯文本 `NetLabel` 代替！**调用 `createNetFlag` 前必须先执行 `setNetFlagComponentUuid_Power(DEV_PWR)` 和 `setNetFlagComponentUuid_Ground(DEV_GND)` 绑定离线库 32 位持久 UUID**，再用 `createNetFlag("Power" | "Ground", net, x, y, 0, false)` 放置；
   - **第三级（跨分区信号与多脚排针引出 → `25~35` 单位水平引线 + 单端对齐 `NetLabel`）**：仅跨功能框传递的信号/GPIO 总线才使用 `NetLabel`。
4. **抗交叉排版、全器件属性避让、离线六大硬断言与 PNG 视觉门禁**：
   - **左→右顺向信号流与零穿母线**：左侧输入口若默认符号引脚朝左（如 `C165948`），必须设 `mirror = true` 使引脚朝右顺向进 ESD；同一电源框上下两排电路中心距须 `Δy ≥ 145~165`，严禁上排电容 `GND` 竖线刺穿下排 `+3V3` 水平母线；`Power/Ground` 符号前必须带 `Δy ≥ 15~20` 竖直引线，排针严禁跨中间信号脚拉竖线桥接 `GND`；同区已直连网络禁止重复贴双 `NetLabel`，集中放置的 MCU 去耦电容组须加目标引脚副标题。
   - **全品类器件位号避让（严禁漏掉 `SW/JP/Y`）**：并联去耦电容竖直并排（`Δx ≥ 45~55`），水平叠放阻容 `Δy ≥ 55~65`；除阻容外，**四脚开关 `SW`、跳线 `JP`、晶振 `Y` 等紧凑器件也必须显式把位号/型号移至无出线侧空白区**（防止出现 `"1SW1 2"` 位号夹死在顶部引脚号之间）。
   - **流经式 TVS（如 `USBLC6-2SC6`）`IN/OUT` 分段命名、严禁外绕大环旁路线**：左侧输入脚（Pin 1/3）必须命名为 `USB_DM_IN / USB_DP_IN`（仅连接连接器→TVS 输入），右侧输出脚（Pin 6/4）命名为 `USB_DM / USB_DP`（进后级串阻/MCU），利用芯片内部直通金属轨强制浪涌先经 TVS；**绝不可**在符号外围再画两条长导线把 Pin 1-6、Pin 3-4 外绕一圈短接（既破坏流经式语义，又造成大环冗余）。
   - **连接器地脚就地挂 `Ground` 符号、LDO 与 MCU 电容副标题分离**：Type-C 等连接器两侧的 `GND / SHIELD` 引脚应各自拉 `15~25` 单位短线就地挂 `Ground` 符号，**禁止绕过器件底部/顶部拉 U 型大环并线**（极易擦碰 `CC` 下拉电阻文字）；LDO 输出稳压电容组（如 `10µF + 22µF + 100nF`）与 MCU 各 `VDD` 引脚高频去耦电容组（`4 × 100nF`）必须分列或分别标注副标题，严禁把 LDO 大电容混标进“紧贴 U1 VDD 引脚”副标题内。
   - **硬件审查门禁前置 + 离线六大硬断言 + 8 项 PNG 目检**：严禁带着未修复的电气选型隐患（如不匹配晶振 $C_L$、`BOOT0 0Ω` 直连 `+3V3`、`PC14/15` 未隔离直出排针、`3.3V` 轨高 $V_F$ 翠绿灯）直接冻结网表进入 PCB！除连通完备、零擦碰异网引脚、零异网平行重叠外，**必须断言① 零同网共线折返重叠、② 零度 1 悬空过冲残桩（消除浮空黄点）、③ 阻容/电源/跳线/排针区内 0 处异网正交十字交叉**，并在进入 PCB 前导出 `2000~2200 px` 宽原理图 PNG 完成 8 项多模态目视复检。

### 3.1 API 选用护栏：禁用 `sch_SourcePrimitive*`，全面采用 `sch_Primitive*`
- 在半离线 CLI 注入下，`eda.sch_SourcePrimitive*`（`update / add / removeNetLabel`）底层异步桥接极易无响应挂死至 `REQUEST_TIMEOUT`。
- **统一使用毫秒级稳定的底层图元 API**：
  - 器件：`eda.sch_PrimitiveComponent.create / createNetFlag / modify / get / getAll / getAllPinsByPrimitiveId / delete`
  - 引脚：`eda.sch_PrimitivePin.modify`
  - 导线：`eda.sch_PrimitiveWire.create / delete / getAll`
  - 网络标号与属性：`eda.sch_PrimitiveAttribute.createNetLabel / modify / getAll / get`
  - 分区框与说明文字：`eda.sch_PrimitiveRectangle.create`、`eda.sch_PrimitiveText.create`

### 3.2 器件创建与全局电源/地符号 UUID 陷阱
1. **`lib_Device.search` 必传分页参数**：裸调 `eda.lib_Device.search("TPS2553")` 会触发全量检索导致 **30s 超时**；必须传 `(query, undefined, undefined, undefined, 5, 1)`。
2. **`sch_PrimitiveComponent.create` 严禁传 16 位短缓存 UUID**：从已有画布器件回读的 `component.uuid` 往往是 16 位工程内部短 ID，传给 `create` 会直接挂死 **120s**！创建新器件前必须现用 `lib_Device.search("Cxxxx", undefined, undefined, undefined, 3, 1)` 获取完整的 **32 位云端 `{ uuid, libraryUuid }`** 再创建。
3. **半离线内置电源/地符号持久 UUID**（系统离线库 `libraryUuid: "0819f05c4eef4c71ace90d822a990e87"`）：
   - **`Power`（`+5V` / `+3V3` 等通用，自动显示传入的网络名）**：`uuid: "c19033e4f560428090e4fc097513e5e3"`（引脚朝下 `270°`）
   - **`Ground`（`GND`）**：`uuid: "9a64ac5790a940f7ae40fc736dc6faff"`（引脚朝上 `90°`）
   - *注：不要调用 `initUuid()`（半离线会超时）；不要删除用户拖放的临时电源符号后再引用其临时 UUID（会报“获取器件详情失败”）。*

### 3.3 坐标系、旋转、镜像与 NC 引脚翻转陷阱
1. **原理图坐标系（Y 轴向上为正）**：
   - `rot = 90`（逆时针 90°）：引脚相对偏移 `(lx, ly) → (-ly, lx)`
   - `rot = 180`：`(lx, ly) → (-lx, -ly)`
   - `rot = 270`（顺时针 90°）：`(lx, ly) → (ly, -lx)`
   - **极性器件反例**：部分极性电容符号在 `rot = 0` 时 Pin 1(`+`) 在右、Pin 2(`-`) 在左，与无极性阻容相反！
   - **保留原 `mirror` 状态**：调用 `modify` 移动已有器件时，切勿无脑批量传 `mirror: false`（会把原本 `mirror: true` 的 LDO 如 `U6` 输入输出脚左右反置）。
   - **连线前强制引脚坐标硬断言**：所有器件摆位完成后、画第一根线前，必须遍历 `getAllPinsByPrimitiveId(id)` 与规划引脚坐标逐一核对（误差 `< 0.1`），不匹配立即中止！
2. **`sch_PrimitivePin.modify` 标记 NC 的 Y 坐标取反 Bug**：
   - 仅传 `modify(pinId, { noConnected: true })` 会触发内部 Bug 将引脚相对 Y 坐标直接正负取反（如 `330 → -330` 飞出芯片框外）！
   - **正确写法**：必须显式带回该引脚当前坐标：`await eda.sch_PrimitivePin.modify(pinId, { x: pin.x, y: pin.y, noConnected: true })`。

### 3.4 导线、网络标签排版与网表验收铁律
1. **`Wire.create` 格式与 T 型交点切分**：
   - `eda.sch_PrimitiveWire.create([x1, y1, x2, y2], net)` 必须是**一维四元数组**（传 `[[x1,y1],[x2,y2]]` 直接抛错）。
   - 不同网络十字跨线只要交点不是任一线段端点即不会短接；**同网络 T 型汇合处必须将长导线在交点处切分为端点严格重合的两段**。
   - **5 单位栅格对齐**：所有引脚、导线端点、`NetFlag`、`NetLabel` 坐标必须满足 `x % 5 === 0 && y % 5 === 0`，否则 `sch_Drc.check()` 会报 `NETOBJECTONGRID` 告警。
2. **`NetLabel` 排版与防文字倒置**：
   - `sch_PrimitiveAttribute.delete()` 源码恒返回 `false`（无效）；删除父导线 `sch_PrimitiveWire.delete(wireIds)` 时其挂载的 `NetLabel` 会一并自动删除。
   - **向左延伸的水平标签严禁设 `rotation: 180`**（会把文字上下颠倒）！正确做法是保持 **`rotation: 0, alignMode: 9`**（右对齐向左延伸），向右延伸用默认 `rotation: 0, alignMode: 3`；竖直向下导线末端用 `rotation: 90, mirror: true`（存为 `alignMode: 1`）使文字顺竖线排布不横切水平线。
   - **同区直连导线保留自定义网络名且不显冗余文字**：在主导线创建时传入 `netName`，随后找到该导线的 `key === "Name"` 子属性设为 `{ valueVisible: false }`，既避免图面文字堆叠，又防止导出网表退化为 `$1Nxxxx` 匿名网。
   - **属性挪位持久化**：`sch_PrimitiveAttribute.modify` 批量并发调用易丢失，关键位号/型号挪位需逐个 `modify` + `waitForAllDocsConsistent`。
3. **唯一可信的网表校验方式**：
   - **`eda.sch_Netlist.getNetlist()` 已废弃**（返回空串）；`Protel2` 文本网表存在严重缓存滞后。
   - **唯一标准**：`save()` 落盘后，在**下一次独立 `invoke`** 中调用 `await eda.sch_ManufactureData.getNetlistFile("netlist", "JLCEDA")` 解析 JSON 中每个器件 `pinInfoMap[].net`，核对网络总数、已连引脚数、NC 引脚列表与预期网表 **0 差异**，且 `await eda.sch_Drc.check(false, false, true)` 返回 `[]`、`checkComponentOverlaps` 返回 `[]`。（注：同一次 `invoke` 刚大批改完立刻查 DRC 可能读到未刷新的编译缓存而误报全图 `CHECKFLOATPIN`）。

---

## 第四章：PCB 离线无碰撞布局与可制造性（DFM / 手工焊 & SMT）规范

### 4.0 空白 PCB 从零初始化（2/4 层自适应叠层、板框绘制与负 Y 坐标系陷阱）
1. **2 层 vs 4 层自适应正片叠层**：含细间距 MCU、差分总线、DC-DC+ADC 或无线模组优先推荐 4 层（`setTheNumberOfCopperLayers(4)`，启用 `L15/L16` 保持 `'SIGNAL'` 正片层以支持 `Pour.create`）；简单传感器/按键/继电器板或降本双面板设 2 层（`setTheNumberOfCopperLayers(2)`，底层死守 `≥ 75%` 连续 `GND` 覆铜，底层短跳线 `≤ 10~15 mm` 两侧加顶层回流地桥缝合，DRC 匹配双层规则）。注：`getAllLayers()` 返回含停用层，须过滤 `type === 'SIGNAL' && layerStatus === 1`。
2. **板框层（`layer = 11`）绘制与负 Y 坐标铁律**：板框层不支持 `pcb_PrimitiveLine.create`，必须用 `pcb_PrimitivePolyline.create('', 11, eda.pcb_MathPolygon.createPolygon(['R', 0, 0, W, H, 0, R]), 8, false)`；且 `(0, 0)` 为**左上角**、Y 轴向上为正，**板内合法坐标区间为 `x ∈ [0, W]`、`y ∈ [-H, 0]`（Y 全为负数！）**。
3. **SMT 单面经济贴装优先与电源树空间顺向紧邻铁律**：
   - **单面贴装降本**：若无极端尺寸限制，全部贴片阻容、ESD、LDO 与主控芯片必须**统一摆放在顶层（`L1`）**，避免将几十颗 `0603/SOT` 翻到底层触发嘉立创双面 SMT 贴片费翻倍（仅超高密度手工焊小板才采用双面布局）。
   - **电源树空间顺向紧邻（严禁输入口与 LDO 南北颠倒）**：`USB/DC 输入口 → 保险丝/防倒灌管 → 输入滤波 → LDO/Buck` 必须在板同端顺向紧邻布置，严禁把 `USB1` 放在板顶而把 `AMS1117` 放到 35 mm 外的板底，导致 `+5V` 以 `16 mil` 细线跨全板绕行 `90 mm+`！

### 4.1 强制导入变更与焊盘尺寸/通孔判定三大高危陷阱
1. **同步网表按版本调用**：第一个参数是原理图 UUID，不是 PCB UUID；同 Board 关联原理图可省略。V4.1.140 及更早必须调用 `await eda.pcb_Document.importChanges(undefined, true)`（省略第二个参数会进入交互确认或静默不导入）；V4.1.148 已移除 `force` 并始终自动全量导入，应调用 `await eda.pcb_Document.importChanges()`。跨版本脚本先读 `eda.sys_Environment.getEditorCurrentVersion(true)` 判断是否 `>= 4.1.148` 再分支。
2. **`pcb_PrimitivePad.getAll()` 三大核心陷阱（不处理必短路！）**：
   - **无 `.component` 字段**：通过 `pad.parentPrimitiveId` 或 `String(pad.primitiveId).startsWith(comp.primitiveId)` 映射父器件；
   - **严禁用 `bool(pad.hole)` 判通孔**：`SOT-89` 等顶层贴片散热大焊盘（`layer: 1`）带残留默认 `hole` 字段，**判断真实通孔的唯一准则是 `pad.layer === 12`（Multi-Layer）**；
   - **圆形通孔 `["ELLIPSE", 1.7, 66.9]` 假宽度陷阱 + 背面镜像回读**：JLCEDA 中大量排针圆形通孔的 `pad.pad[1]` 返回内部枚举码 `1.6/1.7` 而非真实宽度！**解析障碍物时必须加护栏 `if (w0 < 10.0 && pad.layer === 12) w0 = h0 = Math.max(w0, h0, 63.0)`**（否则布线器会把 `66.9 mil` 大焊盘当 `1.7 mil` 细缝直接穿线短路！）；贴片焊盘在 `rot % 180 ≈ 90` 时宽高对调，且背面（`layer = 2`）器件落位 `save()` 后必须重新 `getAll()` 回读实测焊盘世界坐标，禁止手算背面镜像偏移。

### 4.1b 晶振时钟、细间距 LQFP/QFN 扇出、DC-DC 热环路、模拟域与定位孔规范
1. **晶振（8MHz / 32.768kHz）与负载电容同层 0 过孔铁律**：晶振与全部匹配负载电容**必须同时位于顶层 `L1`** 且紧贴主控时钟脚（`≤ 8~10 mm`），按“MCU 脚 → 晶振 → 外侧负载电容”同层短直走线，**严禁把晶振放顶层、负载电容翻到底层靠多颗过孔上下穿层**！晶振正下方表层及背面投影区禁穿任何其他信号线，外围用 `GND` 线 + 地过孔环形包地并设 `NO_POURS`。
2. **`0.5 mm (19.68 mil)` 细间距 `LQFP / QFN` 扇出**：相邻焊盘净空仅 `~8.5 mil`，严禁盘间穿线；出线线宽缩至 **`6 ~ 7 mil`**，沿焊盘长轴正交笔直拉出 **`25 ~ 35 mil`** 离开焊盘阵列后再做 `135°` 折弯扇出或加粗；无底盘 `LQFP` 可在中心空白腹地排布去耦过孔并内外双向扇出。
3. **DC-DC 开关电源、模拟域（`VDDA`）、开尔文采样与强弱电隔离**：DC-DC 输入电容与开关脚热环路面积最小化，`SW` 铜皮短小紧凑，`FB` 反馈线远离电感/SW 从输出电容后端取样，非屏蔽电感下方表层 `NO_POURS`；`VDDA` 磁珠后滤波电容紧贴引脚（`< 2 mm`），**严禁割裂主 `GND` 平面（分区不割地）**；检流电阻从焊盘内侧中心对称引出开尔文差分线；功率线按载流加宽（`1A ≥ 35~40 mil`，单颗外径 24 / 孔径 12 mil 过孔按 `0.5~0.8A` 多孔并联）；光耦下方全铜层 100% 禁铺净空，AC 220V 爬电距离 `≥ 6~8 mm` 并开铣槽。
4. **定位孔、板边连接器悬出与内电层独立内缩多边形（20H 铁律）**：`M2/M2.5/M3` 钻孔 `2.2/2.7/3.2 mm`（禁布径 `4.5/5.5/6.2 mm`，周围严禁摆 MLCC 贴片电容防拧螺丝应力微裂短路）；Type-C 前端微伸出板框 `0.3~0.6 mm`（核对封装原点到前端舌片实测距离，防插座缩在板内插不到底）；板载无线天线区 **`L1/L15/L16/L2` 四层全禁铺禁走线**；**四层板外层 `L1/L2` 覆铜内缩 `16 mil (0.4 mm)`，内电层 `L15/L16` 必须单独构造内缩 `≥ 32 ~ 40 mil (0.8 ~ 1.0 mm)` 的多边形**（严禁四层偷懒共用同一个 `0.4 mm` 覆铜多边形，防铣边露铜短路与板边边缘辐射）。

### 4.2 层次化功能模块布局（Rooms + Anchor-Satellite + 三档密度自适应）与离线无碰撞求解
1. **固定结构件强锁死**：对用户已定位的接口件（如板边 Type-C `USB1`、排针 `H1`、定位孔），在代码层硬编码 `if (fixed) continue;`，严禁移动或旋转。
2. **两级层次化摆位与三档密度自适应（杜绝散件随机塞空位）**：
   - **原理图分区 1:1 映射 PCB 房间（Rooms）+ `Anchor-Satellite`（核心锚点+卫星环绕）**：每个模块先定核心芯片/主连接器（`Anchor`），再把附属阻容/晶振（`Satellite`）按 `0°/90°` 统一朝向并排紧贴对应功能引脚预组装成模块簇；MCU 四边去耦电容必须一对一贴在对应 `VDD/VSS` 引脚嘴边（`≤ 2.5 ~ 3.5 mm`，严禁抱团排在角落）；外部通信/电源接口执行 **`板边连接器 ➔ TVS 浪涌管 ➔ 终端/滤波/串阻 ➔ 收发器`** 贴边一字直通链（`In-Line Chain`）。
   - **按占板率分三档弹性变形（不牺牲极限小板框）**：宽松板（`< 35%`）走顶层单面矩形房间 + `60~80 mil` 走廊；紧凑小板（`35% ~ 55%`）走 L 型凹凸咬合柔性模块簇 + `25~40 mil` 窄走廊（窄长双排针核心板支持方形主控 **`45°` 菱形旋转居中摆位**缩短两侧扇出距离，并在 `≤ 300~400 mA` 下优选 `SOT-23-5` CMOS LDO 省 `60%` 面积）；极限迷你板（`> 55%`，用户确认双面后）启用 **正反面 3D 垂直模块化**（晶振+负载电容与高速差分锁正面，去耦电容垂直贴 MCU 背面正下方或低速子模块整块背置；若极限窄板强制纯单面贴装，允许相邻 `≤ 2~3 mm` 同压数字 `IOVDD` 脚就近共用 `100nF`，严禁把放不下的电容扔到远端充数）。
3. **离线碰撞检测模型**：提取每个封装的 `lib_Footprint.getGeometry(fpUuid, "project").fullBBox` 经旋转矩阵变换后，并入其 `Designator` 位号文本包围盒（底层位号设在 `layer: 4`、`rotation: 180`），强制校验：
   - 所有非边缘连接器距板边 / 露铜环内缘净距 `≥ 18~25 mil`；
   - 同层任意两器件（含位号丝印）净间距 **`≥ 22 ~ 35 mil`**（手工焊接板芯片周边留足烙铁头下刀操作空间）；
   - 底层贴片器件焊盘与全板所有 `layer === 12` 通孔焊盘无任何交叠。

### 4.3 专为手工电烙铁焊接与高良率定制的 DFM 铁律
1. **免费过孔孔径底线（`≥ 12 mil / 0.3 mm`）与严禁无塞孔盘中孔（Via-in-Pad，同网亦严禁！）**：
   - **免费工艺过孔标准**：常规过孔锁定 **`24/12 mil (0.6/0.3 mm)`**；`0.5 mm` 细间距芯片扇出空间受限时仅缩外径至 **`20/12 mil (0.5/0.3 mm)`**，**孔径严守 `≥ 12 mil (0.3 mm)`**，严禁默认滥用 `16/8 mil (0.4/0.2 mm)` 触发嘉立创小孔加价！
   - **严禁同网/异网无塞孔盘中孔（原生 DRC 最大盲区！）**：嘉立创 EDA 原生 `pcb_Drc.checkDetailed()` **默认完全不报“同网络过孔打在 SMD 焊盘上”**！一旦将未做树脂塞孔电镀（VIPPO，加价百元级）的普通通孔打在 `0603/SOT-23-6/LQFP` 贴片焊盘内或贴边处，SMT 回流焊时熔融锡膏会顺孔洞毛细虹吸流走导致严重虚焊、空焊与立碑。**强制所有过孔外缘距任何贴片焊盘（包括同网络焊盘！）边缘 `≥ 8.0 mil (0.2 mm)`**。
2. **全板地/电源焊盘强制十字隔热花连接（Thermal Relief）**：
   - 四层板内外层大铜皮散热极快，若焊盘与铺铜直连（Direct Connect），普通电烙铁极难化锡甚至烫坏焊盘；DRC 铺铜连接规则必须保持十字花焊盘连接。
3. **发热芯片散热过孔阵列**：对 LDO（如 `AMS1117` `SOT-89` 散热片）或功率芯片散热焊盘，在紧邻同网铜皮布置 `2~6` 颗过孔直通内电层铜皮辅助散热。

---

## 第五章：纯 135° 走线算法、真差分阻抗与四层电源/地平面拓扑

### 5.1 严禁调用内置自动布线
- 实测 `pcb_Document.autoRouting / startAutoRouting` 在四层板上或报错 `top and bottom layer must be signal layers`、或耗时 30 分钟仅布通 55% 且留下大量违规。Skill 必须完全使用自研几何受控布线器调用 `pcb_PrimitiveLine.create` 与 `pcb_PrimitiveVia.create`。

### 5.2 纯 135° 无直角/无酸角布线器的 5 大数学不变量
早期简单 5 mil 网格 A* 只限制单步走八方向，结果在焊盘偏离网格处与多分支汇合处制造了 **82 处直角和 147 处 `< 85°` 锐角药水陷阱（Acid Trap）**。合格的 PCB 布线器必须在代码层强制通过以下 **5 项硬断言（全部计数 = 0 方可落盘）**：

| 不变量编号 | 几何约束项 | 精确判定标准 | 解决的实际工程痛点 |
| :---: | :--- | :--- | :--- |
| **1** | **严格八方向线段** | 每段满足 $\Delta x = 0$ 或 $\Delta y = 0$ 或 $|\Delta x| = |\Delta y|$（容差 `< 0.1 mil`） | 杜绝焊盘吸附到网格时拉出任意角度歪斜微碎线段 |
| **2** | **单路径拐角 `≥ 135°`** | 折线先合并共线相邻段，再校验每一中间顶点相邻向量夹角 $\theta \ge 134.5^\circ$ | 彻底消除 L 型 90° 硬直角与 45° 回折尖角 |
| **3** | **同网络多分支交汇角 `≥ 135°`** | 新分支接入同网已有线段时，凡交点距焊盘/过孔精确中心 `> 1.5 mil`，新旧线段夹角必须 $\ge 134.5^\circ$ | **关键防坑**：防止两条分支从偏离网格的焊盘中心（如 `(165.5,-185)`）共用短段至 `(170,-185)` 后向 `±45°` 分叉拼出焊盘边缘 `90°` Y 型缺口，以及防止垂直 90° T 型直插 |
| **4** | **过孔离贴片焊盘阻焊桥** | $\text{dist}(\text{via\_center}, \text{SMD\_rect}) - R_{\text{via}} \ge 8.0\text{ mil}$ | 保住完整绿油阻焊桥，杜绝手焊连锡与回流焊偷锡 |
| **5** | **异网铜皮安全净距** | 线-盘、线-线、线-孔边缘净距全部 $\ge 6.5 \sim 7.0\text{ mil}$（高于四层板 `6.0 mil` 常规安全线） | 确保写入 JLCEDA 后四层板 DRC 一次 `0` 间距报错 |

> **脚本扩展工艺门禁（`scripts/check_pcb_geom.py` V1.2 新增）**：除上表 5 大走线几何不变量外，离线检查器现已同步硬校验 **⑥ 过孔免费钻孔下限 `drill_dia ≥ 11.8 mil (0.30 mm)`**、**⑦ 过孔最小铜环差 `outer_dia - drill_dia ≥ 7.8 mil (0.20 mm)`**（防孔径/外径传反或零环宽）、以及 **⑧ 四层板内电层 `L15/L16` `20H` 内缩 `≥ 31.4 mil (0.80 mm)`**（基于板框与覆铜外包围盒 AABB；异形曲线板框以导出 Gerber 实测为准）。

- **平面几何定理（为什么严禁在线段中途 T 型分叉）**：由于 $3 \times 135^\circ = 405^\circ > 360^\circ$，平面内同一非中心顶点只要引出 `≥ 3` 条射线，必有至少一对相邻射线夹角 `≤ 90°`（正交 T 型直插必出 2 个 `90°`，斜插必出 1 个 `45°` 锐角 + 1 个 `135°`）！因此多层 A* 布线器（`scripts/pcb_multilayer_router.py`）接入已有同网树时，**`≥ 3` 分支交汇点必须严格锚定在圆形焊盘或过孔圆心（`≤ 1.5 mil`）**，线段中途仅允许 `≥ 135°` 端点顺延。
- **多层 A* 保护网拦截与层限额**：路由器默认仅允许走外层 `L1, L2`（`--layers 1,2`）并使用 `24/12 mil` 免费过孔，默认自动拒绝拆改晶振网（`OSC*/PC14/15`）、差分对（`USB_DP/DM` 等）及 `< 15 mil` 细电源线，从源头防止 Agent 把 20 条普通信号灌进 `L16` 切碎 `+3V3` 主电源平面。
- **性能优化技巧**：A* 构建障碍物网格时，切勿对每个网络遍历全板网格或对长斜线遍历整个矩形 AABB；改为对斜线段**按行扫描窄带 `x_center ± r·hypot(dx,dy)/|dy|`** 并内联轴对齐 `RECT / OVAL / CIRCLE` 焊盘距离，单网建图耗时可从 `>5 秒` 压缩至 **`<0.7 秒`**！
- **焊盘中心 `45°` 倒角入网法（Chamfer Entry）**：当 SMD 焊盘中心 `(px, py)` 不在 `5 mil` 网格点 `(tx, ty)` 上时，自动构造 `[(px, py), (px ± (|dx|-|dy|), py), (tx, ty)]` 两段精确正交+45°倒角接入序列，并将末端方向向量传入 A* 初始状态 `prev_dir`，保证焊盘出线与首步网格完美呈 `135°/180°`。

### 5.3 四层板叠层架构、真差分阻抗与浪涌路径
1. **标准四层板叠层分工（嘉立创 `JLC04161H-7628`）**：
   - `L1 (Top)`：核心芯片、接口器件、高速紧耦合差分线（USB / RS-485）及短信号线 + `GND` 辅铜；
   - `L15 (Inner 1)`：**100% 完整无割裂的整板 `GND` 主参考平面**（严禁在 `L15` 走信号线割裂参考面！）；
   - `L16 (Inner 2)`：**分区电源平面（`+3V3`、`+5V`）+ 低优先级 `GND` 平衡铜**；
   - `L2 (Bottom)`：阻容/次要芯片与短信号线 + `GND` 辅铜。
2. **7628 叠层微带差分阻抗控制**（外层距内层介质厚 $h = 8.283\text{ mil}$，$\varepsilon_r = 4.4$，外层铜厚 $t = 1.378\text{ mil}$）：
   - 微带差分阻抗估算：
     $$Z_{\text{diff}} \approx 2 Z_0 \left(1 - 0.48 e^{-0.96 s / h}\right)$$
   - **USB 2.0 差分对（目标 `90 Ω ± 10%`）**：必须在 `L1` 全程紧耦合对称平行走线，取 **`w = 11 mil, s = 6.5 mil`**（中心距 `17.5 mil`，计算 $Z_{\text{diff}} \approx 89.2\ \Omega$）；切忌把两线拉开几十 mil（退化为 `~120 Ω` 无耦合单端线），且**必须在差分走廊上方放置 `NO_POURS`（`[7]`）禁铺区**，严禁表层地铜挤入 `D+/D-` 之间破坏阻抗。
   - **TVS 浪涌走线铁律**：外部接口引脚（如 `USB1`、`H1` 485 A/B）进线后，走线必须**先直线穿过 TVS 保护管（`D2 / D1`）焊盘，再进入后级收发芯片（`U2 / U1`）**，TVS 地脚就近打宽短线+过孔直通 `L15` 地平面。

### 5.4 `L16` 分区电源平面拓扑与铜平衡铁律
1. **同层电源多边形 100% 拓扑不交断言**：在同一内电层 `L16` 规划 `+3V3` 与 `+5V` 两个覆铜多边形时，必须在代码层断言两多边形任意边与边距离 **`≥ 20 mil` 且无任何几何交叉重叠**！一旦发生局部交叉重叠，后铺的覆铜会将先铺的覆铜拦腰切断，开启 `preserveSilos: false` 后被切断的一半电源平面会直接消失导致整片断网。
2. **电源走廊窄颈保护（`in_l16_neck`）**：电源平面绕行连接处的窄走廊（宽 `40~60 mil`）必须注册为异网过孔禁布区，防止信号/地过孔的反焊盘把电源走廊扎断。
3. **内层铜平衡（Copper Balance）**：`L16` 除 `+3V3 / +5V`（`pourPriority = 0`）外，叠加一层全板范围的 `GND` 覆铜并设 **`pourPriority = 5`**，软件会自动在电源平面四周铺满 `GND`（间隙由规则自动控制），既消除 `L15` 满铜而 `L16` 空旷引发的板材压合翘曲，又为底层 `L2` 走线提供 `8.28 mil` 近距回流参考面。

### 5.5 四周沉金露铜接地环同心圆角几何公式
当板框为圆角矩形（尺寸 $W \times H$，四角圆角半径 $R_{\text{board}}$）且需要制作美观的顶/底层四周沉金（ENIG）露铜接地环时：
- 外层铜皮距板边内缩 $d_{\text{cu}}$（推荐 `0.4 mm = 15.748 mil` 防铣刀毛刺），铺铜圆角必须取：
  $$R_{\text{cu}} = R_{\text{board}} - d_{\text{cu}}$$
- 在 `L5`（Top Solder Mask）与 `L6`（Bottom Solder Mask）绘制线宽为 $W_{\text{mask}}$（如 `1.8 mm = 70.866 mil`）的闭合圆角矩形 `Polyline` 时，其中心线内缩为 $d_{\text{center}} = d_{\text{cu}} + W_{\text{mask}}/2$，**中心线圆角半径必须严格设为**：
  $$R_{\text{ring}} = R_{\text{board}} - d_{\text{center}}$$
如此才能使四角圆弧处的阻焊开窗外缘与铜皮外缘 **100% 同心重合**（不露 FR-4 基材、不留绿油细丝），再沿 $d_{\text{center}}$ 中心线每隔 `4.5 ~ 5 mm` 对称排布外径 `0.6 mm` / 孔径 `0.3 mm`（24/12 mil）`GND` 缝合过孔。

---

## 第六章：死铜孤岛治理（Gerber G36 反解析）与泪滴（Teardrop）专项策略

### 6.1 为什么绝不能盲信软件自带的“移除死铜（`preserveSilos: false`）”
实测嘉立创 EDA 的 `preserveSilos: false` 只会删除“0 焊盘且 0 过孔”的纯几何悬浮块，**以下三类劣质铜皮软件绝对不会自动删除**：
1. 伸入差分对中间或芯片下方、仅单端打 1 颗过孔的狭长单极子天线铜舌；
2. 仅靠电容或排针焊盘的 1 根十字隔热花辐条（Thermal Spoke）挂在末端、自身 `0` 过孔的死胡同碎铜须（`300 ~ 2500 mil²`）；
3. 面积较大但整块仅靠 **1 颗**过孔单点接地、高频回流阻抗极高的割裂铜岛。

### 6.2 Gerber `G36...G37` 真实铜皮反解析与“跨层唤醒”闭环治理
**Skill 必须内置 Gerber `G36` 多边形扫描步骤**：
1. 从导出的 Gerber ZIP 中直接读取 `Gerber_TopLayer.GTL`、`Gerber_BottomLayer.GBL`、`Gerber_InnerLayer1.G1`、`Gerber_InnerLayer2.G2`，解析所有 `%LPD*%` 极性下的 `G36 ... G37` 多边形轮廓（面积 `> 250 mil²`）；
2. 对每个铜皮多边形统计落入其内部或接触其边界（距离 `≤ 12.5 mil`）的同网过孔与焊盘数量：
   - 对窄小死胡同铜须：直接在该层对应包围盒创建 `eda.pcb_PrimitiveRegion.create(layer, poly, [7] /* NO_POURS */, name, 8, false)` 禁铺区予以清除；
- 对确需保留的局部 `GND` 铜块：在其远端自动计算满足安全间距的第 2 颗外径 24 / 孔径 12 mil `GND` 缝合过孔补入，实现 **`100%` 覆铜块 `≥ 2` 颗过孔双点缝合**。
3. **警惕“通孔补孔跨层唤醒次生单孔碎铜”效应**：
   - 当你在顶层某块单孔铜皮内补打第 2 颗 `GND` 通孔过孔时，由于通孔贯穿 `L1~L2`，原本底层对应位置因 `0` 过孔而被 `preserveSilos: false` 自动隐藏的走线夹缝，会因为突然获得了这 1 颗 `GND` 过孔而被“唤醒”灌出一块新的底层单孔小碎铜！
   - **标准闭环**：补孔 → `rebuildAllCopperRegions()` → 导出 Gerber 复扫 → 对背面被意外唤醒的微小夹缝补加 `NO_POURS` 框 → 再重铺复扫，两次迭代即可确保四层 **0 孤岛且 0 单孔碎铜**。

### 6.3 泪滴（Teardrop）API 现状核查、GUI 标准参数与 Skill 闭环规范
- **官方 API 核查结论**：嘉立创 EDA 专业版 `V4.1.148` 内置 API schema（`pro-api/0.3.117.5bee4478`）仍为 **745 个 `$defs` 类型**（含 `PCB_Document`、`PCB_Dfm`、`PCB_Primitive*`、`SYS_Tool`），**目前官方仍未向扩展/CLI Agent 开放原生“一键添加/删除泪滴”接口**（仅在 `getGerberFile` 的导出图层对象枚举中存在 `"TearDrop"` 导出开关）。
- **前置铁律（弹窗红字限制）**：嘉立创泪滴引擎明确约束 **“线条（Polyline 图形线）不会生成泪滴，必须用导线（Track）绘制”**。因此自动化脚本绘制所有铜层走线时，**必须调用 `eda.pcb_PrimitiveLine.create`（导线 Track），严禁用 `pcb_PrimitivePolyline.create` 代替铜层信号/电源走线**，否则后续无法生成原生泪滴！

#### 1. 嘉立创 EDA 专业版【工具 → 泪滴】弹窗标准勾选参数（实测最佳配置）
嘉立创 EDA 专业版【工具 → 泪滴】弹窗标准设置如下：

| 区域 | 选项名称 | 标准设置 | 工程与 DFM 原因说明 |
| :--- | :--- | :--- | :--- |
| **左侧：操作** | `新增 / 移除` | **`● 新增`** | 添加泪滴（返修重改走线前可切为`移除`） |
| **左侧：应用范围** | `全部 / 仅选中` | **`● 全部`** | 一次性覆盖全板所有合格过孔与圆形通孔 |
| **左侧：形状** | `圆弧 / 线条` | **`● 圆弧`** | 圆弧过渡最平滑，高频阻抗连续且无直线折角/药水死角 |
| **左侧：选项** | `生成泪滴时忽略DRC` | **`[ ] 不勾选`（严禁勾选！）** | **核心安全护栏**：不勾选时软件会自动做安全间距退让，绝不会因泪滴外扩把原本合格的线距挤出 DRC 短路/间距违规 |
| **右侧：范围 1** | `圆形焊盘/过孔` | **`[✓] 勾选`**（`W=75%, H=35%`） | 精准覆盖全板所有过孔（`ROUND`）与排针圆形通孔焊盘 |
| **右侧：范围 2** | `矩形/长圆形/多边形焊盘` | **`[ ] 不勾选`（严禁勾选！）** | 板上的 `0402/0603/0805` 阻容、`SOT-363/SOT-23`、`SOIC` 贴片焊盘全都是矩形或长圆形；**不勾选此项可天然跳过全部贴片小焊盘**，防止贴片两端铜皮散热与熔锡表面张力失衡引发“立碑效应（Tombstoning）”及细间距引脚连锡 |
| **右侧：范围 3/4** | `走线` / `T形连接` | **`[ ] 不勾选`** | 全板同网线宽统一且已消除 90° T 型直插分叉，无需开启 |

#### 2. 应用泪滴后的 Agent 自动化收尾三步闭环（必做！）
用户在弹窗点击 **【应用】** 后，Agent 必须立即接管执行以下收尾脚本：
1. **重铺全板铜皮 + 复检四层 DRC**：因为泪滴改变了过孔与通孔颈部的铜皮轮廓，必须按顺序调用：
   ```js
   await eda.pcb_Drc.overwriteCurrentRuleConfiguration(multiCfg.config); // 切回四层规则
   await eda.pcb_PrimitivePour.rebuildAllCopperRegions();                // 让铺铜围绕新泪滴重新退让成型
   await eda.pcb_Document.save();
   const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true }); // 确认 totalCount === 0
   ```
2. **重新导出最新 `Gerber.zip`**：确认 `DRC = 0` 且 `ratTotal = 0` 后，重新调用 `getGerberFile` 覆盖 `manufacture/` 下的制版包，确保生产的 Gerber 包含圆弧泪滴。
3. **Gerber `G36` 死铜扫描器的“泪滴误报孤岛”避坑公式（极易踩坑！）**：
   - **实测现象**：应用圆弧泪滴后，`GTL / GBL` 中的 `G36...G37` 多边形块数量会从十几个暴增至近百个（如本板从 `10 / 4` 个增至 **`86 / 89` 个**）——每一个过孔和圆形通孔焊盘的圆弧泪滴包络都会被导出为面积 **`300 ~ 700 mil²`** 的独立 `G36` 多边形！
   - **误报根因**：挂在大型圆形通孔排针焊盘（如 `H1 / H2 / JP1`，焊盘半径 $R_{\text{pad}} \approx 31.5 \sim 33.5\text{ mil}$）外缘的泪滴包络，其多边形位于距通孔圆心 `20 ~ 40 mil` 处；若死铜扫描脚本只按 `面积 > 250 mil²` 且按固定过孔半径 `dist(center, poly) <= 12.5 mil` 判定连接，**就会把通孔排针边缘 `500~700 mil²` 的泪滴包络全部误判为“0 焊盘 0 过孔的悬空孤岛”**！
   - **Skill 标准修正算法**：在 `G36` 多边形连通性判定中，焊盘接触判定半径必须取**该焊盘真实几何外半径** $\max(w, h)/2 + 6\text{ mil}$（过孔取 $R_{\text{via}} + 2\text{ mil}$），同时将面积 `< 800 mil²` 且紧贴同网焊盘/过孔外缘的 `G36` 块归类为 `Teardrop Fillet` 单独统计，与真实覆铜块（`> 1,000 mil²`）解耦。

#### 3. 纯代码无人工介入的等效泪滴合成方案（仅作无原生 API 版本的临时兜底）
- **切换铁律**：一旦后续嘉立创 EDA 版本开放原生泪滴生成/移除 API，**必须立即改调官方原生 API，严禁继续使用 `pcb_PrimitiveFill` 脚本替代**（原生泪滴跟随导线动态移动且为真圆弧，优于静态 `Fill` 块）。
- **无原生 API 时的兜底原理**：在 `V4.1.140` / `V4.1.148` 全自动无人值守场景下，通过 `scripts/add_teardrops.py` 调用 `eda.pcb_PrimitiveFill.create` 对圆形过孔与圆形通孔焊盘生成同网络实心外公切线凸包多边形（跳过全部矩形贴片焊盘防立碑），在导出 Gerber RS-274X 中均编译为 `%LPD*% G36...G37` 正极性实心铜皮，与原生泪滴制版物理等效且受 DRC 实时监管（注：静态 `Fill` 不随改线自动移动，调整走线前须先执行 `remove` 回退）。

---

## 第七章：双面功能丝印防遮挡规范与多模态截图视觉终检

### 7.1 工具板丝印黄金法则（拒绝“哑巴板”）
1. **必标功能信息**：所有对外排针逐脚功能（如 `5V / 3V3 / 485A / 485B / 232T / 232R / TX / RX / GND`）、跳线档位（`3V3 | VIO | 5V`、`120R TERM`）、指示灯含义（`PWR / TX / RX`）、极性电容 `+` 号及板名版本号。
2. **预判立体器件焊后实体遮挡**：
   - 例如 `2×5P` 90° 弯针排针焊在顶层后，其黑色塑胶底座与向外弯折的金属针会完全盖住焊盘至板边区域。若把顶层丝印印在板边一侧，焊上排针后字就被彻底挡死了！
   - **正确做法**：顶层（`layer: 3, mirror: false`）按每行 `内针|外针`（如 `3V3|5V`、`B-|A+`）印在排针塑胶框**内侧空白区**；底层（`layer: 4, mirror: true`）没有塑胶底座遮挡，在左右两列焊盘外侧逐针独立标注。
3. **统一中心对齐防镜像错位**：调用 `eda.pcb_PrimitiveString.create` 时统一使用 **`alignMode = 5`（`CENTER` 中心对齐）**，这样无论 `mirror: false`（顶层）还是 `mirror: true`（底层）还是旋转 `90°`，传入的 `(x, y)` 永远是文字几何中心，绝不会因镜像翻转飘到焊盘上；同时所有丝印必须严格退让开窗露铜区（如 `1.8 mm` 沉金环）与裸露焊盘。

### 7.2 为什么 DRC `0` 报错后还必须做“分层截图多模态视觉终检”
- **软件盲区**：嘉立创 EDA 默认 DRC 规则**不检查“丝印文字与器件丝印框重叠”**，也**不检查“丝印文字压在盖油过孔凹坑上”**（过孔凹坑会导致字母断笔残缺，如 `V2` 的 `2` 掉进过孔眼变成 `V0`）。
- **Skill 强制视觉终检流程**：
  1. 通过 `const actualTab = await eda.dmt_EditorControl.openDocument(pcbUuid)` 获取实时 `tabId`；
  2. 分三次控制 `eda.pcb_Layer.setLayerVisible / setLayerInvisible` 单独导出 **顶层视图（`[1, 3, 5, 11, 12]`）**、**底层视图（`[2, 4, 6, 11, 12]`）**、**内电层视图（`[16, 11, 12]`）**，调用 `eda.dmt_EditorControl.getCurrentRenderedAreaImage(actualTab)` 获取高清渲染图（**严禁调用 `pcb.getPngFile`，易致主进程卡死**）；
  3. Agent 用多模态视觉工具亲自检视三张截图，逐一排查位号/功能丝印重叠、过孔压字、电源平面割裂与铜环美观度，微调无误后恢复全层可见并保存。

---

## 第八章：JLCEDA Pro V4.1.148 API 踩坑速查总表与投板出厂 CheckList

### 8.1 JLCEDA Pro `V4.1.148` 自动化开发 22 项核心避坑速查表

| # | 模块 | 错误/危险写法 | 踩坑后果 | 已验证的标准正确写法 |
| :-: | :--- | :--- | :--- | :--- |
| 1 | 会话 | 重启后沿用旧 `sessionId` 或单调 `activateDocument` | `SESSION_NOT_FOUND` 或 `DOCUMENT_NOT_ACTIVE` | 先跑 `lceda-pro session list`；操作前顺序执行 `const tab = await eda.dmt_EditorControl.openDocument(uuid)` + `activateDocument(tab)` |
| 2 | 就绪 | 对已打开页面调 `waitForDocumentReady(tab, 30000)` | 已就绪页不再触发事件，白等 30s 超时 | 直接 `openDocument` + `activateDocument`，原理图配 `sch_Document.waitForAllDocsConsistent()` |
| 3 | 缩放 | `dmt_EditorControl.zoomToBoardOutline()` | `TypeError: is not a function` | 板框缩放挂载在 `eda.pcb_Document.zoomToBoardOutline()`；全图元缩放用 `dmt_EditorControl.zoomToAllPrimitives(tab)` |
| 4 | 搜库 | `lib_Device.search("C55266")` 不带分页参数 | 全库检索导致 **30s 超时** | 必传分页：`lib_Device.search("C55266", undefined, undefined, undefined, 5, 1)` |
| 5 | 建器件 | `sch_PrimitiveComponent.create` 传 16 位短缓存 UUID 或漏传 `addIntoPcb` | 16 位 UUID 挂死 **120s 超时**；漏传 `addIntoPcb=true` 导致导出网表和转 PCB 漏掉器件 | 先用 `lib_Device.search` 查出 **32 位云端器件 UUID**，并传满 8 参数 `create(dev, x, y, undefined, rot, mirror, true, true)`（从零新建工程用 `dmt_Project.createProject(..., 'eprj3')`，旧版可显式传 `'eprj2'`，再 `dmt_Board.createBoard()`） |
| 5b | 电源符号 / 分区框 | 未调 `setNetFlagComponentUuid_*` 就直接 `createNetFlag`；或把 `Rectangle.create(x, y, w, h)` 的 `y` 当左下角 | `createNetFlag` 找不到离线符号失败；矩形框整体向下错位一个框高 `h` | 先调 `setNetFlagComponentUuid_Power/Ground` 绑定离线持久 UUID 再 `createNetFlag`；`Rectangle.create` 第 2 参数为**顶部 `topY`**（覆盖 `[topY-h, topY]`），`lineType=1` 为虚线 |
| 6 | 原理API | 调用 `sch_SourcePrimitive*` 系列方法 | 半离线 CLI 下高概率无响应超时 | 全部改用 `sch_PrimitiveComponent / Wire / Attribute / Pin / Rectangle / Text` |
| 7 | 标 NC | `sch_PrimitivePin.modify(id, { noConnected: true })` | **引脚 Y 坐标被正负取反**飞出器件外 | 必带原坐标：`modify(id, { x: pin.x, y: pin.y, noConnected: true })` |
| 8 | 移器件 | `sch_PrimitiveComponent.modify` 批量硬传 `mirror: false` | 原带镜像的芯片（如 LDO）左右引脚反置 | 保留原器件 `mirror` 值，并在连线前用 `getAllPinsByPrimitiveId` 硬校验所有引脚坐标 |
| 9 | 画导线 | `sch_PrimitiveWire.create([[x1,y1],[x2,y2]])` | `Error: create failed!` | 传扁平四元数组：`create([x1, y1, x2, y2], net)`，且端点对齐 5 栅格 |
| 10 | 删标签 | `sch_PrimitiveAttribute.delete(labelId)` | 源码恒 `return false`，删不掉 | 删除其父导线 `sch_PrimitiveWire.delete(wireId)` 时标签自动销毁 |
| 11 | 左向标签 | 给左侧 `NetLabel` 设 `rotation: 180` | 文字整个上下颠倒 | 设 `rotation: 0, alignMode: 9`（向右默认 `alignMode: 3`） |
| 12 | 读网表 | 调 `sch_Netlist.getNetlist()` 或读 `Protel2` 网表 | 返回空串或读到严重滞后的旧缓存 | `save()` 后在**新一次 `invoke`** 调 `sch_ManufactureData.getNetlistFile("x", "JLCEDA")` 解 JSON |
| 13 | 转 PCB / 建板框 | 空白 PCB 未建 4 层/板框就布线；用 `Line.create` 画板框层(`11`)；把 PCB UUID 传给 `importChanges`；对 V4.1.140 漏传 `force=true`，或在 V4.1.148 继续依赖 `force` | 新建 PCB 默认仅 2 层且无板框；`Line.create` 不支持板框层；`importChanges` 首参是原理图 UUID 而非 PCB UUID；V4.1.140 默认 `force=false`，V4.1.148 已移除 `force` 并始终自动全量导入 | 先 `pcb_Layer.setTheNumberOfCopperLayers(4)` 设 4 层正片（注：`getAllLayers()` 需过滤 `layerStatus===1`）；板框用 `pcb_PrimitivePolyline.create('', 11, createPolygon(['R',0,0,W,H,0,R]), 8, false)`（**板内 Y 全为负值 `[-H, 0]`**）；再按版本调用 `importChanges()`（4.1.148+）或 `importChanges(undefined, true)`（4.1.140 及更早） |
| 14 | 判通孔 / 焊盘尺寸 | 用 `bool(pad.hole)` 判通孔；读 `pad.component`；**直接把 `pad.pad[1]` 当圆形通孔宽度** | `SOT-89` 顶层大焊盘带残留 `hole` 被误判双面通孔；`pad.component` 为 `undefined`；**排针圆通孔 `pad.pad` 常返回 `["ELLIPSE", 1.7, 66.9]`（`1.7` 是枚举码），不修正会被布线直接横穿焊盘短路！** | **唯一通孔判据：`pad.layer === 12`**；父器件用 `String(pad.primitiveId).startsWith(comp.primitiveId)` 匹配；**通孔必加修正 `if (w0 < 10 && pad.layer === 12) w0 = h0 = Math.max(w0, h0, 63)`**；贴片 `rot%180≈90` 宽高对调；落位 `save()` 后重新 `getAll()` 回读世界坐标 |
| 15 | 多边形 | `pcb_MathPolygon.createPolygon` 传点对数组或末尾加 `'Z'` | 返回 `undefined` | 一维命令数组：`[x0, y0, 'L', x1, y1, ..., x0, y0]`（首尾重合不加 `'Z'`）或 `['R', x, y, w, h, rot, r]` |
| 16 | 切 DRC | `overwriteCurrentRuleConfiguration(multiCfg)` 传外层对象 | 四层规则未生效；且重启软件后规则自动退回双层板 | 必须传内层 **`.config`**：`overwriteCurrentRuleConfiguration(multiCfg.config)`，且每次会话跑 DRC 前重设 |
| 17 | 查飞线 | `for (const r of await pcb_Document.getRatlines())` | `TypeError: ratlines is not iterable` | 返回分页对象 `{ items, total, hasMore }`，传 `{ limit: 500 }` 并读 `.items` / `.total` |
| 18 | 禁铺区 | 差分对中间被灌入碎地铜或局部残留死胡同铜须 | 破坏 90Ω 差分阻抗、形成辐射桩线 | `pcb_PrimitiveRegion.create(layer, poly, [7] /* NO_POURS */, name, 8, false)` + `rebuildAllCopperRegions()` |
| 19 | 显图层 | 重启软件后 PCB 画布看似只剩顶层器件、背面全空 | 非激活层处于隐藏/单层模式 | `pcb_Layer.setInactiveLayerDisplayMode(0)` + `setInactiveLayerTransparency(0)` + 全层 `setLayerVisible` |
| 20 | 截 PCB | 调 `pcb_ManufactureData.getPngFile` 或传硬编码旧 `@projUuid` | 界面卡死无响应，或返回 `undefined` | 用 `openDocument` 返回的 `actualTab` 调 `dmt_EditorControl.getCurrentRenderedAreaImage(actualTab)` |
| 21 | 导制版 | 调 `sys_FileSystem.saveFile(file)` | 弹出原生 GUI 文件保存框阻塞自动化 | JS 内 `new Uint8Array(await file.arrayBuffer())` 转 Base64 回传 Python 直接落盘写 `manufacture/` |
| 22 | 读 CSV | 按 UTF-8 + 逗号 `,` 解析导出的嘉立创 `BOM.csv / CPL.csv` | 全文乱码或列切分失败 | 嘉立创导出的 `.csv` 实为带 `FF FE` BOM 头的 **UTF-16LE + 制表符 `\t` 分隔**文本 |

---

### 8.2 交付打板前 8 项出厂硬核 CheckList（Skill 终检门禁）

只有以下 8 项全部绿灯，Agent 方可向用户报告“可直接打板”：
- [ ] **1. 落盘无未保存项**：`getSplitScreenTree()` 中所有原理图与 PCB 标签页 `isUnSaved === 0`，且磁盘 `.eprj2` 文件或 `.eprj3` 工程源文件/索引的修改时间与备份副本已同步更新。
- [ ] **2. 原理图/PCB 网表 100% 一致**：两边导出的 `JLCEDA` JSON 网表逐网络、逐引脚比对 **0 差异**，有意悬空引脚全部已标 `NC`，`sch_Drc.check` 为 `[]`。
- [ ] **3. 多层/双层 DRC 0 违规 & 0 飞线**：覆写匹配层数的 DRC `.config` 后，`pcb_Drc.checkDetailed` 的 `state === "passed"`、`totalCount === 0`，`getRatlines({limit:500}).total === 0`（注意：原生 DRC 不查同网盘中孔与直角，必须配合第 4 项双门禁放行！）。
- [ ] **4. `check_pcb_geom.py` 走线几何与盘中孔硬断言全 0**：`total_errors === 0`——`0` 非 45° 歪线、`0` 直角（`85°~95°`）、`0` 锐角酸角（`< 85°`）、**`0` 同网/异网盘中孔（全部过孔外缘距任何 SMD 焊盘边缘 `≥ 8.0 mil`，且孔径 `≥ 12 mil / 0.3 mm` 免加价）**、晶振与负载电容同在 `L1` `0` 过孔、四层内电层独立内缩 `32~40 mil`。
- [ ] **5. 电容封装与防倒灌复核**：`5V/12V` 轨 `≥ 10µF` MLCC 储能电容已按直流偏压降额选用 `≥ 0805 / 25V+` 封装；LDO 输出 ESR 与电荷泵电容耐压达标；对外供电脚具备真防倒灌+限流保护。
- [ ] **6. Gerber `G36` 多边形 0 孤岛 & 多孔缝合**：实测解析 `Gerber.zip` 内四层铜皮文件确认 **0 悬空死铜**，紧耦合差分走廊无夹心表层铜，每块保留的局部 `GND` 铺铜均具备 `≥ 2` 颗地过孔缝合，内电层电源分割不重叠且具备 `GND` 平衡铜。
- [ ] **7. 制造包 17 文件齐全且时间戳最新**：`Gerber.zip`（含 `GTL/G1/G2/GBL/GTS/GBS/GTO/GBO/GTP/GBP/GKO` 及 `Drill_PTH_Through.DRL`、`Drill_PTH_Through_Via.DRL`）、`BOM.xlsx/.csv`、`CPL.csv` 全部非空且生成时间晚于最后一次 `save()`。
- [ ] **8. 顶/底/内电层截图视觉终检通过**：肉眼核验渲染截图确认全部接口具备防遮挡功能丝印、无位号重叠、无丝印压过孔或侵入沉金露铜环、极性元件（钽电容 `+` / 二极管 / 芯片 1 脚）标识清晰。
