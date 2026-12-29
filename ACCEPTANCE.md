# 验收表（ACCEPTANCE）

> 本表用于记录“把工程经验变成可验证交付物”这一轮实现的目标、证据和验证边界。状态只允许填写：`通过` / `待验` / `未纳入本轮`。

| 编号 | 目标 | 证据路径 | 复现或判定方法 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| A1 | 规则、阈值和证据字段机读化 | `rules/constraints.json`、`scripts/rule_registry.py` | `python -m unittest discover -s tests -p "test_*.py" -v`；检查 schema、阈值、条件规则与重复 ID 拒绝 | 通过 |
| A2 | 几何检查和离线 DRC 默认使用同一规则源 | `scripts/check_pcb_geom.py`、`scripts/pcb_offline_drc.py`、`scripts/pcb_edit_apply.py` | 单元测试断言模块默认阈值与规则表一致；覆盖阈值改变后门禁结果随规则表变化 | 通过 |
| A3 | 只读审板 JSON 报告 | `scripts/pcb_review.py`、`tests/test_pcb_review.py` | 对真实 USB/STM32 快照和 AT32 合成夹具运行 `review_snapshot`；检查 `delivery_status`、`hard_gate_status`、`rule_results`、`findings` 与证据位置 | 通过 |
| A4 | 单文件交互式 HTML 报告 | `scripts/render_pcb_review_html.py`、`scripts/pcb_review.py`、`tests/test_pcb_review.py` | 检查生成 HTML 包含内联 SVG、图层开关、缩放/拖拽脚本、问题定位按钮，且不依赖外部脚本或样式 | 通过 |
| A5 | 未知状态不冒充通过 | `scripts/pcb_review.py`、`rules/constraints.json`、`cases`/`fixtures` | 无内层铺铜的 STM32 快照返回 `pour_20h_status=not_observable`；含内层铺铜的 AT32 夹具返回 `verified` 并实际执行 20H 检查 | 通过 |
| A6 | 离线回归和单元测试可持续运行 | `tests/run_cases.py`、`tests/test_pcb_review.py` | 本机运行 `python tests/run_cases.py` 与 `python -m unittest discover -s tests -p "test_*.py" -v` | 通过 |
| A7 | GitHub Actions 在 Ubuntu 与 Windows 上自动复跑 | `.github/workflows/ci.yml` | push/PR 后查看 CI 结果；已核对 Ubuntu 与 Windows 双平台均通过 | 通过 |
| A8 | EDA 原生 DRC 结果接入与真实工程复测 | `scripts/pcb_review.py`、`scripts/check_pcb_drc_ratlines.js`、`tests/test_pcb_review.py` | 独立 headless 会话执行原生 DRC；用 `--native-drc` 接入报告。当前真实工程实测 `drcTotal=105`、`ratTotal=84`，报告正确判为 `blocked` | 通过 |
| A9 | Gerber 一致性与 G36 死铜机检 | `scripts/check_gerber_consistency.py`、`scripts/check_gerber_g36.py`、`scripts/pcb_review.py`、`tests/test_gerber_gate.py` | `python -m unittest tests.test_gerber_gate -v`；覆盖板框、铜层文件、过孔钻孔、可选位号身份、G36 孤岛、长圆焊盘精确几何与 `--gerber` 报告接入 | 通过 |
| A10 | 真实工程 Gerber/BOM/CPL 导出与制造包一致性 | `scripts/export_manufacture.py`、`tests/test_export_manufacture.py`、`scripts/check_gerber_consistency.py`、`scripts/pcb_review.py` | 对带铺铜备份工程运行 `python scripts/export_manufacture.py <工程.eprj2> --output-dir <dir>`；导出 Gerber 189,735 B / BOM 4,066 B / CPL 18,486 B，`--gerber --expect-teardrops` 报告 `GER-01-CONSISTENCY=pass`（板框 27×53 mm、118 过孔、4 铜层、43/43 位号一致）。该备份板仍因 G36 19 项与 20H 2 项被 `blocked`，最终放行未通过 | 通过 |
| A11 | DRC 迭代熔断、反弹检测与工程快照恢复 | `scripts/drc_guard.py`、`tests/test_drc_guard.py`、`references/pcb-drc-cleanup-playbook.md` §2.1 | 运行 `python -m unittest tests.test_drc_guard -v`；覆盖历史反弹、连续两次无进展、文件/目录快照校验与恢复 | 通过 |
| A12 | `.eprj2` 几何离线解析 | `references/review-report.md` §5 | 不逆向不透明的 `history_data.dataStr`；`.eprj2` 几何继续只走 EDA API | 未纳入本轮 |
| A13 | 焊盘出线方向（RT-32）与回流地孔距离（L18）提示 | `rules/constraints.json`、`scripts/pcb_review.py`、`tests/test_pcb_review.py` | `python -m unittest discover -s tests -p "test_*.py" -v`；验证本地坐标出线分类、提前转弯、参考平面条件、中心距阈值与审板规则接入 | 通过 |
| A14 | 可复现案例档案（确定性合成 4 层快照） | `cases/at32f407rct7_minsys/`、`README.md`、`DESIGN.md`、`expected/summary.json`、`SHA256SUMS`、`verify.py` | `python cases/at32f407rct7_minsys/verify.py`；核对输入/期望文件 SHA-256、硬门禁、20H、离线 DRC、布局评分与 RT-32/L18 指标 | 通过 |
| A15 | 高风险脚本离线冒烟自动化 | `tests/test_tool_smoke.py` | `python -m unittest tests.test_tool_smoke -v`；覆盖 `.eprj2`/`.eprj3` 最小项目审计、原理图图检查、泪滴计划、A* 布线与编辑双门禁 | 通过 |
| A16 | `.eprj3` 文件夹工程只读审计实测 | `scripts/check_eprj3.py`、`Test_Project/STM32F103C8T6_MinSys_eprj3` | 对文件夹工程运行 `python scripts/check_eprj3.py <project> --json`；核对通过状态、0 errors / 0 warnings 与目录内文件哈希不变 | 通过 |
| A17 | `.eprj3` 目录/索引只读快照导出 | `scripts/export_pcb_snapshot.py`、`scripts/export_manufacture.py`、`tests/test_tool_smoke.py` | 对 `.eprj3` 目录与索引文件分别导出快照；核对目录解析、53 器件 / 217 焊盘 / 361 走线 / 61 过孔 / 62 网络与审板结果一致，且工程内容哈希不变 | 通过 |
| A18 | `.eprj3` 记录流只读解析器（审板用 board model） | `scripts/parse_eprj3_board.py`、`tests/test_eprj3_parser.py`、`scripts/pcb_review.py` | `python -m unittest tests.test_eprj3_parser -v`；真实工程对照 API 快照，核对器件/焊盘/走线/过孔/板框与 advisory 指标；验证 `fidelity.authoritative=false` 与 `delivery_status=review_required` 保护 | 通过 |
| A19 | 跨平台案例校验和与 CI 双平台通过 | `.gitattributes`、`cases/at32f407rct7_minsys/`、`tests/fixtures/build_synthetic_fixtures.py` | 统一案例 JSON 与 `SHA256SUMS` 为 LF；运行 `python cases/at32f407rct7_minsys/verify.py` 及 GitHub Actions Ubuntu/Windows 双平台验证 | 通过 |

