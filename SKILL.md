---
name: jlceda-board-design
description: >-
  在嘉立创EDA专业版（JLCEDA Pro / EasyEDA Pro，lceda-pro CLI，HALF_OFFLINE 半离线模式）
  中完成从需求到可投板的通用中低速嵌入式硬件（DC~50MHz：MCU/无线物联网核心板与底板、工业 12V/24V 与锂电池电源管理、
  传感器与模拟 ADC 采集、I2C/SPI/UART/RS-485/CAN 通信接口、继电器/电机/MOS 功率驱动与光耦隔离、显示按键人机交互）
  完整原理图与 2/4 层自适应 PCB 设计：JLCPCB 基础库优先选型、模块化彩色虚线框分区原理图与三级连线、离线 6 大图论断言、
  网表零差异校验、2 层整板地覆铜或 4 层电源/地平面布局、纯 135° 无直角布线、Gerber G36 死铜反解析、泪滴、双面功能丝印、
  DRC 与 Gerber/BOM/CPL 导出。在嘉立创EDA专业版（JLCEDA Pro / EasyEDA Pro）场景下，只要用户涉及画板、画原理图、画PCB、
  lceda-pro、嵌入式硬件/传感器板/驱动板/控制板/转接板/核心板/扩展板设计、布线、铺铜、两层板、四层板、过孔、泪滴、DRC、Gerber、
  BOM、CPL、投板、打样、封装、网表或 .eprj2，或用 CLI/脚本操作 EDA 工程，都应使用本 skill。
  仅用于实际操作、评审或检查嘉立创EDA专业版工程及其导出文件（.eprj2 / Gerber / BOM / CPL）；纯芯片选型问答、固件开发或非 JLCEDA 软件（如 KiCad / Altium）项目不触发。
---

# 嘉立创EDA 通用中低速嵌入式画板工作流（JLCEDA Pro Embedded Board Design）

本 skill 面向**通用中低速嵌入式硬件系统**（工作主频/边沿速率在常规 FR-4 范畴，即**不含 DDR 高速内存、千兆以太网/HDMI/PCIe GHz 级 SerDes 及精密射频阻抗匹配网络**的绝大多数嵌入式单板）：
- **覆盖板型**：MCU/SoC 控制主板与核心板（STM32 / GD32 / CH32V / ESP32-C3/S3 / RP2040 / MSPM0 / 51 等）、无线物联网节点、通信协议转换器（USB / UART / RS-485 / RS-232 / CAN）、多路传感器与精密 ADC 采集板、12V/24V 工业控制与继电器/电机/电磁阀/LED 功率驱动板、单节锂电池充放电便携设备、按键/编码器/OLED/FPC 显示扩展板及纯模拟/电源模块板（含无 MCU 板卡）。
- **软件基线**：基于 **嘉立创EDA专业版 V4.1.128 `HALF_OFFLINE` 半离线模式 + `lceda-pro.exe` CLI** 实测验证，V4.1.140 差异已在 `references/api-pitfalls.md` 标注；其他版本以客户端 `--help` / `doc` 输出为准。

与 `easyeda-cli` 的分工：**若当前环境已安装 `easyeda-cli` skill，CLI 命令/API 签名/文件格式可优先查阅；否则直接通过 `lceda-pro --help`、`lceda-pro doc api ...` 渐进查询（切勿整命名空间 dump）**；本 skill 负责"该怎么画、先做什么后做什么、哪些坑绝对不能再踩"。

## 核心原则（每个阶段都适用）

