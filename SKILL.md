---
name: jlceda-board-design
description: >-
  在嘉立创EDA专业版（JLCEDA Pro / EasyEDA Pro，lceda-pro CLI，HALF_OFFLINE 半离线模式）
  中完成从需求到可投板的通用中低速嵌入式硬件（DC~50MHz：MCU/无线物联网核心板与底板、工业 12V/24V 与锂电池电源管理、
  传感器与模拟 ADC 采集、I2C/SPI/UART/RS-485/CAN 通信接口、继电器/电机/MOS 功率驱动与光耦隔离、显示按键人机交互）
  完整原理图与 2/4 层自适应 PCB 设计：JLCPCB 基础库优先选型、主题自适应实线网格分区原理图与三级连线、离线 6 大图论断言、
  网表零差异校验、层次化模块化布局、2 层整板地覆铜或 4 层电源/地平面、纯 135° 无直角布线、Gerber G36 死铜反解析、泪滴、双面功能丝印、
  DRC 与 Gerber/BOM/CPL 导出。在嘉立创EDA专业版（JLCEDA Pro / EasyEDA Pro）场景下，只要用户涉及画板、画原理图、画PCB、
  lceda-pro、嵌入式硬件/传感器板/驱动板/控制板/转接板/核心板/扩展板设计、布线、铺铜、两层板、四层板、过孔、泪滴、DRC、Gerber、
  BOM、CPL、投板、打样、封装、网表或 .eprj2 / .eprj3，或用 CLI/脚本操作 EDA 工程，都应使用本 skill。
  仅用于实际操作、评审或检查嘉立创EDA专业版工程及其导出文件（.eprj2 / .eprj3 / Gerber / BOM / CPL）；纯芯片选型问答、固件开发或非 JLCEDA 软件（如 KiCad / Altium）项目不触发。
---

# 嘉立创EDA 通用中低速嵌入式画板工作流（JLCEDA Pro Embedded Board Design）

本 skill 面向**通用中低速嵌入式硬件系统**（工作主频/边沿速率在常规 FR-4 范畴，即**不含 DDR 高速内存、千兆以太网/HDMI/PCIe GHz 级 SerDes 及精密射频阻抗匹配网络**的绝大多数嵌入式单板）：
- **覆盖板型**：MCU/SoC 控制主板与核心板（STM32 / GD32 / AT32 / CH32V / ESP32-C3/S3 / RP2040 / MSPM0 / 51 等）、无线物联网节点、通信协议转换器（USB / UART / RS-485 / RS-232 / CAN）、多路传感器与精密 ADC 采集板、12V/24V 工业控制与继电器/电机/电磁阀/LED 功率驱动板、单节锂电池充放电便携设备、按键/编码器/OLED/FPC 显示扩展板及纯模拟/电源模块板（含无 MCU 板卡）。
- **软件基线**：当前基线为 **嘉立创EDA专业版 V4.1.148 `HALF_OFFLINE` 半离线模式 + `lceda-pro.exe` CLI**；兼容基线为 V4.1.140 与 V4.1.128，版本差异与兼容写法见 `references/api-pitfalls.md`。其他版本以客户端 `--help` / `doc` 输出为准。

与 `easyeda-cli` 的分工：**若当前环境已安装 `easyeda-cli` skill，CLI 命令/API 签名/文件格式可优先查阅；否则直接通过 `lceda-pro --help`、`lceda-pro doc api ...` 渐进查询（切勿整命名空间 dump）**；本 skill 负责"该怎么画、先做什么后做什么、哪些坑绝对不能再踩"。

## 核心原则（每个阶段都适用）