## 当前已知边界

- `local_gates_passed` 只表示已评估的本地规则通过，不表示已获得原生 DRC、Gerber 或制造放行。
- snapshot 不包含铺铜几何时，20H 与悬空线头锚定检查无法完成；报告分别标记为 `not_observable` / 不执行。
- P1/P2 路线项是启发式候选，不构成电气短路证明；必须结合局部图、网络、焊盘归属和最终铜形复核。
- 当前已纳入 Gerber 一致性与 G36 死铜机检，并在带铺铜备份工程上完成真实 Gerber/BOM/CPL 导出与一致性验证；该备份板仍因 G36 19 项与 20H 2 项被 `blocked`，最终投板放行须在 DRC/飞线清零后的版本上重新导出复核。
- `.eprj3` 已有 `.epcb2` 记录流只读解析器，但输出为非权威 board model，仅供 advisory/离线诊断，不替代 API 快照、原生 DRC 或正式放行；`.eprj2` 几何不解析。RT-32/L18 是 advisory（提示级规则），不构成封装方向或回流完整证明。

## 最近一次实机验证（2026-12-28）

- 工程：`STM32F103C8T6_MinSys.eprj2`（Test_Project）；只读快照为 53 器件 / 217 焊盘 / 361 走线 / 61 过孔 / 62 网络；核心几何与仓库内同名回归夹具一致，新 exporter 额外保留空的 `pours` / `regions` 字段。
- 仅 snapshot 审板：`hard_gate_status=pass`、`delivery_status=review_required`；几何 6.0 mil 0 错误、离线 DRC 0、布局分 `78.52/B`；提示项为穿器件中心 6、碎片段 61、长 45° 斜线 27。snapshot 未包含内层铺铜，因此 20H 明确标记 `not_observable`。
- 独立 headless 会话、`JLCPCB Capability(Multiple Layers Board)` 原生 DRC：`drcTotal=105`（`otherClearance/Other Spacing=2`、`copperThickness1oz/Safe Spacing=5`、`Common/No Connection=98`），`ratTotal=84`。
- 将原生结果传给 `--native-drc` 后：`delivery_status=blocked`，P0 为 `DRC-01-NATIVE=105` 与 `RAT-01-NATIVE=84`；这说明报告能把真实工程的原生失败拦住，而不是把“本地通过”误报成可投板。
- 验证结束后工程 SHA-256、大小和修改时间均未变化；测试为只读，没有保存或改写工程。
- 该工程 README 记录的“DRC 0 / 飞线 0”不对应本次实际保存版本，当前应以实测结果为准。
- 同一项目的带铺铜备份 `STM32F103C8T6_MinSys_pcb4l_rat0_drc0_teardrops.eprj2` 只读导出验证了铺铜链路：4 块覆铜、173 个填充区域，L15/L16 内缩均约 15.7 mil，低于 31.4 mil 门槛，报告正确给出 2 项 20H 违例。
- 同一备份工程通过 `scripts/export_manufacture.py` 在独立 headless `HALF_OFFLINE` 会话导出制造包：`Gerber.zip` 189,735 B（17 个条目，含 GTL/GBL/G1/G2、GTS/GBS、GTO/GBO、GTP/GBP、GKO、3 个 DRL 与 FlyingProbeTesting.json）、`BOM.csv` 4,066 B（26 行含表头）、`CPL.csv` 18,486 B（44 行含表头）；导出前后工程 SHA-256 未变化。
- `pcb_review.py --gerber --expect-teardrops` 结果：`GER-01-CONSISTENCY=pass`（板框 27.0×53.0 mm、118 个过孔钻孔、4 个铜层、43/43 位号一致）；G36 在改用精确焊盘几何后消除长圆焊盘混网误报，剩余 19 项（6 孤岛、13 单孔铜区、0 散热铜须、0 混网，过滤 124 个泪滴包络）；叠加 20H 2 项，整体 `delivery_status=blocked`。