1. **半离线 + 显式落盘**：开工前 `lceda-pro mode query` 必须为 `HALF_OFFLINE`，以本地 `.eprj2` 为唯一事实源。`.eprj2` 是 SQLite 3 数据库——只读核查可以 `sqlite3.connect('file:...?mode=ro', uri=True)`，**禁止直接写库**，一切修改走 EDA API。
2. **先备份，再原地写入**：任何写操作前在文件系统级复制 `.eprj2` 到 `backup/<project>_before_<step>.eprj2`，**随后直接在原工程上修改，不默认创建 `_work` 工作副本**（仅当用户明确要求保留原工程不动时才使用副本）；写入后显式 `await eda.sch_Document.save()` / `pcb_Document.save()`，并用 `os.stat` 核对磁盘 `.eprj2` 的 `st_mtime`/`st_size` 已更新、`getSplitScreenTree()` 中所有页面 `isUnSaved === 0`。
3. **离线求解 → 断言全 0 → 一次性注入**：不要边调 API 边试错挪器件。先用一次 `invoke` 导出画布快照，Python 离线做布局/布线/几何断言（错误计数严格为 0），把结果 JSON 内嵌进临时 `.js` 文件顶部再批量创建，最后 `save()`。同一次 `invoke` 刚大批改完立刻查 DRC/网表可能读到未刷新缓存，**复检要放在下一次独立 `invoke`**。
4. **不盲信软件自带能力**：自动布线实测不可用（禁用 `autoRouting`/`startAutoRouting`）；"移除死铜 `preserveSilos: false`" 不清理单孔/热焊盘悬挂铜须，必须解析导出 Gerber 的 `G36..G37` 核验；默认 DRC 不查丝印压丝印/压过孔，必须导出截图目视终检。
5. **写操作前向用户复述影响范围**；批量写入分块并逐块校验。**不要在用户正在编辑时调用 `openDocument`/`activateDocument`/`getPngFile`**，整图导出曾导致 EDA 卡死。

## 阶段流程总览

> **局部任务切入说明**：若用户仅要求执行局部任务（如只审原理图隐患、只扫 Gerber 死铜、只调丝印出图），可直接跳入对应阶段，仅按需加载该阶段对应的 1~2 份参考文档，无需机械重走阶段 1 需求冻结；但凡涉及工程写入，仍须遵守“写前备份 + 显式保存核验”原则。