1. **半离线 + 显式落盘**：开工前用 `lceda-pro open --path <工程> --mode half_offline` 建立 CLI 会话，并确认 `lceda-pro mode query --session <sessionId>` 返回 `HALF_OFFLINE`（V4.1.140 起 mode 为会话级，不能只看全局 `mode query`），以本地 `.eprj2` 或 `.eprj3` 工程为唯一事实源。`.eprj2` 是 SQLite 3 数据库，`.eprj3` 是 `.eprj3` 索引 + `sch/`、`pcb/`、`panel/` 源文件；只读核查可直接读取，**本 Skill 的工程修改统一走 EDA API**，避免直接写库或与编辑器双向同步产生竞态。
2. **先备份，再原地写入**：任何写操作前在文件系统级备份整个 `.eprj2` 文件或 `.eprj3` 工程目录（不能只复制 `.eprj3` 索引文件），**随后直接在原工程上修改，不默认创建 `_work` 工作副本**（仅当用户明确要求保留原工程不动时才使用副本）；写入后显式 `await eda.sch_Document.save()` / `pcb_Document.save()`，并用 `os.stat` 核对磁盘 `.eprj2` 或 `.eprj3` 源文件的 `st_mtime`/`st_size` 已更新、`getSplitScreenTree()` 中所有页面 `isUnSaved === 0`。
3. **离线求解 → 断言全 0 → 一次性注入**：不要边调 API 边试错挪器件。先用一次 `invoke` 导出画布快照，Python 离线做布局/布线/几何断言（错误计数严格为 0），把结果 JSON 内嵌进临时 `.js` 文件顶部再批量创建，最后 `save()`。同一次 `invoke` 刚大批改完立刻查 DRC/网表可能读到未刷新缓存，**复检要放在下一次独立 `invoke`**。
4. **不盲信软件自带能力**：自动布线不可用（禁用 `autoRouting`/`startAutoRouting`）；原生 DRC **不查同网盘中孔（Via-in-Pad）、90° 直角/45° 锐角及丝印重叠**，必须配合 `check_pcb_geom.py` 与渲染图目检；`preserveSilos: false` 不清理单孔悬挂铜须，必须反解析导出 Gerber 的 `G36..G37` 核验。
5. **写操作前向用户复述影响范围**；批量写入分块并逐块校验。**不要在用户正在编辑时调用 `openDocument`/`activateDocument`/`getPngFile`**，整图导出曾导致 EDA 卡死。

## 阶段流程总览

> **局部任务切入说明**：若用户仅要求执行局部任务（如只审原理图隐患、只做局部 DRC 清零、只扫 Gerber 死铜），可直接跳入对应阶段，仅按需加载该阶段对应的 1~2 份参考文档；凡涉及工程写入，仍须遵守“写前备份 + 显式保存核验”原则。

