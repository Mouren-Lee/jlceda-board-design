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

- **半离线安全流程**：强制使用 `HALF_OFFLINE` 模式，以本地 `.eprj2` / `.eprj3` 为唯一事实源；写入前备份文件或整个工程目录并原地修改，写入后显式保存并核对磁盘状态。
- **原理图自动化与静态校验**：A4/A3 自适应图幅、主题自适应工程师实线网格分区（黑底自动绿/白底自动红）、底部居中大标题与 DNP 灰框、三级连线、立创基础库优先选型、`export_sch_snapshot.py` 快照导出、6 大图论断言、文字/本体压线碰撞检测及硬件网表 ERC-Plus 静态检查。
- **硬件选型规则**：覆盖电源树、防反接/防倒灌、LDO/MLCC 选型、Type-C、通信接口、模拟采集、继电器/MOS 驱动和 MCU 最小系统。
- **2/4 层自适应 PCB**：叠层选择、模块化布局、功率线宽、细间距扇出、纯 135° 无直角布线、参考平面与缝合过孔。
- **多方案布局评估（可选）**：借鉴 CuMind 的四方案思路，支持关键链路、通道、电源回流、空间装配四类候选，同条件试布后对比并由用户选版。
- **可制造性检查**：DRC 分簇清零、反弹或连续两次无进展的修复熔断与回滚、飞线、等效泪滴脚本（`scripts/add_teardrops.py`）、Gerber 与快照一致性、Gerber `G36..G37` 死铜反解析、双面功能丝印和多模态截图终检。
- **API 防护**：记录 JLCEDA Pro `V4.1.148` 基线、`V4.1.140` / `V4.1.128` 兼容差异、接口陷阱、参数约束和保存/复检时序。
- **工程结构审计**：只读检查 `.eprj2` 的 SQLite 完整性、分支和文档引用，以及 `.eprj3` 的索引、跨文档引用与 `.esch2/.epcb2/.epan2` 记录流。
- **`.eprj3` 离线只读诊断**：无 EDA 会话时可用 `scripts/parse_eprj3_board.py` 解析 `.epcb2` 记录流，输出带 `fidelity` 标记的非权威 board model，仅用于 advisory 审板；`.eprj2` 几何不解析。
- **`.eprj2` / `.eprj3` 几何导出、离线 DRC 与布局评分**：通过 JLCEDA API 只读导出 PCB 快照，运行几何断言、DRC-lite 违例分簇、多层 A* 重布、局部编辑推送和本地启发式布局评分。
- **可验证审板报告**：以 `rules/constraints.json` 为审板可评估规则源，把几何门禁（含 QFN/PowerPAD 散热孔分级）、离线 DRC、原生 DRC/Gerber 证据、丝印压焊盘检查（PL-22）、布局评分（支持阶段 4 纯摆件与布线完成两阶段）和路线提示汇总为带规则 ID、观测值/阈值、证据位置和覆盖边界的 JSON / 单文件 HTML 报告。
- **官方 Skill 伴生架构**：可叠加 `easyeda-cli`、`easyeda-format` 和按需 `easyeda-api`，同时保留无官方 Skill 时的本地回退路径；提供默认干跑、显式 `--yes` 才执行的安装脚本。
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

也可从 GitHub Releases 下载最新安装包，或直接使用仓库内的 `output/jlceda-board-design-v1.2.2.zip`（同目录附 `.sha256` 校验文件），解压后将 `jlceda-board-design/` 整个目录放入 Agent 技能目录。需要重新打包时运行 `python scripts/build_install_zip.py`（默认读取根目录 `VERSION`，也可用 `--version` 指定），产物按版本号命名，为可复现的确定性压缩包。

GitHub Releases 的标题与说明采用中英双语（中文在前、English 在后），包含变更内容、验证结果、安装包名称与 SHA-256。

建议环境：

