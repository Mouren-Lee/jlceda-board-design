# PCB 只读审板与可验证交付报告

> 适用时机：用户要求“审板 / 查错 / 体检 PCB / 评估布线质量 / 生成可复核交付物”，或在修改规则阈值后需要验证报告口径时读取。输入是只读 `pcb_snapshot.json`，不得修改原工程。

## 1. 定位与边界

`scripts/pcb_review.py` 把现有工具串联成一条可复核链路：

1. `check_pcb_geom.py`：八方向、135° 拐角、过孔避让、钻孔/环宽、**孔到孔钻孔壁净距（含同网过孔 `≥ 0.30 mm`）**、异网净距、内层 20H 硬门禁。
2. `pcb_offline_drc.py`：6.0 mil 净距预检与并查集聚类。
3. `score_pcb_layout.py`：布局启发式评分与模块凝聚度。
4. 布局与路线提示：**器件焊盘/通孔跨层重叠硬阻断（`PLACE-01-PAD-OVERLAP` P0）**、可插拔/操作件禁放背面（`PLACE-02-PLUGGABLE-BOTTOM`）、晶振同层（`PLACE-03-CRYSTAL-LAYER`）、四层内电层走线配额（`ROUTE-ADV-09-INNER-PLANE-BORROW`）、碎片线段、长 45° 斜线、未拆段 T 型分支、悬空线头、穿器件中心、同网并行冗余、焊盘出线方向（RT-32）、回流地孔距离（L18）、丝印压焊盘（PL-22）以及 QFN/PowerPAD 底部散热盘导热孔工艺复核（GEO-05B）。

报告只读取 snapshot，不打开或写入工程，不替代 EDA 原生 `pcb_Drc.checkDetailed()`；传入 `--gerber` 时会解析 Gerber 的一致性与 G36 铜区，但不解析 BOM 或 CPL。`delivery_status=local_gates_passed` 只说明已评估的本地规则全部通过，**不等于可以投板**；投板前仍须完成原生 DRC、Gerber 死铜和制造文件一致性检查。

`hard_gate_status` 只反映已评估的硬门禁（默认为几何/离线 DRC；传入 `--native-drc` / `--gerber` 后同时计入 `DRC-01-NATIVE`、`RAT-01-NATIVE`、`GER-01-CONSISTENCY`、`GER-02-G36`）：

- `fail`：至少一条硬规则失败，`delivery_status=blocked`。
- `unverified`：硬规则需要的数据缺失，`hard_gate_status=unverified`。
- `pass`：已评估硬规则全部通过。

`delivery_status` 还会把提示性问题纳入复核口径：

- `blocked`：硬门禁失败。
- `review_required`：硬门禁通过但存在未验证硬规则，或存在 P1/P2 提示项。
- `local_gates_passed`：已评估硬规则全部通过，且没有提示项。

## 2. 规则与阈值来源

审板可评估规则（含 snapshot（只读快照）可机判项与可接入的原生 DRC/Gerber 项）的唯一机读来源是 `rules/constraints.json`；设计指南和当前审板数据无法判定的规则仍放在 `references/`，不要把它们误读成已实现能力。每条 active 规则包含：

- `id`、`title`、`description`
- `enforcement`：`hard` 或 `advisory`
- `severity`：`P0`、`P1`、`P2`
- `metric`、`operator`、`threshold`、`unit`
- `source`、`evidence_fields`
- 可选 `when` / `requires` 条件

`status=planned` 的条目只记录待实现能力（当前为 PW-10 开关节点铜面积；`PL-22-SILK-OVERLAP` 已随快照 `silkscreen` 扩展升级为 `active`），不参与规则评估。