| 阶段 | 做什么 | 硬门槛（不满足不进入下一阶段） | 详见 |
| :---: | :--- | :--- | :--- |
| 0 | 环境与会话确认 | `open --path <工程> --mode half_offline` 取返回的 `value.sessionId`；`mode query --session <id>` = `HALF_OFFLINE`；备份 `.eprj2` 文件或 `.eprj3` 工程目录 | `references/workflow-sop.md` §0 |
| 1 | 需求、板型与层数冻结 | 明确供电树、**2 层 vs 4 层叠层**、板框尺寸目标、单面经济 SMT vs 双面贴装/手焊、固定结构件与安规隔离要求并获用户确认 | `references/workflow-sop.md` §1 & `references/pcb-rules.md` §0 |
| 2 | 原理图分区与构建 | A4/A3 自适应升幅；主题自适应实线网格分区+底部居中大标题+就近注释/DNP 灰框；三级连线（同区直连+全局电源/地符号+跨区/分组标号，左→右顺向流）；立创基础库优先；NC 显式标记 | `references/schematic-rules.md` & `references/hardware-rules.md` |
| 3 | 原理图选型、网表与视觉终检 | 硬件选型铁律复核 0 隐患（严禁带病旧网表进 PCB）；离线 6 大图论断言全 0；新 invoke 导出 JSON 网表 0 差异；`sch_Drc.check`=`[]`；PNG 8 项多模态目检通过（无视觉模型以 `--strict-layout` 全 0 + 导出 PNG 交用户复核替代） | `references/schematic-rules.md` §4–§5、`references/hardware-rules.md` & `scripts/check_sch_graph.py` |
| 4 | PCB 初始化与模块化布局 | 设 2/4 层正片 + `layer=11` `Polyline` 板框（负 Y `[-H,0]`）+ 版本兼容 `importChanges`（4.1.148+ 单参数；4.1.140 及更早传 `force=true`）；**继承原理图分区做 `Rooms + Anchor-Satellite` 布局**（单面 SMT 优先勿反面件多于正面、电源树顺向紧邻且 LDO 稳压电容 `≤4mm`、晶振与负载电容同在 `L1`、按键/跳线/USB/双排底板辅助排针严禁放背面 `L2`、接口贴边一字链、隔离/热环路/天线净空就位）；**必须先跑 `pcb_review.py` + `score_pcb_layout.py` 通过布局门禁：`PLACE-01-PAD-OVERLAP=0`（含顶层贴片撞底层通孔！）、`PLACE-02-PLUGGABLE-BOTTOM=0`、`PLACE-03-CRYSTAL-LAYER=0`，不通过严禁进入布线**；回读焊盘实测坐标 | `references/pcb-rules.md` §0–§1.1、`references/emc-dfm-rules.md` §1–§4 & `references/workflow-sop.md` §4.1 |
| 5 | 布线与关键网络处理 | **黄金顺序：5.0 先扇出电源/地 → 5.1 关键网 → 5.2 普通 GPIO**！开布普通信号前先跑 `pcb_pour_fanout_plan.py --no-pours` 为 MCU/IC/去耦电容/TVS 的 `GND`/`+3V3` SMD 焊盘抢先落位短线与合法过孔（杜绝后期被信号线堵死）；功率线按电流加宽（1A ≥ 35~40 mil）；`0.5mm` 细间距 6~7 mil 正交直出；**方形/矩形焊盘严禁四个直角 45° 斜出**（新布线 `RT-32 diagonal=0`）；常规过孔 `24/12`（紧凑 `20/12`，免费孔径 `≥0.30 mm`、同网/异网孔壁净距 `≥0.30 mm ≈ 11.8 mil`、严禁盘中孔）；HSE 与 `32.768 kHz` LSE 晶振均 `L1` 0 过孔短连、USB 差分 `L1` 0 过孔紧耦合等长（`≤1~2 mm`）+`NO_POURS`；`L16` 借道严控 `≤5` 网且总长 `≤1500 mil (38 mm)`；走线用 `pcb_PrimitiveLine.create`；**非平面信号飞线 0** | `references/pcb-rules.md` §2–§3、`references/emc-dfm-rules.md` §5–§8、`scripts/pcb_pour_fanout_plan.py` & `scripts/pcb_multilayer_router.py` |
| 6 | 铺铜/参考面/缝合 | 4 层外层内缩 `16 mil`、内电层 `L15/L16` 独立内缩 `32~40 mil`（`20H`），`L15` 完整地 + `L16` 不交电源面（禁止大批信号切碎 `L16`）；2 层底层 `≥75%` 连续地+跨线地桥；合规 SMD 电源/地扇出过孔（`≥ 8.0 mil` 阻焊桥）与局部 GND 铜皮 `≥ 2` 颗地过孔；关键信号 0 跨分割 | `references/pcb-rules.md` §3–§5、`references/emc-dfm-rules.md` §1 & `scripts/pcb_pour_fanout_plan.py` |
| 7 | 原生 DRC 与几何双门禁 | 按层数切对应 DRC 规则后 `checkDetailed` `totalCount=0`、`ratlines=0`（异网铜距以原生 DRC 为准）；且 `check_pcb_geom.py --clearance 6.0` `total_errors=0`（0 直角/0 锐角/0 歪线/0 盘中孔/孔径与 20H 达标） | `references/workflow-sop.md` §7、`scripts/check_pcb_geom.py` & `references/pcb-drc-cleanup-playbook.md` |
| 8 | 泪滴（可选） | 仅圆形焊盘/过孔、开 DRC 避让：**若后续客户端开放官方原生泪滴 API 则直调原生接口并停用脚本**；当前无原生 API 版本用 `scripts/add_teardrops.py` 或 GUI【工具 → 泪滴】；应用后重铺 → 独立 invoke DRC 复检 | `references/pcb-rules.md` §6 & `scripts/add_teardrops.py` |
| 9 | Gerber 反解析死铜治理 | 导出最新 Gerber，全铜层 `G36` 扫描 0 孤岛、0 单孔碎铜（已加泪滴时传 `--expect-teardrops`）；补孔后复查跨层唤醒 | `references/pcb-rules.md` §7 & `scripts/check_gerber_g36.py` |
| 10 | 丝印与视觉终检 | 顶/底（及 4 层内电层）分别导出渲染图逐字目检：接口线序/档位/极性/安规标识齐全、无遮挡、无压过孔 | `references/pcb-rules.md` §8 & `references/emc-dfm-rules.md` §11 |
| 11 | 制造导出与交付 | 8 项出厂 CheckList 全绿 + 适用补充项全绿；Gerber/BOM/CPL 时间戳晚于最后一次 `save()` | `references/release-checklist.md` & `references/emc-dfm-rules.md` §9、§12 |