- 嘉立创 EDA 专业版 `V4.1.148` 基线（兼容 `V4.1.140` / `V4.1.128`，差异见 `references/api-pitfalls.md`），`HALF_OFFLINE` 半离线模式
- `lceda-pro.exe` CLI
- Windows + PowerShell
- Python 3（用于离线几何计算与校验脚本）
- 支持 `SKILL.md` 的 AI Agent

其他 JLCEDA Pro 版本请先以客户端 `--help` 和 `doc api` 输出核对实际接口。

### 可运行测试案例

仓库包含 3 个离线可运行案例，不需要 `pytest`、第三方 Python 包或运行中的 JLCEDA Pro 客户端。

安装步骤：

```powershell
git clone https://github.com/Mouren-Lee/jlceda-board-design.git
cd jlceda-board-design
python --version
```

要求 Python 3.10+；无需 `pip install`。AT32 合成夹具可用 `python tests/fixtures/build_synthetic_fixtures.py` 重建。

运行全部案例：

```powershell
python tests/run_cases.py
```

单独运行：

```powershell
python tests/case_usb_ttl_232_485.py
python tests/case_stm32f103c8t6_minsys.py
python tests/case_at32f407rct7_minsys.py
```

| 案例 | 输入 | 预期结果 |
| :--- | :--- | :--- |
| `USB_TTL_232_485` | 真实工程导出的 PCB 快照（58 器件 / 189 焊盘 / 463 走线 / 138 过孔 / 38 网络） | `check_pcb_geom.py` 稳定检出 16 处已知角度问题（13 处 90°、3 处 45°），`pcb_offline_drc.py` 0 违例，布局分 `59.17/C`；案例脚本断言这些已知结果后输出 `PASS` |
| `STM32F103C8T6_MinSys` | 真实工程导出的 4 层 PCB 快照（53 器件 / 217 焊盘 / 361 走线 / 61 过孔 / 62 网络） | 6.0 mil 几何检查 0 错误、离线 DRC 0 违例；score 默认 6.5 mil 额外记录 3 处临界间距，布局分 `78.52/B`；输出 `PASS` |
| `AT32F407RCT7_MinSys` | 按 35 × 60 mm、4 层、L15/L16 20H 内缩结构生成的确定性快照夹具（12 器件 / 35 焊盘 / 14 走线 / 4 过孔 / 13 网络） | 6.0 mil 几何检查 0 错误、20H 检查 0 错误、离线 DRC 0 违例，布局分 `94.17/A`；输出 `PASS` |

统一入口的最终预期输出为 `ALL 3 TEST CASES PASSED`。USB 案例中 `check_pcb_geom.py` 返回非零是预期行为，因为它正在验证已知问题能够被检出；案例脚本本身应输出 `PASS`。

可复现案例档案位于 `cases/at32f407rct7_minsys/`：包含确定性 4 层合成快照、`expected/summary.json`、`SHA256SUMS` 和 `verify.py`。运行 `python cases/at32f407rct7_minsys/verify.py` 可复核 20H、几何、离线 DRC、布局评分与 RT-32/L18 提示输出；该案例明确标注为合成夹具，不替代真实工程验收。

规则表与审板报告另有独立离线测试；客户端版本升级后可用 `tests/run_live_smoke.py` 对本地测试工程做单会话只读真机全链路回归（含前后内容 SHA-256 零改动校验）：

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python tests/run_live_smoke.py <本地测试工程.eprj2或.eprj3目录>
```

`ACCEPTANCE.md` 记录本轮目标、证据路径和待验边界；`.github/workflows/ci.yml` 会在 Ubuntu 与 Windows 上运行脚本编译检查、单元测试和 3 个离线回归案例。

### 可验证审板报告

```powershell
python scripts/pcb_review.py tmp/pcb_snapshot.json `
  --output-json tmp/pcb_review.json `
  --output-html tmp/pcb_review.html
