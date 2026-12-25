# JLCEDA Board Design Skill

参赛话题：#嘉立创EDA AI生态热身赛

AI agent skill for JLCEDA Pro (EasyEDA Pro) schematic and PCB design, covering an offline-first workflow, hardware selection rules, EDA API guardrails, and release checks.

[中文说明](#中文说明) | [English](#english)

## 中文说明

### 简介

本仓库是一个面向 AI Agent 的嘉立创 EDA 专业版（JLCEDA Pro / EasyEDA Pro）画板技能。它覆盖从需求冻结、原理图搭建、PCB 布局布线到 DRC、Gerber 反解析和制造文件导出的完整流程，重点解决“怎么画、按什么顺序画、哪些坑不能踩”，而不是替代 CLI/API 文档本身。

适用对象是工作频率和边沿速率处于常规 FR-4 范围的中低速嵌入式硬件（约 DC~50 MHz），包括 MCU/SoC 核心板与底板、无线物联网节点、USB/UART/RS-485/CAN 通信板、传感器与 ADC 采集板、12V/24V 与锂电池电源管理板、继电器/电机/MOS 驱动板，以及按键、编码器、OLED/FPC 显示扩展板。

本技能不面向 DDR 高速内存、千兆以太网、HDMI、PCIe 等 GHz 级 SerDes，也不替代精密射频阻抗匹配网络的专业设计流程。

### 主要能力

- **半离线安全流程**：强制使用 `HALF_OFFLINE` 模式，以本地 `.eprj2` 为唯一事实源；写入前备份并原地修改原工程，写入后显式保存并核对磁盘状态。
- **原理图自动化**：A4/A3 自适应图幅、模块化彩色虚线分区、三级连线、立创基础库优先选型、网表零差异校验。
- **硬件选型规则**：覆盖电源树、防反接/防倒灌、LDO/MLCC 选型、Type-C、通信接口、模拟采集、继电器/MOS 驱动和 MCU 最小系统。
- **2/4 层自适应 PCB**：叠层选择、模块化布局、功率线宽、细间距扇出、纯 135° 无直角布线、参考平面与缝合过孔。
- **多方案布局评估（可选）**：借鉴 CuMind 的四方案思路，支持关键链路、通道、电源回流、空间装配四类候选，同条件试布后对比并由用户选版。
- **可制造性检查**：DRC 分簇清零、飞线、等效泪滴脚本（`scripts/add_teardrops.py`）、Gerber `G36..G37` 死铜反解析、双面功能丝印和多模态截图终检。
- **API 防护**：记录 JLCEDA Pro `V4.1.128` 基线及 `V4.1.140` 差异、接口陷阱、参数约束和保存/复检时序。
- **工程结构审计**：只读检查 `.eprj2` 的 SQLite 完整性、分支、板/原理图/PCB 文档引用与历史记录，并定位最新 `.epro2` 备份。
- **`.eprj2` 几何导出、离线 DRC 与布局评分**：通过 JLCEDA API 只读导出 PCB 快照，运行几何断言、DRC-lite 违例分簇、多层 A* 重布、局部编辑推送和本地启发式布局评分。
- **官方 Skill 伴生架构**：可叠加 `easyeda-cli` 和 `easyeda-format`，同时保留无官方 Skill 时的本地回退路径；提供默认干跑、显式 `--yes` 才执行的安装脚本。
- **交付闭环**：Gerber、BOM、CPL 导出与 8 项投板出厂 CheckList。

### 工作流

1. 确认 `HALF_OFFLINE` 模式、EDA Session 和工程备份。
2. 冻结板型、供电树、层数、封装工艺和结构约束。
3. 分区绘制原理图并完成网表、DRC 与视觉检查。
4. 离线计算布局和布线几何，确认碰撞、间距和角度断言全部通过；整板布局/重构可先生成多套候选，同条件试布后由用户选版。
5. 批量写入 PCB，执行铺铜、缝合、DRC 和 Gerber 反解析。
6. 导出 Gerber/BOM/CPL，完成投板前检查并报告可核验数字。

### 快速开始

```bash
git clone https://github.com/Mouren-Lee/jlceda-board-design.git
```

将克隆后的目录放入你的 Agent 技能目录，或让 Agent 直接读取本仓库的 `SKILL.md`。`SKILL.md` 是入口，`references/` 中的文档应按当前任务按需读取，不要一次性全部加载。

建议环境：

- 嘉立创 EDA 专业版 `V4.1.128` 基线（`V4.1.140` 差异见 `references/api-pitfalls.md`），`HALF_OFFLINE` 半离线模式
- `lceda-pro.exe` CLI
- Windows + PowerShell
- Python 3（用于离线几何计算与校验脚本）
- 支持 `SKILL.md` 的 AI Agent

其他 JLCEDA Pro 版本请先以客户端 `--help` 和 `doc api` 输出核对实际接口。

### 安全约束

- 不要直接写入 `.eprj2` 的 SQLite 数据库；所有工程修改必须通过 EDA API。
- 任何写操作前先复制 `.eprj2` 到 `backup/`，随后直接在原工程上修改（不默认创建 `_work` 工作副本，除非用户明确要求保留原工程不动）；写后调用 `save()` 并核对文件时间、大小和未保存状态。
- 不依赖软件自带“移除死铜”结果；必须解析导出 Gerber 的 `G36..G37` 多边形。
- DRC 通过后仍需导出顶/底层渲染图检查丝印遮挡和极性标识。
- 用户正在编辑工程时，不要调用可能切换或阻塞编辑器的导出、激活接口。

GitHub地址:https://github.com/Mouren-Lee/jlceda-board-design

## English

### Overview

This repository provides an AI agent skill for JLCEDA Pro (EasyEDA Pro) schematic and PCB design. It covers the complete workflow from requirement freeze and schematic construction through PCB layout, routing, DRC, Gerber analysis, and manufacturing export. The skill focuses on **how to design, in what order, and which pitfalls to avoid**; it complements rather than replaces the official CLI/API documentation.

It targets general low-to-medium-speed embedded hardware in the DC to approximately 50 MHz range, including MCU/SoC core and carrier boards, wireless IoT nodes, USB/UART/RS-485/CAN interfaces, sensor and ADC boards, 12V/24V and lithium-battery power management, relay/motor/MOS driver boards, and button, encoder, OLED, or FPC display boards.

It is not intended for DDR memory, Gigabit Ethernet, HDMI, PCIe, or other GHz-class SerDes designs, and does not replace a dedicated RF impedance-matching workflow.

### Highlights

- **Offline-first safety workflow**: Requires `HALF_OFFLINE` mode, treats the local `.eprj2` file as the source of truth, backs up before writes, edits the original project in place, and verifies explicit saves on disk.
- **Automated schematic workflow**: Adaptive A4/A3 pages, modular dashed partition frames, three-level connectivity, JLCPCB basic-library preference, and zero-difference netlist checks.
- **Hardware design rules**: Power trees, reverse-current protection, LDO/MLCC selection, Type-C, communication interfaces, analog acquisition, relay/MOS drivers, and MCU minimum systems.
- **Adaptive 2/4-layer PCB workflow**: Stack-up selection, modular placement, power trace sizing, fine-pitch fan-out, 135-degree routing, reference planes, and stitching vias.
- **Optional multi-candidate layout review**: Borrows CuMind's four-candidate approach—key-path, channel, power/return, and space/assembly—with trial routing under identical conditions and user selection.
- **Manufacturability checks**: DRC cluster cleanup, ratlines, equivalent teardrop script (`scripts/add_teardrops.py`), Gerber `G36..G37` dead-copper analysis, dual-side functional silkscreen, and multimodal visual inspection.
- **API guardrails**: Practical constraints and failure modes for the JLCEDA Pro `V4.1.128` half-offline CLI, with `V4.1.140` deltas noted.
- **Project structure audit**: Read-only inspection of `.eprj2` SQLite integrity, branches, board/schematic/PCB document references, history metadata, and the latest `.epro2` backup.
- **`.eprj2` geometry export, offline DRC, and layout scoring**: Reads PCB geometry from `.eprj2` through the JLCEDA API and produces a snapshot for geometry assertions, DRC-lite violation clustering, multi-layer A* rerouting, targeted edit pushes, and heuristic layout scoring.
- **Companion-skill architecture**: Can compose with `easyeda-cli` and `easyeda-format`, with local fallbacks and an opt-in installer that is dry-run by default.
- **Release closure**: Gerber, BOM, and CPL export plus an 8-item pre-production checklist.

### Workflow

1. Verify `HALF_OFFLINE` mode, the EDA session, and the project backup.
2. Freeze board type, power tree, layer count, assembly process, and mechanical constraints.
3. Build the schematic by functional partitions and verify netlist, DRC, and visual checks.
4. Compute placement and routing geometry offline and require all clearance, collision, and angle assertions to pass; for full-board placement or redesign, optionally generate multiple candidates, trial-route them under identical conditions, and let the user select the layout.
5. Write the PCB in batches, then run copper pours, stitching, DRC, and Gerber analysis.
6. Export Gerber/BOM/CPL, complete the release checklist, and report verifiable metrics.

### Quick Start

```bash
git clone https://github.com/Mouren-Lee/jlceda-board-design.git
```

Place the cloned directory in your agent's skills directory, or instruct the agent to read `SKILL.md` directly. `SKILL.md` is the entry point; load files under `references/` on demand instead of loading everything at once.

Recommended environment:

- JLCEDA Pro `V4.1.128` baseline (`V4.1.140` deltas in `references/api-pitfalls.md`) in `HALF_OFFLINE` mode
- `lceda-pro.exe` CLI
- Windows + PowerShell
- Python 3 for offline geometry and verification scripts
- An AI agent that supports `SKILL.md`-based skills

For other JLCEDA Pro versions, verify the actual interface with the client's `--help` and `doc api` output first.

### Safety Rules

- Never write directly to the SQLite database inside `.eprj2`; all project changes must go through the EDA API.
- Back up `.eprj2` to `backup/` before any write, then edit the original project in place (do not create a `_work` copy by default unless the user asks to keep the original untouched); call `save()` and verify timestamps, file size, and unsaved state.
- Do not trust the built-in “remove dead copper” result; parse `G36..G37` polygons from the exported Gerber.
- Even after DRC passes, export top/bottom rendered images to check silkscreen overlap and polarity markings.
- While the user is editing a project, avoid export or activation calls that may switch or block the editor.

## Repository Layout / 目录结构

```text
.
├── SKILL.md
├── docs/
│   ├── JLCEDA_Pro_PCB_Skill_Master_Reference.md  # 人工归档总成（不纳入 Agent 默认路由，冲突以 references/ 为准）
│   └── companion-skills.md                       # 官方 Skill 接入与回退设计
├── references/
│   ├── workflow-sop.md
│   ├── schematic-rules.md
│   ├── hardware-rules.md
│   ├── pcb-rules.md
│   ├── emc-dfm-rules.md                    # EMC 回流/跨分割、滤波/去耦、3W、拼板/光学点与接口补充
│   ├── api-pitfalls.md
│   ├── release-checklist.md
│   └── pcb-drc-cleanup-playbook.md          # DRC 分簇清理/多层 A* 重布/铺铜孤岛修补/收尾流程
└── scripts/
    ├── invoke_save.py
    ├── check_eprj2.py
    ├── install_companions.py
    ├── export_pcb_snapshot.py
    ├── probe_eda_api.js                      # 版本升级后探查字段与 DRC 规则
    ├── check_pcb_drc_ratlines.js
    ├── score_pcb_layout.py
    ├── check_sch_graph.py
    ├── check_pcb_geom.py
    ├── pcb_offline_drc.py                   # 离线几何 DRC-lite + 违例分簇
    ├── pcb_edit_apply.py                    # 走线编辑 + 离线校验 + 推送 JS
    ├── pcb_multilayer_router.py             # 多端/单焊盘多层 A* 路由器（45°/135° 转向约束）
    ├── pcb_astar_router_template.py         # 单层双焊盘 A* 教学骨架
    ├── add_teardrops.py
    └── check_gerber_g36.py
```

`SKILL.md` contains the entry workflow and reference routing. The files under `references/` provide detailed rules, checklists, and API guardrails.