> **整板多候选选版（可选）**：整板布局/重构可按 `references/workflow-sop.md` §4.1 以模块簇为单位生成 2~4 套候选，同条件试布对比后由用户选版；局部修线不必走此流程。

> **从 `.eprj2` / `.eprj3` 读取 PCB 几何**：优先用 `scripts/export_pcb_snapshot.py` 只读导出权威快照（默认独立 headless 会话，不切用户页面），再运行 `check_pcb_geom.py`、`pcb_offline_drc.py` 和 `score_pcb_layout.py`；需要可复核的交付物时，用 `scripts/pcb_review.py` 汇总规则结果、覆盖边界和定位证据，详见 `references/review-report.md`。无 EDA 会话时，仅 `.eprj3` 可用 `scripts/parse_eprj3_board.py` 解析 `.epcb2` 记录流生成非权威 advisory board model；`.eprj2` 不支持离线几何解析。制造包用 `scripts/export_manufacture.py` 导出后，把 `Gerber.zip` 交给 `--gerber` 复核。

## 只读审板与可验证交付（Review Mode）

- **严格只读**：输入是 `pcb_snapshot.json`；不打开、不修改原工程。审板命令：
  `python scripts/pcb_review.py tmp/pcb_snapshot.json --output-json tmp/pcb_review.json --output-html tmp/pcb_review.html`。
- **审板规则唯一来源**：审板可评估的规则 ID、阈值、硬门禁/提示级别和证据字段统一登记在 `rules/constraints.json`（含 snapshot 可机判项与可接入的原生 DRC/Gerber 项；未实现能力以 `status=planned` 记录）；设计指南与不可机判规则见 `references/`。几何检查、离线 DRC 和编辑门禁读取默认阈值。
- **两级状态**：`hard_gate_status` 只反映已评估的硬规则（默认为几何/离线 DRC；传入 `--native-drc` / `--gerber` 后同时计入原生 DRC、飞线与 Gerber 硬规则）；`delivery_status` 是 `blocked` / `review_required` / `local_gates_passed`。`local_gates_passed` 不等于可投板，原生 DRC、Gerber 死铜和制造文件一致性必须另行实测。
- **证据化输出**：每条失败规则带 `rule_id`、观测值/阈值、来源、样本明细和坐标（可用时）；报告写入 snapshot 与规则表的 SHA-256（安全哈希，Secure Hash Algorithm 256），HTML 支持图层开关、缩放、拖拽和问题定位。
- **未知不冒充通过**：snapshot 没有内层铺铜时，20H 标记为 `not_observable`；没有铺铜锚定信息时，悬空线头提示不执行；原生 DRC 和 Gerber 未运行时明确标记 `not_run`。独立会话跑出的原生 DRC JSON 可用 `--native-drc` 接入 `DRC-01-NATIVE` / `RAT-01-NATIVE`，Gerber 包可用 `--gerber` 接入 `GER-01-CONSISTENCY` / `GER-02-G36`，且必须核对输入属于同一工程与保存版本。