```

`pcb_review.py` 只读汇总 `rules/constraints.json`、几何门禁、离线 DRC、布局评分和路线提示（含 RT-32 焊盘出线、L18 回流地孔候选）。JSON 报告保留每条规则的观测值/阈值/来源、P0/P1/P2 问题、覆盖边界，以及 snapshot 与规则表的 SHA-256（Secure Hash Algorithm 256，安全哈希算法）指纹；HTML 报告为单文件，支持图层开关、滚轮缩放、拖拽平移和问题定位。独立会话运行的原生 DRC 结果可用 `--native-drc <native_drc.json>` 接入，Gerber 包可用 `--gerber <Gerber.zip>` 接入一致性检查与 G36 死铜检查。`hard_gate_status` 与 `delivery_status` 分开：`local_gates_passed` 只表示已评估的本地规则通过，**仍不代表可投板**；BOM/CPL 与最终制造放行仍须另行实测。详细 schema、状态语义与限制见 `references/review-report.md`。

制造包可用官方 API 直接导出（不弹保存框）：

```powershell
python scripts/export_manufacture.py Project/<工程>.eprj2 --output-dir manufacture
```

脚本在独立 headless `HALF_OFFLINE` 会话中调用 `getGerberFile / getBomFile / getPickAndPlaceFile`，以 Base64 回传并写出 `Gerber.zip`、`BOM.csv`、`CPL.csv` 和 `manufacture_manifest.json`（含 SHA-256 指纹）。导出的 `Gerber.zip` 可直接交给 `pcb_review.py --gerber` 复核；`BOM.csv` / `CPL.csv` 为 UTF-16LE + 制表符文本。

### 安全约束

- 不要直接写入 `.eprj2` 的 SQLite 数据库，也不要绕过 EDA API 手改 `.eprj3` 工程源文件；所有工程修改必须通过 EDA API。
- 任何写操作前先备份 `.eprj2` 文件或整个 `.eprj3` 工程目录到 `backup/`，随后直接在原工程上修改（不默认创建 `_work` 工作副本，除非用户明确要求保留原工程不动）；写后调用 `save()` 并核对文件时间、大小和未保存状态。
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

- **Offline-first safety workflow**: Requires `HALF_OFFLINE` mode, treats the local `.eprj2`/`.eprj3` project as the source of truth, backs up the file or entire project folder before writes, edits the original project in place, and verifies explicit saves on disk.
- **Automated schematic & static ERC-Plus workflow**: Adaptive A4/A3 pages, theme-adaptive solid-grid partitions (auto-green on dark theme / auto-red on light theme), centered bottom titles and DNP gray masks, three-level connectivity, JLCPCB basic-library preference, `export_sch_snapshot.py` read-only snapshot export, 6 graph invariants, text/body wire-collision checks, and netlist-level hardware ERC-Plus lint.
- **Hardware design rules**: Power trees, reverse-current protection, LDO/MLCC selection, Type-C, communication interfaces, analog acquisition, relay/MOS drivers, and MCU minimum systems.
- **Adaptive 2/4-layer PCB workflow**: Stack-up selection, modular placement, power trace sizing, fine-pitch fan-out, 135-degree routing, reference planes, and stitching vias.
- **Optional multi-candidate layout review**: Borrows CuMind's four-candidate approach—key-path, channel, power/return, and space/assembly—with trial routing under identical conditions and user selection.
- **Manufacturability checks**: DRC cluster cleanup, repair circuit-breaker with rollback after regression or two non-improving attempts, ratlines, equivalent teardrop script (`scripts/add_teardrops.py`), Gerber-to-snapshot consistency, Gerber `G36..G37` dead-copper analysis, dual-side functional silkscreen, and multimodal visual inspection.
- **API guardrails**: Practical constraints and failure modes for the JLCEDA Pro `V4.1.148` half-offline CLI, with `V4.1.140` / `V4.1.128` compatibility deltas noted.
- **Project structure audit**: Read-only inspection of `.eprj2` SQLite integrity, branches, and document references, plus `.eprj3` indexes, cross-document references, and `.esch2/.epcb2/.epan2` record streams.
- **`.eprj3` offline read-only diagnostics**: Without an EDA session, `scripts/parse_eprj3_board.py` parses the `.epcb2` record stream into a non-authoritative board model with `fidelity` flags for advisory review only; `.eprj2` geometry is not parsed offline.
- **`.eprj2`/`.eprj3` geometry export, offline DRC, and layout scoring**: Reads PCB geometry from the project through the JLCEDA API and produces a snapshot for geometry assertions, DRC-lite violation clustering, multi-layer A* rerouting, targeted edit pushes, and heuristic layout scoring.
- **Verifiable review report**: Uses `rules/constraints.json` as the machine-readable source for review-evaluable rules and combines geometry gates (with QFN/PowerPAD thermal-via grading), offline DRC, native DRC/Gerber evidence, silkscreen-over-pad checks (PL-22), stage-aware layout scoring, and route-hygiene hints into JSON / standalone HTML reports with rule IDs, observed values/thresholds, evidence locations, and coverage limits.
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

Alternatively, download the latest install archive from GitHub Releases, or use `output/jlceda-board-design-v1.2.2.zip` in the repository (a `.sha256` checksum file sits next to it), and place the extracted `jlceda-board-design/` folder in your agent's skills directory. Rebuild it with `python scripts/build_install_zip.py` (it reads `VERSION` by default, or accepts `--version`); the archive is version-named, deterministic, and reproducible.

GitHub Releases use bilingual Chinese/English titles and notes (Chinese first, English second), covering changes, verification results, archive name, and SHA-256.

Recommended environment:

- JLCEDA Pro `V4.1.148` baseline (`V4.1.140` / `V4.1.128` compatibility deltas in `references/api-pitfalls.md`) in `HALF_OFFLINE` mode
- `lceda-pro.exe` CLI
- Windows + PowerShell
- Python 3 for offline geometry and verification scripts
- An AI agent that supports `SKILL.md`-based skills

For other JLCEDA Pro versions, verify the actual interface with the client's `--help` and `doc api` output first.

### Runnable Test Cases

The repository includes three offline runnable cases. They require neither `pytest` nor a running JLCEDA Pro client.

Installation:

```powershell
git clone https://github.com/Mouren-Lee/jlceda-board-design.git
cd jlceda-board-design
python --version
```

Python 3.10+ is required; no `pip install` is needed. The AT32 synthetic fixture can be regenerated with `python tests/fixtures/build_synthetic_fixtures.py`.

Run all cases:

```powershell
python tests/run_cases.py
```

Run one case:

```powershell
python tests/case_usb_ttl_232_485.py
python tests/case_stm32f103c8t6_minsys.py
python tests/case_at32f407rct7_minsys.py
```

| Case | Input | Expected result |
| :--- | :--- | :--- |
| `USB_TTL_232_485` | PCB snapshot exported from the real project (58 components / 189 pads / 463 tracks / 138 vias / 38 nets) | `check_pcb_geom.py` detects 16 known angle findings (13 at 90°, 3 at 45°), `pcb_offline_drc.py` reports 0 violations, and the layout score is `59.17/C`; the case script asserts these known findings and prints `PASS` |
| `STM32F103C8T6_MinSys` | 4-layer PCB snapshot exported from the real project (53 components / 217 pads / 361 tracks / 61 vias / 62 nets) | At 6.0 mil, geometry reports 0 errors and offline DRC reports 0 violations; the score's default 6.5 mil pass records 3 tight clearances and yields `78.52/B`; prints `PASS` |
| `AT32F407RCT7_MinSys` | Deterministic fixture for a 35 × 60 mm 4-layer board with L15/L16 20H pullback (12 components / 35 pads / 14 tracks / 4 vias / 13 nets) | At 6.0 mil, geometry reports 0 errors, 20H reports 0 errors, offline DRC reports 0 violations, and the layout score is `94.17/A`; prints `PASS` |

The combined runner must finish with `ALL 3 TEST CASES PASSED`. In the USB case, a non-zero exit from `check_pcb_geom.py` is expected because the case verifies detection of known findings; the case script itself prints `PASS`.

A reproducible case archive lives in `cases/at32f407rct7_minsys/`: it contains a deterministic 4-layer synthetic snapshot, `expected/summary.json`, `SHA256SUMS`, and `verify.py`. Run `python cases/at32f407rct7_minsys/verify.py` to verify 20H, geometry, offline DRC, layout scoring, and RT-32/L18 advisory output; the case is explicitly marked synthetic and does not replace a real-project acceptance run.

The constraint registry and review report also have offline unit tests; after upgrading the JLCEDA Pro client, run `tests/run_live_smoke.py` against a local test project for a single-session read-only live regression check (with pre/post SHA-256 immutability verification):

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python tests/run_live_smoke.py <local-project.eprj2-or-eprj3-dir>
```