核心阈值目前包括：最终几何净距 `6.0 mil`、规划余量 `6.5 mil`、离线 DRC `6.0 mil`、过孔离 SMD `8.0 mil`、钻孔 `11.8 mil`、环宽差 `7.8 mil`、**孔到孔钻孔壁净距 `11.8 mil (0.30 mm)`**、内层 20H `31.4 mil`、`L16` 借道上限 `5` 网 / `1500 mil`。提示项阈值包括碎片段 `0.5 mm`、长 45° 斜线 `3.0 mm`、端点吸附容差 `0.6 mil`、穿器件中心 `0.35 mm`、同网平行线宽因子 `2W`、最小重叠 `0.5 mm`、焊盘出线直段 `0.20 mm`、回流地孔中心距 `1.0 mm`。

`scripts/check_pcb_geom.py`、`scripts/pcb_offline_drc.py` 和 `scripts/pcb_edit_apply.py` 的默认阈值已读取同一份规则表；`pcb_review.py` 额外支持 `--rules <path>`，其余独立检查器用 `JLCEDA_CONSTRAINTS_PATH` 指向副本。规则表存在但无法解析时检查器会直接失败，不再静默回退默认值；正式交付应使用仓库默认规则并保留 `rules.sha256`。

## 3. 命令与产物

先导出只读快照：

```powershell
python scripts/export_pcb_snapshot.py <project.eprj2|project.eprj3> --session <sid> --output tmp/pcb_snapshot.json
```

无 EDA 会话且对象为 `.eprj3` 时，可用 `python scripts/parse_eprj3_board.py <project.eprj3> --output tmp/pcb_snapshot.json` 生成非权威 board model；它带 `fidelity.authoritative=false`，报告会标记 `snapshot_authoritative=false` 且 `delivery_status` 最多为 `review_required`，只能用于离线 advisory 审板。

再生成可复核报告：

```powershell
python scripts/pcb_review.py tmp/pcb_snapshot.json `
  --output-json tmp/pcb_review.json `
  --output-html tmp/pcb_review.html
```

需要 Gerber 证据时，先运行 `python scripts/export_manufacture.py <project.eprj2|project.eprj3> --output-dir manufacture` 导出 `Gerber.zip` / `BOM.csv` / `CPL.csv` 与 `manufacture_manifest.json`，再给 `pcb_review.py` 追加 `--gerber manufacture/Gerber.zip`。可加 `--title` 指定报告标题；`--rules` 指定其他规则表；`--native-drc <native_drc.json>` 把独立会话运行的原生 DRC 结果纳入 `DRC-01-NATIVE` / `RAT-01-NATIVE` 规则；`--gerber <Gerber.zip|目录>` 同时运行 Gerber 一致性和 G36 死铜检查（泪滴板追加 `--expect-teardrops`）；`--fail-on-blocked` 在 `blocked` 时返回非零退出码，适合 CI（持续集成，Continuous Integration）或 Agent 收尾门禁。未传 `--output-json` 和 `--output-html` 时，JSON 直接输出到标准输出。

JSON 报告使用 `jlceda-pcb-review-v1`，主要字段：

| 字段 | 含义 |
| :--- | :--- |
| `delivery_status` / `hard_gate_status` | 综合交付状态 / 仅硬门禁状态 |
| `summary` | P0/P1/P2、硬规则通过/失败/未验证数量 |
| `coverage` | 铺铜、20H、原生 DRC、Gerber 与路线提示的覆盖边界 |
| `gates` | 几何、离线 DRC、原生 DRC、Gerber 一致性与 G36、布局评分的完整指标 |
| `advisory` | 路线提示指标与样本证据 |
| `rule_results` | 每条规则的状态、观测值、阈值、来源 |
| `findings` | 失败规则的可读明细、位置和证据 |
| `snapshot.sha256` / `rules.sha256` | 输入快照与规则表的指纹 |

坐标单位统一为 mil（`1 mil = 0.0254 mm`）；规则表中的 `unit` 也会写入报告。快照中的 `pours` 保存覆铜边框（来自 `pcb_PrimitivePour.getState_ComplexPolygon()`）和 `fill_count`（来自 `pcb_PrimitivePoured.getState_PourFills().length`），不使用填充子路径坐标直接计算 20H。