## 伴生 Skill 接入原则

- **本 Skill 是领域层**：负责硬件工作流、规则、门禁和交付证据；官方 Skill（`easyeda-cli`、`easyeda-format`、`easyeda-api`、`extension-dev`）是可选底层工具，不存在时回退至本地 `lceda-pro` CLI 与本仓库脚本独立运行，详见 `docs/companion-skills.md`。
- 官方 `easyeda-api` v2.x 不再包含旧 WebSocket Bridge；V4.1.140+ 客户端已原生内置 `lceda-pro --mcp stdio|http` MCP 服务（扩展侧实时网关亦可用官方 `run-api-gateway`）；官方 Skill 与客户端冲突时以 `lceda-pro --help` / `doc` 为准。

## 快速护栏（最容易出事的 18 条）

- **原理图版面与纯文本模型降级铁律**：`> 35` 颗器件（或含 `≥ 48` 脚主控/多组双排长排针/≥7 分区）必须用 `DMT_Schematic.modifySchematicPageTitleBlock` 正式接口扩为 **A3**（V4.1.148 实测 `1655×1170`，旧版可能为 `1650×1170`），并回读图框 BBox 断言；**先扣除右下角标题栏（约 `670×200`）再紧贴图框切分实线网格分区**，网格边框、底部居中大标题与就近注释**统一传 `color=null` 自动适配黑底绿/白底红主题**；严格执行**三级连线**（接 `Power/Ground` 导线传 `""`，局部直连线隐藏 `Name`，跨区长网名须 `wire_len ≥ text_len + 15`，出线第一段沿引脚 `side` 外伸 `≥ 10~15` 单位）。**无视觉/纯文本模型（如 DeepSeek）**须以 `export_sch_snapshot.py` + `check_sch_graph.py --strict-layout` 全碰撞 `errors = 0` 替代目检，并把导出 PNG 交用户复核，严禁假称已目检。
- **原理图 API 协同**：V4.1.140/4.1.148 下先等待 `dmt_Project.waitForReady()` 后，`sch_SourcePin.getGeometry`（~17 ms 一次拿齐引脚出线边 `side` 与旋转镜像后 `bodyBBox`）与 `sch_SourceDocument.waitForPersistReady` 可安全只读/屏障调用；画布图元批量创建继续推荐已充分验证的 `sch_Primitive*`（勿在工程未 `waitForReady` 前抢调 `sch_Source*`）。
- `lib_Device.search` 必传分页参数；`sch_PrimitiveComponent.create` 必传 32 位云端 UUID，且第 7/8 参数 `addIntoBom=true, addIntoPcb=true` 必传。
- `sch_PrimitivePin.modify` 标 NC 必带原坐标 `{ x, y, noConnected: true }`，否则引脚 Y 坐标被取反。
- `sch_PrimitiveWire.create` 传扁平 `[x1,y1,x2,y2]`，端点对齐 5 栅格；删父导线会连带删其 `NetLabel`（`sch_PrimitiveAttribute.delete` 无效）。
- 移动已有器件保留原 `mirror` 值，且**子属性会自动跟随位移（勿二次偏移）**；移动 `Power/Ground` 符号不能调 `modify`，必须 `delete` + `createNetFlag` 重建；连线前必用 `getAllPinsByPrimitiveId` 回读实测坐标。
- **会话复用与写前守卫**：写 `.eprj2` 前先 `session list`，若用户桌面已打开同路径 `HALF_OFFLINE` 会话，**直接复用该 `sessionId` 且结束后绝不 close**（避免 SQLite 文件锁导致新开 headless 停在 `Start Page`）；所有修改存量图的 `invoke` 头部必验 `comps.length > 0` 才允许删/写/存，且按阶段拆成轻量 `invoke` 避免撞 60s 超时。
- 网表唯一可信来源：`save()` 后在新 `invoke` 调 `sch_ManufactureData.getNetlistFile("x","JLCEDA")`；`sch_Netlist.getNetlist()` 已废弃。
- **`importChanges` 版本差异**：V4.1.140 及更早的 `HALF_OFFLINE` 自动化必须传 `force=true`；V4.1.148 已移除 `force` 且始终自动全量导入。跨版本脚本先用 `eda.sys_Environment.getEditorCurrentVersion(true)` 判断是否 `>= 4.1.148`，再分支调用。
- 真实通孔唯一判据 `pad.layer === 12`（勿用 `bool(pad.hole)`）；圆形通孔必加 `if (w0 < 10 && layer === 12) w0 = h0 = Math.max(w0, h0, 63)` 修正 `1.7` 枚举假宽度；`["POLYGON", [...]]` 异形焊盘（如 Type-C 大 `VBUS/GND` 焊盘）必按顶点坐标算真实包围盒（切勿退化成 `24×24`）；非正交旋转焊盘（如 `45°` 菱形主控）须转局部旋转坐标系求距；父器件用 `primitiveId.startsWith(comp.primitiveId)` 归属。
- 多边形 `pcb_MathPolygon.createPolygon` 用一维闭合命令数组 `[x0,y0,'L',x1,y1,...,x0,y0]`（不加 `'Z'`）。
- DRC 规则不持久化：每次会话按实际层数（4 层 `Multiple Layers Board` / 2 层双层规则）调 `overwriteCurrentRuleConfiguration(targetCfg.config)`（传内层 `.config`）。
- `getRatlines` 返回分页对象 `{items,total}`，传 `{limit:500}` 读 `.items`。
- 截图/导出：PCB 用 `openDocument` 返回的 `actualTab` 调 `getCurrentRenderedAreaImage`（禁用 `pcb.getPngFile`）；制造文件用 JS `file.arrayBuffer()` 转 Base64 回传写盘（禁用 `sys_FileSystem.saveFile`）。
- **删除/重建竞态**：批量 `delete()` 后等 `600~800 ms` 并 `getAll()` 确认目标已消失再 `create`，防止 LCEDA 自动合并新旧同网线段。
- **V4.1.140+ CLI 与 PowerShell 注意事项**：`open` 默认 headless（加 `--no-headless` 才显示窗口），支持 `open --mode half_offline` 与会话级 `mode query --session <id>`；PowerShell 裸调 `lceda-pro.exe` 无法捕获 stdout，**必须通过管道 `| Out-String` 或本仓库 Python 脚本（内置 `doctor` 冷启动预热，避免 15s `SPAWN_OWNER_TIMEOUT`）调用**。
- **图元层级**：`PCB_PrimitiveLine` / `PCB_PrimitiveArc` 仅用于铜层；板框、丝印等非铜层几何使用 `PCB_PrimitivePolyline` 或其他对应图元（V4.1.140 起类型定义已收窄为铜层，4.1.148 继续有效）。
- **`.eprj3` 兼容**：`.eprj3` 是文件夹工程，用 `open --path <...eprj3>`；只读审计用 `scripts/check_eprj3.py`，原理图/PCB 快照用 `scripts/export_sch_snapshot.py` / `scripts/export_pcb_snapshot.py`（均支持工程目录或索引文件）；`drc_guard.py` 与 `add_teardrops.py` 无论传目录还是 `.eprj3` 索引均自动整目录备份；存量源文件用 `lceda-pro format validate --lenient --file ...` 复核 `value.ok`。
- **过孔、孔到孔与盘中孔分级红线**：统一按 `外径/孔径` 书写，免费标准孔 **`24/12 mil (0.6/0.3 mm)`**（紧凑 `20/12 mil`，孔径 `≥ 0.30 mm ≈ 11.8 mil`、环宽差 `≥ 0.20 mm ≈ 7.8 mil`）；**所有过孔之间及过孔与通孔焊盘之间（含同网！）钻孔壁边缘净距必须 `≥ 0.30 mm (11.811 mil)`**（两颗 `12 mil` 孔中心距 `≥ 24.0 ~ 25.0 mil`，注意 JLCEDA `checkDetailed()` 返回的 `clearance: 1.1811` 单位是 **`10 mil`** 而非 `mm`！）；**严禁普通贴片引脚无塞孔盘中孔（同网/异网过孔外缘距普通 SMD 焊盘边缘必须 `≥ 8.0 mil`）**；仅 QFN/PowerPAD 底部大型中心散热焊盘（短边 `≥ 80 mil`）内完全内含的同网导热小孔豁免 P0 阻断并归入 `GEO-05B-THERMAL-EP-VIA` 提示复核；API `Via.create(net, x, y, hole, dia)` 孔径在前、外径在后。