`ACCEPTANCE.md` records the goals, evidence paths, and verification boundaries for this iteration; `.github/workflows/ci.yml` runs compile checks, unit tests, and the three offline regression cases on Ubuntu and Windows.

### Verifiable Review Report

```powershell
python scripts/pcb_review.py tmp/pcb_snapshot.json `
  --output-json tmp/pcb_review.json `
  --output-html tmp/pcb_review.html
```

`pcb_review.py` is read-only and combines `rules/constraints.json`, geometry gates, offline DRC, layout scoring, and route-hygiene hints (including RT-32 pad-exit and L18 return-via candidates). The JSON report keeps each rule's observed value, threshold, source, P0/P1/P2 findings, coverage gaps, and SHA-256 fingerprints of the snapshot and rule registry. The HTML report is self-contained and supports layer toggles, wheel zoom, drag panning, and finding navigation. Native DRC results from an independent session can be attached with `--native-drc <native_drc.json>`, and a Gerber package can be attached with `--gerber <Gerber.zip>` for consistency and G36 dead-copper checks. `hard_gate_status` and `delivery_status` are separate: `local_gates_passed` covers only the evaluated local rules and **does not authorize fabrication**; BOM/CPL and final manufacturing release must still be verified separately. See `references/review-report.md` for the schema, status semantics, and limits.