## 本轮增量验证（2026-12-28，RT-32 / L18）

- 规则表升级为 `1.1.0`：24 条 active（新增 `ROUTE-ADV-07-PAD-EXIT`、`ROUTE-ADV-08-RETURN-VIA`）与 2 条 planned（PW-10、PL-22）。
- `python -m unittest discover -s tests -p "test_*.py" -v`：50 项通过；`python tests/run_cases.py`：3 个离线案例全部通过。
- `python cases/at32f407rct7_minsys/verify.py`：通过（确定性合成 4 层快照，`hard_gate_status=pass`、`delivery_status=review_required`）。
- `check_eprj3.py` 审计 `STM32F103C8T6_MinSys_eprj3` 文件夹工程：`PASS`，0 errors / 0 warnings，1 board / 1 schematic / 1 sheet / 1 PCB / 1 panel，3 个源文件 / 1 个配置文件 / 12,661 条记录；目录内 6 个文件审计前后哈希未变化。
- `export_pcb_snapshot.py` 对 `STM32F103C8T6_MinSys_eprj3` 同时验证目录路径与索引文件路径：均导出 53 器件 / 217 焊盘 / 361 走线 / 61 过孔 / 62 网络；两份快照的 tracks/vias/pads/components/nets 一致，审板均为 `hard_gate_status=pass`、`delivery_status=review_required`。EDA 打开后索引 mtime 被更新，但内容 SHA-256 未变化；已修复目录路径被 `INVALID_ARGS` 拒绝的问题。
- `parse_eprj3_board.py` 解析同一 `.eprj3` 工程：输出 53 器件 / 217 焊盘 / 361 走线 / 61 过孔 / 62 网络 / 1 板框；与 API 快照对照，器件/焊盘/走线/过孔/板框 ID 集合一致，焊盘坐标最大差异约 `0.05 mil`（API 舍入），走线/过孔/板框一致；4 组 `POURED` 仅计数、未建模。解析结果审板的 advisory 指标与 API 快照一致（RT-32=62、L18=61），`coverage.snapshot_authoritative=false`、`delivery_status=review_required`；对 `.eprj2` 会明确拒绝。
- 使用 `D:\Kernel_Info\0WorkSpace\PCB\AI_TTL_USB\Test_Project\tmp\after_right2_pa2_project_snapshot.json`（工程最新存档快照：4 层 / 53 器件 / 217 焊盘 / 361 走线 / 61 过孔）运行审板：`hard_gate_status=pass`、`delivery_status=review_required`；`ROUTE-ADV-07-PAD-EXIT=62`、`ROUTE-ADV-08-RETURN-VIA=61`。该快照没有 GND/AGND/PGND/DGND 类过孔，因此 L18 将全部 61 个非地过孔列为候选，需在包含 GND 过孔的保存版本上复测。
- 尝试通过 `export_pcb_snapshot.py` 重新 headless 导出测试工程时遇到 `SPAWN_OWNER_TIMEOUT`（15 s 内 server 未就绪），因此本次实测使用工程 `tmp` 中最新存档快照；工程文件未被修改。
- 高风险脚本只读/离线冒烟（已固化为 `tests/test_tool_smoke.py`）：
  - 单元测试内构造最小 `.eprj2` SQLite 与最小 `.eprj3` 文件夹项目，`check_eprj2.py` / `check_eprj3.py` 均 `PASS`。
  - `check_eprj2.py` 审计测试工程 `.eprj2`：`PASS`，0 errors / 0 warnings，1 个 PCB；审计前后工程 SHA-256 一致（`ddf352fb...e9800`）。
  - `check_eprj3.py` 最小项目与测试工程审计：均 `PASS`，0 errors / 0 warnings。
  - `add_teardrops.py plan` 对 STM32 夹具：86 个候选，仅生成 `tmp` 计划，未执行 apply。
  - `pcb_multilayer_router.py` 对 `PA0` 网络：生成 4 段走线 / 0 个过孔，仅输出 `tmp` 计划。
  - `pcb_edit_apply.py` 对上述 `PA0` 计划：离线 DRC 与几何检查 before=after=0，退出码 0，仅生成 `tmp` 快照，无工程写入。
  - `check_sch_graph.py` 对测试工程 `Test_Project/scripts/v4_graph.json`：`passed=true`，0 errors / 3 个正交交叉 warning。

