# PCB DRC 清零与多层板收尾 Playbook

> 适用范围：布线基本完成（飞线少/0）、DRC 仍有几十~上百项间距违规；或修局部冲突（线-过孔/线-焊盘/线-线）时。
> 配套脚本：`export_pcb_snapshot.py`、`check_pcb_geom.py`、`pcb_offline_drc.py`、`pcb_multilayer_router.py`、`pcb_edit_apply.py`、`drc_guard.py`、`add_teardrops.py`、`check_pcb_drc_ratlines.js`。

## 0. 工具分工与数据流

| 工具 | 职责 | 默认阈值 / 边界 |
| :--- | :--- | :--- |
| `check_pcb_geom.py` | 5 大布线几何不变量、过孔离 SMD、异网净距；支持任意旋转焊盘 | `--clearance 6.5` 是防网格量化的安全余量，不是 JLC 最低线 |
| `pcb_offline_drc.py` | DRC-lite 两两净距预检 + 违例分簇 | `--clearance 6.0` 贴近 JLC 多层 1oz 的 `0.152 mm ≈ 5.984 mil`；不建模孔/槽/丝印/板边，矩形旋转按 0/90° 近似 |
| `pcb_multilayer_router.py` | 多端整网 / 单焊盘多层 A*（**仅用于普通低速数字网**），2 mil 网格、135° 汇合约束、严禁盘中孔 | 默认 `--layers 1,2`、过孔 **`24/12 mil`**（免小孔费）；内置晶振/USB差分/细电源网保护拦截 |
| `pcb_edit_apply.py` | 读手动 edits 或路由器 plan → **离线 DRC-lite + 5 大几何不变量双门禁对比** → 生成推送 JS | 默认 `--clearance 6.0` + `check_pcb_geom` 0 新增错误才写出推送 JS；内置删除等待与回读确认 |
| `drc_guard.py` | 修复前创建文件/目录级快照，按 DRC 历史触发“反弹或无进展两次即熔断”，验证后恢复 | 目录型 `.eprj3` 整目录复制；恢复前先 `verify`，且必须显式 `--confirm`；不自动调用 EDA |
| `add_teardrops.py` | DRC=0 后生成等效实心 Fill 泪滴，带备份/复检/回滚 | 仅在最终几何稳定后运行 |
| `check_pcb_drc_ratlines.js` | 在真实 EDA 会话中按 2/4 层切规则，输出 DRC 分类计数与飞线明细 | 会 `openDocument/activateDocument`，不要干扰用户编辑 |

> **阈值不要混用**：`pcb_offline_drc.py` 的 6.0 用于贴近 JLC 真实规则做回归对比；`check_pcb_geom.py` 和布线器的 6.5 用于留安全余量。两者都不是最终裁判，最终以 EDA `pcb_Drc.checkDetailed()` 为准。

```
export_pcb_snapshot.py ──▶ pcb_snapshot.json
                                 │
        ┌────────────────────────┼─────────────────────────┐
        ▼                        ▼                         ▼
 pcb_offline_drc.py      pcb_multilayer_router.py      check_pcb_geom.py
 (预检/分簇)              (整网/单焊盘 A*)              (5 大几何不变量)
                                 │
                                 ▼
                         route_plan.json
                                 │
                                 ▼
                         pcb_edit_apply.py ──▶ updated_snapshot.json + push_edits.js
                                                         │
                                                   invoke_save.py
                                                         │
                                               EDA 独立 invoke 复检 DRC / ratlines
```

## 1. 基线

1. 会话必须 `HALF_OFFLINE`；先备份 `.eprj2` 文件或整个 `.eprj3` 工程目录。
2. 跑一次 EDA DRC（按实际层数选 `Multiple Layers Board` 或双层规则）+ `getRatlines()`，记录数字作为基线。
3. 导出快照：

```powershell
python scripts/export_pcb_snapshot.py <project.eprj2|project.eprj3> --session <sid> --output tmp/pcb_snapshot.json
python scripts/pcb_offline_drc.py tmp/pcb_snapshot.json --clusters --json tmp/offline_drc.json
```

## 2. 违例分簇