Manufacturing files can be exported directly through the official APIs without a save dialog:

```powershell
python scripts/export_manufacture.py Project/<project>.eprj2 --output-dir manufacture
```

The script opens an independent headless `HALF_OFFLINE` session, calls `getGerberFile / getBomFile / getPickAndPlaceFile`, returns the `File` payloads as Base64, and writes `Gerber.zip`, `BOM.csv`, `CPL.csv`, and `manufacture_manifest.json` with SHA-256 fingerprints. The exported `Gerber.zip` can be passed to `pcb_review.py --gerber`; `BOM.csv` / `CPL.csv` are UTF-16LE tab-separated text.

### Safety Rules

- Never write directly to the SQLite database inside `.eprj2`, and do not bypass the EDA API to hand-edit `.eprj3` source files; all project changes must go through the EDA API.
- Back up the `.eprj2` file or the entire `.eprj3` project folder to `backup/` before any write, then edit the original project in place (do not create a `_work` copy by default unless the user asks to keep the original untouched); call `save()` and verify timestamps, file size, and unsaved state.
- Do not trust the built-in “remove dead copper” result; parse `G36..G37` polygons from the exported Gerber.
- Even after DRC passes, export top/bottom rendered images to check silkscreen overlap and polarity markings.
- While the user is editing a project, avoid export or activation calls that may switch or block the editor.

## Repository Layout / 目录结构