HTML（HyperText Markup Language，超文本标记语言）报告是单文件，不依赖外部脚本、字体或网络。它支持图层开关、滚轮缩放、拖拽平移和问题定位；铺铜多边形只以 bbox（外接矩形）近似显示，用于审阅定位，不替代 EDA 画布。

## 4. 证据与未验证项

- `GEO-09-POUR-20H` 只有在 snapshot 实际包含内层铺铜时才判定；否则 `coverage.pour_20h_status=not_observable`，不得写成通过。
- `ROUTE-ADV-04-DANGLING-STUB` 需要铺铜锚定信息；snapshot 没有铺铜时不执行，报告中明确列为未执行/不适用。
- `ROUTE-ADV-07-PAD-EXIT` 检查有网络的矩形/正方形/长圆 SMD 焊盘以及方形通孔焊盘（如 1 脚方形焊盘）：矩形焊盘按本地长轴从短边中心直出、正方形焊盘从四条直边中点直出，正方形/矩形及方形通孔焊盘均严禁从四个 `90°` 尖角做 `45°` 斜出（`diagonal`）；属于 P2 候选以兼容存量板与大铜皮全包覆场景，但新建布线阶段应把 `diagonal` 清零。
- `ROUTE-ADV-08-RETURN-VIA` 仅在 4 层及以上或存在 GND 铺铜时执行；按非地过孔到最近 GND/AGND/PGND/DGND 过孔的中心距评估。没有 GND 类过孔时会把非地过孔列为候选，需结合板层结构与回流设计人工确认。
- `scripts/parse_eprj3_board.py` 输出的 board model 带 `fidelity.authoritative=false`；报告会写入 `coverage.snapshot_authoritative=false`，并把 `delivery_status` 限制在 `review_required` 或 `blocked`，不得用于正式投板放行。
- `DRC-01-NATIVE` / `RAT-01-NATIVE` 只在传入 `--native-drc` 时执行；传入文件需包含 `drcTotal`/`totalCount` 与 `ratTotal`/`ratlines`，可接受 `lceda-pro invoke` 的 `ok/value` 外层。未传入时 `coverage.native_drc.status=not_run`，不得写成通过。
- `GER-01-CONSISTENCY` / `GER-02-G36` 只在传入 `--gerber` 时执行：前者核对板框、铜层文件、过孔钻孔及可用的位号身份，必需项缺失按未验证处理；后者复用 `check_gerber_g36.py` 检查孤岛、0 孔散热铜须、单孔铜皮与混网铜区。
- 原生 DRC 结果由外部文件提供时，必须确认其来自同一工程与同一保存版本；报告不验证生成时序。BOM/CPL 与最终投板放行仍需另行复核，不能仅凭 Gerber 通过就宣称可投板。
- P1/P2 路线项是启发式候选，不是电气短路、载流或制造缺陷的完整证明；必须结合局部图、网络名、焊盘归属和最终铜形复核。
- 报告不自动修线、不自动移动器件、不自动写入工程；任何后续修改仍遵守“备份 → API 写入 → 保存 → 独立 invoke 复检”原则。

## 5. 后续扩展方向

原生 DRC 修复的“反弹或连续两次未下降即熔断并回滚”已由 `scripts/drc_guard.py` 提供，使用方式见 `references/pcb-drc-cleanup-playbook.md` §2.1。`.eprj3` 只读记录流解析已由 `scripts/parse_eprj3_board.py` 提供，输出非权威 board model，仅用于无 EDA 会话的只读诊断/CI 夹具；不得替代实时 API 快照、写入或正式投板放行。以下项目仍未实现：

- `.eprj2` 几何离线解析（`history_data.dataStr` 为不透明二进制，不在支持范围）。
- `PW-10` 开关节点铜面积已登记为 `status=planned`，待快照补充网络角色与局部铜皮归属模型后再实现。