- 把 EDA `checkDetailed({ includeGroups: true }).violations`（当前版本为数组）按 `obj1 / obj2`（primitiveId）用并查集聚成簇。
- 每簇输出：违例数、涉及网络、对象类型（Track/Via/Pad）、坐标。
- 典型：1 簇 = 一片局部几何冲突（1~15 条），优先整簇处理，不要逐条盲修。
- 离线对应：`pcb_offline_drc.py --clusters`。注意它只能看到快照里的 tracks/vias/pads，看不到 Slot Region、孔槽、丝印和板边。

## 2.1 修复会话熔断与回滚

每轮开始修复前先做可验证快照，不要等改坏后再临时复制：

```powershell
python scripts/drc_guard.py snapshot --project <工程.eprj2|目录.eprj3> `
  --backup-dir backup --output tmp/drc_guard_manifest.json
```

每轮用独立 invoke 记录原生 DRC 总数（如 `105,105,105`）。若一次反弹（`12 > 10`）或连续两次未下降，`evaluate` 返回 `action=restore_backup`：

```powershell
python scripts/drc_guard.py evaluate --history 105,105,105
python scripts/drc_guard.py verify --manifest tmp/drc_guard_manifest.json
python scripts/drc_guard.py restore --manifest tmp/drc_guard_manifest.json --confirm
```

`restore` 只接受摘要校验通过的快照，恢复前保留当前工程/目录为 `.pre_restore_*`，不自动删除现场；恢复后重新打开并独立复跑 DRC，不得回放上一轮写入脚本。

## 3. 逐簇选修法（决策树）

| 情况 | 处理 |
| :--- | :--- |
| 同一**普通低速 GPIO/控制网络**在多个位置冲突，或整片绕线杂乱 | **整网撕掉重布**：`pcb_multilayer_router.py --mode net --nets "NET:8:1,2:12:24"`（优先 `L1,L2` + 标准 `24/12 mil` 免费过孔；紧凑扇出才用 `20/12 mil`，仅极少数无法绕通的普通 GPIO 才追加 `,16`）；**严禁对晶振（`OSC* / PC14/15`）、差分对（`USB_DP/DM / CAN / 485`）、主电源（`VBUS / +5V / +3V3 / VDDA`）跑通用单端多层 A* 拆线！** |
| 8 mil 线与外径 24 / 孔径 12 过孔中心距 20 mil（差 2.5 mil）等“只差一点” | **优先把线平移 2~4 mil**，或将紧凑处过孔外径缩为 **`外径 20 / 孔径 12 mil (0.5/0.3 mm)`**（中心距需求降至 `20.5 mil` 且**保持 `0.3 mm` 孔径免嘉立创小孔加价**；非经用户确认高密付费工艺，禁用 `16/8 mil` `0.2mm` 钻孔！） |
| 线绕了多余回路（同一网有平行/回环分支） | **直接删除冗余线段**（最小改动、零风险） |
| 过孔压焊盘（含**同网盘中孔 Via-in-Pad**）或距 SMD 焊盘边缘 `< 8.0 mil` | **必须删除该违规过孔**（注意：JLCEDA 原生 DRC 对同网盘中孔不报错，必须以 `check_pcb_geom.py` 为准！）→ 用 `--mode pad` 在距所有 SMD 焊盘边缘 `≥ 8.0 mil` 的空地重打过孔接回 |
| 器件压焊盘/器件间距违规（Other Spacing） | 移动器件 → 重新导出焊盘 → 用 A* 重布该器件相关网络 |
| 新布线后出现铺铜孤岛（ratlines 新增 GND/+3V3） | 见 §6 |

**决策原则**：能“删冗余 / 换小过孔 / 移 2~4 mil”解决的不动整网；需要动多处或绕线时整网 A* 重布。

**多层 A* 顺序**：优先做 `(格点, 层)` 全局状态搜索，不要先手工猜过孔坐标；先跑整网/关键网络，再把已布网络作为后续网络的障碍。

## 4. 离线验证与推送前门禁

### 4.1 路由器计划 → 编辑脚本

```powershell
# 整网重布（普通 GPIO，优先 L1/L2 与 12/24 mil 标准免费过孔）：
python scripts/pcb_multilayer_router.py tmp/pcb_snapshot.json `
  --mode net --nets "PA8:8:1,2:12:24;PB15:8:1,2:12:24" `
  --out tmp/route_plan.json