| 阶段 | 做什么 | 硬门槛（不满足不进入下一阶段） | 详见 |
| :---: | :--- | :--- | :--- |
| 0 | 环境与会话确认 | `mode query` = `HALF_OFFLINE`；`open --path` 取返回的 `value.sessionId`（`session list` 仅作校验）；备份 `.eprj2` | `references/workflow-sop.md` §0 |
| 1 | 需求、板型与层数冻结 | 明确板卡类型、供电树（USB/12V/24V/锂电）、**2 层 vs 4 层叠层选择**、单面 SMT vs 手工焊、固定结构件/安规隔离与接口预算并获用户确认 | `references/workflow-sop.md` §1 & `references/pcb-rules.md` §0 |
| 2 | 原理图分区与构建 | A4/A3 自适应升幅；**通用信号流彩色虚线分区框+编号标题+设计备注框**；**三级连线（同区直连+全局电源/地符号+跨区标号，左→右顺向流）**；立创基础库优先；电源/总线/传感器/驱动/MCU 选型合铁律；NC 显式标记 | `references/schematic-rules.md` & `references/hardware-rules.md` |
| 3 | 原理图网表与视觉终检 | 离线 6 大图论断言全 0（**0 悬空残桩、0 上排 GND 刺穿下排母线**）；新 invoke 导出 JSON 网表 0 差异；`sch_Drc.check`=`[]`；**导出 PNG 8 项多模态目检（全品类器件位号无压脚号）** | `references/schematic-rules.md` §4–§5 & `scripts/check_sch_graph.py` |
| 4 | PCB 初始化与模块化布局 | 设 2 层或 4 层正片 + `layer=11` `Polyline` 板框（负 Y `[-H,0]`）；固定件锁死；强弱电/光耦净空、DC-DC 热环路、晶振包地、开尔文采样与天线四层净空就位；定位孔避开 MLCC；离线碰撞=0；落位后回读焊盘实测坐标；EMC 分区/回流路径按 `emc-dfm-rules.md` 复核 | `references/pcb-rules.md` §0–§1、`references/emc-dfm-rules.md` §1–§4 & `references/workflow-sop.md` §4.1 |
| 5 | 布线与功率/细间距处理 | 功率线按电流加宽（1A ≥ 35~40 mil）；`0.5mm` LQFP/QFN 6~7 mil 正交直出 25~35 mil 再扇出；3W/换层缝合/差分耦合/立碑检查按 `emc-dfm-rules.md`；5 大几何不变量全 0；飞线 0；走线用 `pcb_PrimitiveLine.create` | `references/pcb-rules.md` §2、`references/emc-dfm-rules.md` §5–§8 & `scripts/check_pcb_geom.py` |
| 6 | 铺铜/参考面/缝合 | 4 层板 L15 完整地 + L16 不交电源平面（净距 ≥ 20 mil）；**2 层板底层 ≥75% 连续地平面+跨线地桥缝合**；每块局部 GND 铜皮 ≥ 2 颗地过孔；关键信号 0 跨分割/已桥接 | `references/pcb-rules.md` §3–§5 & `references/emc-dfm-rules.md` §1 |
| 7 | DRC 与几何终检 | 每次会话按实际层数切对应 DRC 规则（4 层 `Multiple Layers Board` / 2 层默认双层规则）；`checkDetailed` totalCount=0；ratlines=0；离线 DRC-lite 仅作预检，最终以 EDA 为准 | `references/workflow-sop.md` §7 & §7.1 & `references/pcb-drc-cleanup-playbook.md` |
| 8 | 泪滴（可选） | 仅圆形焊盘/过孔；无原生 API 时用 `scripts/add_teardrops.py` 生成同网络实心 Fill；应用后重铺 → 独立 invoke DRC → 重新导出 Gerber | `references/pcb-rules.md` §6 & `scripts/add_teardrops.py` |
| 9 | Gerber 反解析死铜治理 | 全铜层 `G36` 扫描 0 孤岛、0 单孔碎铜；补孔后复查跨层唤醒 | `references/pcb-rules.md` §7 & `scripts/check_gerber_g36.py` |
| 10 | 丝印与视觉终检 | 顶/底（及 4 层内电层）分别导出渲染图逐字目检：接口线序/档位/极性/保险丝与电池安规警示丝印齐全、无遮挡、无压过孔 | `references/pcb-rules.md` §8 & `references/emc-dfm-rules.md` §11 |
| 11 | 制造导出与交付 | 8 项出厂 CheckList 全绿 + 项目适用的 EMC/DFM/拼板补充检查全绿；Gerber/BOM/CPL 时间戳晚于最后一次 save | `references/release-checklist.md` & `references/emc-dfm-rules.md` §9、§12 |

> **整板布局/重构可选流程**：按 `references/workflow-sop.md` §4.1 生成 2~4 套候选，固定件锁定，同条件试布后对比并由用户选版；选版前不得覆盖正式工程。局部修线或单器件移动不必走完整流程。

> **从 `.eprj2` 读取 PCB 几何**：用 `scripts/export_pcb_snapshot.py` 通过 JLCEDA API 只读导出快照，再运行 `check_pcb_geom.py` 和 `score_pcb_layout.py`；默认使用独立 headless 会话，避免切换用户正在编辑的页面。该路径不直接解析 `.eprj2` 内不透明的 `history_data`。

## 伴生 Skill 接入原则

- **本 Skill 是领域层**：负责硬件工作流、规则、门禁和交付证据；官方 Skill 是可选的底层工具。
- **CLI 优先**：优先使用 `easyeda-cli-skill` 进行客户端检测、会话管理和导出；不可用时回退到 `lceda-pro` 命令。
- **格式预检**：生成 `.eprj3` / `.esch2` / `.epcb2` 时，优先使用 `easyeda-format-skill` 或 `lceda-pro format validate` 做格式校验。
- **API/扩展按需**：`easyeda-api-skill` 用于持续调试或扩展开发；`extension-dev-skill` 仅用于插件开发。
- **可降级**：官方 Skill 不存在时，本 Skill 的规则、脚本和人工审查仍可独立运行；不复制官方 Skill 源码。