## 本轮增量验证（2026-12-29，v1.2.0 门禁升级 / 原理图快照与防撞 / 真机回归冒烟）

- 规则表升级为 `1.2.0`：26 条 active（正式激活 `PL-22-SILK-OVERLAP` 丝印压焊盘检查，新增 `GEO-05B-THERMAL-EP-VIA` QFN/PowerPAD 底部大型散热盘导热孔分级复核）与 1 条 planned（`PW-10-SWITCH-NODE-AREA`）。
- 新增 `scripts/_eda_client.py` 统一底座：集中可执行文件发现、`.eprj2` / `.eprj3` 整目录路径归一化与 `doctor` 冷启动自动预热（40 s 上限），根治冷启动约 `18.6 s` 触发 `open` 内置 `15 s SPAWN_OWNER_TIMEOUT` 的问题；修复 `drc_guard.py` 传 `.eprj3` 索引文件时仅备份 2 KB 索引的缺陷（实测备份完整 `3.43 MB` 工程目录）。
- 修复 `pcb_offline_drc.py` 硬编码 `30 mil` 剪枝框对 `40 mil+` 宽电源线的短路漏检；升级 `score_pcb_layout.py` 支持 `--stage {auto,placement,routed}` 阶段 4 纯布局评分与真实焊盘簇包围盒碰撞检测 `pad_bbox_collisions`；升级 `check_eprj3.py` 与 `parse_eprj3_board.py` 支持孤儿 `POURED` `[REF_DANGLING]` 审计与 `POUR` 覆铜外框解析。
- 新增 `scripts/export_sch_snapshot.py` 并升级 `scripts/check_sch_graph.py`：融合 `sch_SourcePin.getGeometry`（~18 ms 获取 `side` 与 `body_bbox`）、多段子折线 `number[][]` 解析、空白导线网络名几何传播、文字/本体压线碰撞检测及 `BOOT0 / I2C / LSE / USBLC6` 硬件网表 ERC-Plus 静态检查。
- 新增 `tests/run_live_smoke.py` 单会话只读真机 9 关卡全链路回归脚本（含前后工程内容 SHA-256 零篡改硬断言）；离线 `unittest` 扩展至 60 项全过，`tests/run_cases.py` 3 案例与 `cases/at32f407rct7_minsys/verify.py` 全部通过。