## 参考文件与脚本路由（按需读取，不要一次性全读）

| 需要做… | 读取 / 调用 |
| :--- | :--- |
| 具体命令、新建工程、四候选布局选版、保存核验 | `references/workflow-sop.md` |
| 原理图 A4/A3 升幅、分区架构、三级连线、离线 6 大断言、文字防撞与硬件 ERC-Plus | `references/schematic-rules.md`、`scripts/export_sch_snapshot.py` & `scripts/check_sch_graph.py` |
| 通用嵌入式硬件选型（电源树/防倒灌/LDO 封装协同/总线/ADC/驱动/MCU 晶振） | `references/hardware-rules.md` |
| 调用任何 EDA API 前核对签名与版本差异 | `references/api-pitfalls.md` & `scripts/probe_eda_api.js` |
| 2/4 层叠层、层次化模块化布局、纯 135° 布线、铺铜、泪滴、Gerber 死铜、丝印 | `references/pcb-rules.md` |
| EMC 回流/跨分割、去耦滤波、3W、换层缝合、载流校核、立碑、拼板/光学点、安规丝印 | `references/emc-dfm-rules.md` |
| DRC 分簇清零、多层 A* 局部重布、铺铜孤岛缝合与双门禁收尾 | `references/pcb-drc-cleanup-playbook.md` |
| DRC 修复前快照、反弹/连续无进展两次熔断、校验后回滚 | `scripts/drc_guard.py` & `references/pcb-drc-cleanup-playbook.md` §2.1 |
| 交付投板前 8 项硬门禁与补充终检 | `references/release-checklist.md` |
| 官方伴生 Skill 分层职责与可选安装（默认 dry-run） | `docs/companion-skills.md` & `scripts/install_companions.py` |
| 在运行会话中执行 JS 脚本 / 统一 CLI 预热与工程路径底座 | `scripts/invoke_save.py` & `scripts/_eda_client.py` |
| 从 `.eprj2` / `.eprj3` 只读导出原理图快照（含引脚 `side`、`body_bbox`、导线与文本包围盒） | `scripts/export_sch_snapshot.py` |
| 只读审计 `.eprj2` SQLite 结构、分支与 `.epro2` 备份状态 | `scripts/check_eprj2.py` |
| 只读审计 `.eprj3` 索引、跨文档引用与 `.esch2/.epcb2/.epan2` 记录流 | `scripts/check_eprj3.py` |
| 从 `.eprj2` / `.eprj3` 只读导出 PCB 快照（含器件/焊盘/走线/过孔/覆铜/禁铺区） | `scripts/export_pcb_snapshot.py` |
| 无 EDA 会话时只读解析 `.eprj3` 的 `.epcb2` 记录流（非权威 board model，仅 advisory） | `scripts/parse_eprj3_board.py` |
| 从 `.eprj2` / `.eprj3` 导出 Gerber / BOM / CPL 制造包与 SHA-256 manifest | `scripts/export_manufacture.py` |
| 实时切换 2/4 层 DRC 规则并输出违例分类计数与飞线明细 | `scripts/check_pcb_drc_ratlines.js` |
| PCB 布局启发式评分与模块凝聚度（异面晶振/飞散卫星/双面统计）检查 | `scripts/score_pcb_layout.py` |
| PCB 几何与工艺硬门禁（纯 135°/零盘中孔/免费孔径/环宽/内层 20H/异网净距） | `scripts/check_pcb_geom.py` |
| 快照级离线 DRC-lite 间距预检与并查集违例分簇 | `scripts/pcb_offline_drc.py` |
| 普通信号多端/多网整簇 Rip-up & Reroute/单焊盘多层 A* 路由器（2 mil 网格、保护网拦截、纯 135°、避盘中孔、自动定位最受困焊盘 `nearby_blocking_nets`；可选、实验性） | `scripts/pcb_multilayer_router.py` |
| 单层双焊盘 5 mil A* 最小教学骨架（不含过孔与 DRC；教学用，不作为主流程） | `scripts/pcb_astar_router_template.py` |
| 走线编辑/路由计划离线双门禁校验与防竞态 EDA 推送 JS 生成（可选、写入型工具；须备份并独立复检） | `scripts/pcb_edit_apply.py` |
| 阶段 6 2/4 层合规铺铜（含内层 `20H` 内缩）与电源/地 SMD 扇出过孔离线规划、双门禁校验及推送 JS 生成 | `scripts/pcb_pour_fanout_plan.py` |
| 无原生泪滴 API 版本下的 `pcb_PrimitiveFill` 等效泪滴规划、应用与一键回退（可选回退） | `scripts/add_teardrops.py` |
| Gerber `G36..G37` 死铜孤岛与多孔缝合反解析（支持 `--expect-teardrops`） | `scripts/check_gerber_g36.py` |
| 运行 3 个离线回归测试案例（USB_TTL_232_485 / STM32F103C8T6 / AT32F407RCT7） | `tests/run_cases.py` |
| 复跑确定性 4 层审板案例档案（含 20H、RT-32/L18 与 SHA-256 校验） | `cases/at32f407rct7_minsys/verify.py` |
| 运行高风险脚本离线冒烟（`.eprj3` 审计 / 原理图图检查 / 泪滴计划 / A* 布线 / 编辑双门禁） | `tests/test_tool_smoke.py` |
| 客户端升级后对本地 `.eprj2` / `.eprj3` 执行单会话只读真机全链路回归（含 SHA-256 零篡改校验） | `tests/run_live_smoke.py` |
| 只读审板（含 RT-32 焊盘出线、L18 回流地孔、PL-22 丝印重叠与 QFN 散热孔提示）、原生 DRC/Gerber 证据、可复核 JSON / 单文件 HTML | `references/review-report.md` & `scripts/pcb_review.py` |
| 统一规则 ID、阈值、证据字段、硬门禁/提示级别 | `rules/constraints.json` & `scripts/rule_registry.py` |

## 交付时的沟通

报告结果时给出可核验的数字：器件数/网络数/连接引脚数/NC 数、DRC 违规数、飞线数、走线段数/过孔数/过孔规格、`check_pcb_geom` 错误数、Gerber 孤岛数、缝合过孔覆盖率，并注明备份文件路径与制造文件路径。任何一项未验证就如实说明"未验证"，不要用"应该没问题"代替实测。交付报告应带 `pcb_review.py` 的规则 ID、实测字段和覆盖边界；`local_gates_passed` 仍须由原生 DRC 与 Gerber/制造文件实测闭环。