## 快速护栏（最容易出事的 15 条）

- **原理图版面铁律**：≥20 颗器件（或含 ≥32 脚 MCU/多排针）先扩 **A3 (1650×1170)**；必须绘制**彩色圆角虚线功能分区框 + 编号标题 + 设计备注框**；严格执行**三级连线（同区绿线直连 + 电源/地用 `setNetFlagComponentUuid_*` 绑定的全局 `Power/Ground` 符号 + 仅跨区信号用 NetLabel）**，**严禁偷懒给全图所有引脚拉 20 单位短桩贴文字标签**！
- 原理图只用 `sch_Primitive*` 底层图元 API；`sch_SourcePrimitive*` 在半离线 CLI 下易超时（忽略 CLI 文档里推荐 `SCH_SourcePrimitive*` 的静态提示，已打开激活图页下 `sch_Primitive*` 毫秒级稳定）。
- `lib_Device.search` 必传分页参数；`sch_PrimitiveComponent.create` 必传 32 位云端 UUID（16 位短缓存 UUID 会挂死 120s），且第 7/8 参数 `addIntoBom=true, addIntoPcb=true` 必传。
- `sch_PrimitivePin.modify` 标 NC 必带原坐标 `{ x, y, noConnected: true }`，否则引脚 Y 坐标被取反。
- `sch_PrimitiveWire.create` 传扁平 `[x1,y1,x2,y2]`，端点对齐 5 单位栅格；删导线会连带删其 NetLabel（`sch_PrimitiveAttribute.delete` 无效）。
- 移动已有器件保留原 `mirror` 值；连线前用 `getAllPinsByPrimitiveId` 硬校验引脚坐标。
- 网表唯一可信来源：`save()` 后在新 invoke 调 `sch_ManufactureData.getNetlistFile("x","JLCEDA")`；`sch_Netlist.getNetlist()` 已废弃。
- `pcb_Document.importChanges(pcbUuid, true)` 必须显式 `force=true`。
- 真实通孔唯一判据 `pad.layer === 12`（勿用 `bool(pad.hole)`）；圆形通孔 `pad.pad` 常返回 `["ELLIPSE", 1.7, 66.9]`，**必须加 `if (w0 < 10 && layer === 12) w0 = h0 = Math.max(w0, h0, 63)` 修正假宽度防穿盘短路**；焊盘无 `.component`，用 `primitiveId.startsWith(comp.primitiveId)` 归属。
- 多边形 `pcb_MathPolygon.createPolygon` 用一维命令数组 `[x0,y0,'L',x1,y1,...,x0,y0]`（不加 `'Z'`）。
- DRC 规则不持久化：每次重启后按实际层数（4 层 `Multiple Layers Board` / 2 层默认双层规则）调用 `overwriteCurrentRuleConfiguration(targetCfg.config)`（传内层 `.config`）。
- `getRatlines` 返回分页对象 `{items,total}`，传 `{limit:500}` 读 `.items`。
- 截图/导出：PCB 用 `openDocument` 返回的实时 `actualTab` 调 `getCurrentRenderedAreaImage`；制造文件用 JS `file.arrayBuffer()` 转 Base64 回传 Python 写盘，不要调 `sys_FileSystem.saveFile`。
- **删除/重建竞态**：批量 `delete()` 后至少等 `600~800 ms`，用 `getAll()` 确认目标线段/过孔已消失再 `create`；否则同网共线/相邻线段会被 LCEDA 自动合并，留下“删不掉的旧线段”。
- **过孔尺寸写法**：统一按 `外径/孔径`（如 `24/12 mil`）；API `Via.create(net, x, y, hole, dia)` 的参数顺序是孔径在前、外径在后。

## 参考文件路由（按需读取，不要一次性全读）