## 整体回归验证（2026-12-29，`.eprj2` + `.eprj3` 双格式实机）

- 命令：`python tests/run_live_smoke.py <Test_Project/STM32F103C8T6_MinSys.eprj2> <Test_Project/STM32F103C8T6_MinSys_eprj3>`；结果 `ALL 2 LIVE SMOKE PROJECT(S) PASSED`，两份工程 `sha256_immutable=True`，冷启动零 `SPAWN_OWNER_TIMEOUT`，结束后无残留会话与 `lceda-pro` 进程。
- 两种格式结果一致：结构审计 0 errors（`.eprj3` 为 4 条孤儿 `POURED` 警告）；原理图 54 器件 / 217 引脚 / 296 导线段 / 64 电源符号 / 110 标签，6 大图论断言 **0 错误**、版面碰撞提示 14、ERC-Plus 0；PCB 53 器件 / 217 焊盘 / 361 走线 / 61 过孔 / 62 网络 / 53 丝印，自动识别 4 层并切 `Multiple Layers Board` 规则；原生 `drcTotal=105`、`ratTotal=84`，审板正确判为 `blocked`；Gerber/BOM/CPL 均导出成功。
- 本轮修复：`run_live_smoke.py` 调用 `check_eprj2.check_project` 的参数名错误（`scan_epro2` → `scan_backup`）及双格式输出目录同名覆盖；`export_sch_snapshot.py` 把 `getState_Line()` 合并 WIRE 组返回的扁平 4 元组 `[x1,y1,x2,y2, x3,y3,x4,y4,...]` 误按连续折线拆分，造成 71 条假 `[SAME-NET-OVERLAP]`（已在 51/51 多段导线组上验证识别规则，并新增 `test_export_sch_wire_line_normalization`）；`SKILL.md` 对 `hard_gate_status` 覆盖范围的描述与代码不一致。