python scripts/pcb_edit_apply.py tmp/pcb_snapshot.json tmp/route_plan.json `
  --out-snapshot tmp/updated_snapshot.json --out-js tmp/push_edits.js

# 手动 edits 如需整网拆旧，显式传 --replace-nets
python scripts/pcb_edit_apply.py tmp/pcb_snapshot.json tmp/manual_edits.json `
  --replace-nets "PA6,NRST" --out-js tmp/push_edits.js
```

`pcb_edit_apply.py` 默认用快照里的 `board.uuid` 作为目标 PCB；手写快照没有该字段时，追加 `--pcb-uuid <PCB文档UUID>`。

### 4.2 双门禁（间距 + 5 大几何不变量）

- `pcb_edit_apply.py` 内置**双门禁对比**（同时运行 `pcb_offline_drc.py` 与 `check_pcb_geom.py`）：
  - 只有 `introduced_drc == 0` **且** `check_pcb_geom` 全部分类（直角 `90°`、锐角 `<85°`、歪线、盘中孔/贴盘孔 `<8.0 mil`、过孔钻孔 `<0.30 mm (11.8 mil)`、过孔环宽差 `<0.20 mm (7.8 mil)`、间距违例、内电层 `20H <0.80 mm (31.4 mil)` 及总错误数 `total_errors`）均 **0 新增** 时才生成 `push_edits.js`（若路由器显式传了 `--allow-micro-via`，生成的 `plan.json` 会自动联动放行微孔孔径并保持 `≥4.0 mil` 环宽底线）；
  - 若引入任何新违例或几何退化，必须调整方案（多留余量 / 换路径）重试，**绝不能只看 `EDA DRC = 0` 而放任直角、45° 酸角或同网盘中孔流入工程**！
- 回归对比键必须包含 **类型、网络、间距、层、位置**；只看 `net1/net2` 会把同一网络对在不同位置的违例误判为已解决。
- 数值（mil）：JLC 多层板 `0.152 mm ≈ 5.984 mil`。`pcb_offline_drc.py` 默认 6.0（略保守），临界 5.98 可能被离线报而 EDA 通过，最终以 EDA 为准。
- 几何不变量另跑：`python scripts/check_pcb_geom.py tmp/updated_snapshot.json --via-smd-min 8.0 --clearance 6.5`。

## 5. 推送到 EDA（注意删除/新建竞态）

- 必须：**删 → 等 600~800 ms → `getAll()` 确认目标线段/过孔已消失 → 再 create**；否则 LCEDA 会把新旧同网共线/相邻线段自动合并，留下“删不掉的旧线段”。
- `pcb_edit_apply.py --out-js` 生成的 JS 已内置等待、目标 ID 回读确认和一次重试。
- 推送后：`rebuildAllCopperRegions()` → wait → `save()` → 新 invoke 跑 `checkDetailed` + `getRatlines`。
- 新建线段可能被 LCEDA 自动合并共线相邻段；不要依赖“创建数 = 导出数”，以新导出快照为准。

## 6. 新飞线（铺铜孤岛）的修补

新走线切 L2 铺铜后常出现 GND 飞线（端点之间是孤岛）：

1. 读 ratline 两端坐标，确认落入哪个铜岛；
2. 在孤岛内找**距所有同网及异网 SMD 焊盘边缘均 `≥ 8.0 mil` 的合法铜皮空位**放 **外径 24 / 孔径 12 mil（紧凑处 20 / 12 mil）GND 过孔**，通过 L15 平面接回主地——**严禁为了省空间把缝合过孔打在同网 SMD 焊盘内或贴近焊盘边缘 `< 8.0 mil`（虽然 EDA 原生 DRC 对同网接触不报错，但会造成回流焊漏锡虚焊或被嘉立创加收盘中孔树脂塞孔费！）**；若碎铜夹缝太窄放不下合规过孔，说明它是窄小死铜须，应改用 `NO_POURS` 禁铺区清除或由焊盘拉 `8~12 mil` 明线出盘到宽阔处再打过孔！
3. 若需保留的局部 GND 铜块较大：每块至少保证 `≥ 2` 颗合规地过孔；
4. `rebuildAllCopperRegions()` → save → 再查 ratlines 与 `check_pcb_geom.py`；直至双 0。

- +3V3 等内电层平面只允许 `≤ 3~5` 条低速 GPIO 短距借道：**严禁把 10~20 条信号网塞进 `L16` 把 `+3V3` 平面切成碎片**；局部借道若切分了颈部，用 `L1/L2` **电源宽度（`≥ 20~30 mil`，严禁用 `8~10 mil` 细信号线！）** 桥接两处 `+3V3` 过孔。
- 缝合过孔会改变 DRC（通常不增反减），补后必须重新完整 DRC。

## 7. 收尾

1. `checkDetailed` totalCount = 0 且 ratlines = 0 → 备份（`.eprj2` 备份文件或整个 `.eprj3` 工程目录）。
2. 泪滴（可选）：`add_teardrops.py plan` → `apply`（内置备份 + DRC 复检 + 自动回滚）。
3. Gerber 死铜扫描：`--expect-teardrops`（泪滴是实心 Fill）。
4. 改动走线/重铺后，泪滴需先 `remove` 再重做。

## 8. 关键数值速查（mil）

> 过孔尺寸统一按 **外径 / 孔径** 书写；`Via.create(net, x, y, hole, dia)` 的参数顺序是孔径在前、外径在后。

| 项 | 数值 |
|---|---|
| 安全间距（JLC 多层 1oz） | 0.152 mm ≈ 5.984 mil（`pcb_offline_drc.py` 默认 6.0） |
| 8 mil 线与 8 mil 线中心距 | ≥ 14.5（4+4+6.5） |
| 8 mil 线与 10 mil 线中心距 | ≥ 15.5 |
| 8 mil 线与外径 24 / 孔径 12 过孔中心距 | ≥ 22.5（12+4+6.5，标准免费工艺首选） |
| 8 mil 线与外径 20 / 孔径 12 过孔中心距 | ≥ 20.5（10+4+6.5，紧凑扇出首选，仍免小孔费） |
| 20 mil 线与外径 24 / 孔径 12 过孔中心距 | ≥ 28.5（12+10+6.5） |
| 0603 器件间距（实测经验） | 焊盘 bbox 间距留 ≥ 30 mil 较稳（courtyard ≈ 外扩 13 mil/侧） |
| 过孔规则（JLC 多层经济 vs 付费） | **免费/常规工艺底线：孔径 ≥ 0.3 mm（12 mil）、外径 ≥ 0.45~0.5 mm（常用 24/12 mil，紧凑 20/12 mil）**；孔径 `< 0.3 mm`（如 `16/8 mil = 0.4/0.2 mm`）虽在物理极限内但触发嘉立创**小孔加价**，非高密 BGA 禁用！ |

## 9. 坑清单

- LCEDA 删除/新建竞态（见 §5）。
- A* 连续换层可能产出**同坐标重复过孔** → 按 `(net, x, y)` 去重；重复过孔会造成零长度飞线或 Via-Via DRC。
- USB-C（TYPE-C-31-M-12 等）封装可能自带 **Slot Region** 禁布区（不在 `pads/vias` 中）：SMD 焊盘 ≥ 0.6 mm、走线 ≥ 1.1811 mm（≈46.5 mil）；USB 引脚从焊盘下边缘向下扇出，禁止在焊盘行横穿。
- 组件旋转（`rotation=180`）会交换 2-pad 器件的焊盘位置：旋转后必须重新导出焊盘坐标再规划布线。
- 每次 `rebuildAllCopperRegions()` 后，填充分区可能变化（个别孤岛出现/消失），以 DRC/ratlines 实测为准。
- 板框层 `layer === 11` 可能同时有主外框和强弱电隔离铣槽，不能假设只有 1 条 Polyline；按闭合外框 + 设计槽分别核对。