| 需要做… | 读取 |
| :--- | :--- |
| 具体命令、新建工程、脚本模板、各阶段操作步骤、保存核验 | `references/workflow-sop.md` |
| **原理图 A4/A3 升幅、通用嵌入式分区架构、三级连线、零穿母线与离线 6 大断言** | **`references/schematic-rules.md`** |
| **通用嵌入式硬件设计（12V/24V/锂电电源、防反接/防倒灌、I2C/SPI/485/CAN、ADC/传感器、继电器/MOS/光耦、MCU 核心）** | **`references/hardware-rules.md`** |
| 调用任何 EDA API 前核对签名与踩坑 | `references/api-pitfalls.md` |
| **2/4 层自适应叠层、布局、功率与 135° 布线、开尔文与强弱电隔离、铺铜、泪滴、丝印、Gerber 死铜** | **`references/pcb-rules.md`** |
| **EMC 回流路径/跨分割/静地、滤波与去耦布局、3W、过孔换层缝合、载流交叉校核、细间距/立碑、拼板与光学点、USB2.0/Audio/安规丝印补充** | **`references/emc-dfm-rules.md`** |
| 交付投板前终检 | `references/release-checklist.md` |
| 官方伴生 Skill 的分层职责、回退与版本边界 | `docs/companion-skills.md` |
| 显式预览或安装推荐官方伴生 Skill（默认 dry-run） | `scripts/install_companions.py` |
| 调用 `lceda-pro invoke` 并保存输出 | `scripts/invoke_save.py` |
| 只读审计 `.eprj2` 工程结构、分支、文档引用与 `.epro2` 备份 | `scripts/check_eprj2.py` |
| 从 `.eprj2` 通过 JLCEDA API 导出 PCB 几何快照 | `scripts/export_pcb_snapshot.py` |
| 升级客户端后探查 Line/Via/Pad/Component/Polyline 字段与 DRC 规则配置 | `scripts/probe_eda_api.js` |
| 实时输出 DRC 分类计数与飞线明细（按 2/4 层切规则） | `scripts/check_pcb_drc_ratlines.js` |
| 基于 PCB 快照的启发式布局评分（非 CuMind 模型分） | `scripts/score_pcb_layout.py` |
| 原理图 6 大图论与几何硬断言离线校验 | `scripts/check_sch_graph.py` |
| PCB 5 大几何不变量（纯 135°/过孔阻焊桥/异网净距）离线校验 | `scripts/check_pcb_geom.py` |
| Gerber `G36..G37` 死铜孤岛与多孔缝合反解析（默认严查碎铜，可选 `--expect-teardrops`） | `scripts/check_gerber_g36.py` |
| 等效泪滴生成与回退（无原生 API，基于 `pcb_PrimitiveFill`，写前备份 + DRC 自动裁剪/回滚） | `scripts/add_teardrops.py` |
| 通用单层 A* 布线骨架（同层双焊盘、45° 约束；不含过孔与 DRC） | `scripts/pcb_astar_router_template.py` |
| 基于快照的离线几何 DRC-lite 预检 + 违例分簇（不建模孔/槽/丝印） | `scripts/pcb_offline_drc.py` |
| 快照走线编辑/路由器 plan（删/加线、删/加过孔、整网拆旧）→ 离线校验 → EDA 推送 JS（内置删除等待，避免竞态） | `scripts/pcb_edit_apply.py` |
| 多端整网 / 单焊盘多层 A* 路由器（2 mil 网格、45°/135° 转向约束、避盘中孔与孔、过孔去重） | `scripts/pcb_multilayer_router.py` |
| DRC 清零到 0 的分簇处理、铺铜孤岛修补与收尾流程（含数值速查与坑清单） | `references/pcb-drc-cleanup-playbook.md` |

## 交付时的沟通

报告结果时给出可核验的数字：器件数/网络数/连接引脚数/NC 数、DRC 违规数、飞线数、走线段数/过孔数、Gerber 孤岛数、缝合过孔覆盖率，并注明备份文件路径与制造文件路径。任何一项未验证就如实说明"未验证"，不要用"应该没问题"代替实测。