```text
.
├── ACCEPTANCE.md
├── .github/workflows/ci.yml
├── SKILL.md
├── VERSION                                   # 发布版本号（SemVer），供打包脚本读取
├── docs/
│   ├── JLCEDA_Pro_PCB_Skill_Master_Reference.md  # 人工归档总成（不纳入 Agent 默认路由，冲突以 references/ 为准）
│   └── companion-skills.md                       # 官方 Skill 接入与回退设计
├── rules/
│   └── constraints.json                          # 机读规则、阈值、证据字段与硬门禁/提示级别
├── references/
│   ├── workflow-sop.md
│   ├── schematic-rules.md
│   ├── hardware-rules.md
│   ├── pcb-rules.md
│   ├── emc-dfm-rules.md                    # EMC 回流/跨分割、滤波/去耦、3W、拼板/光学点与接口补充
│   ├── api-pitfalls.md
│   ├── release-checklist.md
│   ├── pcb-drc-cleanup-playbook.md          # DRC 分簇清理/多层 A* 重布/铺铜孤岛修补/收尾流程
│   └── review-report.md                     # 只读审板报告、覆盖边界与规则表说明
├── tests/
│   ├── run_cases.py                          # 运行全部 3 个离线测试案例
│   ├── run_live_smoke.py                     # 客户端升级后单会话只读真机全链路回归冒烟
│   ├── case_usb_ttl_232_485.py
│   ├── case_stm32f103c8t6_minsys.py
│   ├── case_at32f407rct7_minsys.py
│   ├── test_pcb_review.py                    # 规则表与审板报告离线单元测试
│   ├── test_gerber_gate.py                   # Gerber 一致性与 G36 集成离线测试
│   ├── test_drc_guard.py                     # DRC 熔断与工程快照恢复测试
│   ├── test_export_manufacture.py            # 制造文件导出辅助函数测试
│   └── fixtures/                             # 真实工程快照与 AT32 合成夹具
└── scripts/
    ├── _eda_client.py                       # 统一客户端探测、doctor 冷启动预热与整目录路径解析底座
    ├── build_install_zip.py                 # 按 VERSION 生成 output/ 下的可复现安装压缩包与 SHA-256
    ├── invoke_save.py
    ├── check_eprj2.py
    ├── check_eprj3.py
    ├── install_companions.py
    ├── export_sch_snapshot.py               # .eprj2 / .eprj3 原理图图论与文字/本体包围盒快照
    ├── export_pcb_snapshot.py               # .eprj2 / .eprj3 PCB 几何与丝印快照
    ├── export_manufacture.py                 # Gerber / BOM / CPL 制造包导出与 manifest
    ├── probe_eda_api.js                      # 版本升级后探查字段与 DRC 规则
    ├── check_pcb_drc_ratlines.js
    ├── score_pcb_layout.py
    ├── check_sch_graph.py
    ├── check_pcb_geom.py
    ├── check_gerber_consistency.py           # Gerber 与工程快照一致性门禁
    ├── pcb_offline_drc.py                   # 离线几何 DRC-lite + 违例分簇
    ├── pcb_edit_apply.py                    # 走线编辑 + 离线校验 + 推送 JS
    ├── drc_guard.py                          # DRC 历史熔断与文件/目录级快照恢复
    ├── rule_registry.py                     # 规则表读取、校验与通用规则求值
    ├── pcb_review.py                        # 只读审板 JSON / HTML 报告流水线
    ├── render_pcb_review_html.py            # 单文件交互式 HTML 审板报告
    ├── pcb_multilayer_router.py             # 多端/单焊盘多层 A* 路由器（45°/135° 转向约束）
    ├── pcb_astar_router_template.py         # 单层双焊盘 A* 教学骨架
    ├── add_teardrops.py
    └── check_gerber_g36.py
```

`SKILL.md` contains the entry workflow and reference routing. The files under `references/` provide detailed rules, checklists, and API guardrails.
