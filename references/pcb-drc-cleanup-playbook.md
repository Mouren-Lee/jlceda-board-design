# PCB DRC 清零与多层板收尾 Playbook

> 适用范围：布线基本完成（飞线少/0）、DRC 仍有几十~上百项间距违规；或修局部冲突（线-过孔/线-焊盘/线-线）时。
> 配套脚本：`export_pcb_snapshot.py`、`check_pcb_geom.py`、`pcb_offline_drc.py`、`pcb_multilayer_router.py`、`pcb_edit_apply.py`、`add_teardrops.py`、`check_pcb_drc_ratlines.js`。

## 0. 工具分工与数据流

| 工具 | 职责 | 默认阈值 / 边界 |
| :--- | :--- | :--- |
| `check_pcb_geom.py` | 5 大布线几何不变量、过孔离 SMD、异网净距；支持任意旋转焊盘 | `--clearance 6.5` 是防网格量化的安全余量，不是 JLC 最低线 |
| `pcb_offline_drc.py` | DRC-lite 两两净距预检 + 违例分簇 | `--clearance 6.0` 贴近 JLC 多层 1oz 的 `0.152 mm ≈ 5.984 mil`；不建模孔/槽/丝印/板边，矩形旋转按 0/90° 近似 |
| `pcb_multilayer_router.py` | 多端整网 / 单焊盘多层 A*，2 mil 网格、过孔换层、过孔去重 | `--clearance 6.5` 留余量；输出 `replace_nets`、`tracks`、`vias` |
| `pcb_edit_apply.py` | 读手动 edits 或路由器 plan → 离线前后对比 → 生成推送 JS | 默认 `--clearance 6.0`；支持 `replace_nets` 整网拆旧线；JS 内置删除等待与回读确认 |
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

1. 会话必须 `HALF_OFFLINE`；先备份 `.eprj2`。
2. 跑一次 EDA DRC（按实际层数选 `Multiple Layers Board` 或双层规则）+ `getRatlines()`，记录数字作为基线。
3. 导出快照：

```powershell
python scripts/export_pcb_snapshot.py <project.eprj2> --session <sid> --output tmp/pcb_snapshot.json
python scripts/pcb_offline_drc.py tmp/pcb_snapshot.json --clusters --json tmp/offline_drc.json
```

## 2. 违例分簇

- 把 EDA `checkDetailed({ includeGroups: true }).violations`（当前版本为数组）按 `obj1 / obj2`（primitiveId）用并查集聚成簇。
- 每簇输出：违例数、涉及网络、对象类型（Track/Via/Pad）、坐标。
- 典型：1 簇 = 一片局部几何冲突（1~15 条），优先整簇处理，不要逐条盲修。
- 离线对应：`pcb_offline_drc.py --clusters`。注意它只能看到快照里的 tracks/vias/pads，看不到 Slot Region、孔槽、丝印和板边。

## 3. 逐簇选修法（决策树）

| 情况 | 处理 |
| :--- | :--- |
| 同一网络在多个位置冲突，或整片绕线杂乱 | **整网撕掉重布**：`pcb_multilayer_router.py --mode net --nets "NET:w:layers:hole:dia"`；输出含 `replace_nets`，交给 `pcb_edit_apply.py` 拆旧推新 |
| 8 mil 线与外径 24 / 孔径 12 过孔中心距 20 mil（差 2.5 mil）等“只差一点” | **把该过孔从外径 24 / 孔径 12 改为外径 16 / 孔径 8**（要求中心距从 22.5 → 18.5 mil）；或把线平移 2~4 mil |
| 线绕了多余回路（同一网有平行/回环分支） | **直接删除冗余线段**（最小改动、零风险） |
| 过孔压焊盘 / 与焊盘钻孔重叠 | 删除该过孔 → `pcb_multilayer_router.py --mode pad` 把该焊盘接回原网络（会选合法位置打孔） |
| 器件压焊盘/器件间距违规（Other Spacing） | 移动器件 → 重新导出焊盘 → 用 A* 重布该器件相关网络 |
| 新布线后出现铺铜孤岛（ratlines 新增 GND/+3V3） | 见 §6 |

**决策原则**：能“删冗余 / 换小过孔 / 移 2~4 mil”解决的不动整网；需要动多处或绕线时整网 A* 重布。

**多层 A* 顺序**：优先做 `(格点, 层)` 全局状态搜索，不要先手工猜过孔坐标；先跑整网/关键网络，再把已布网络作为后续网络的障碍。

## 4. 离线验证与推送前门禁

### 4.1 路由器计划 → 编辑脚本

```powershell
# 整网重布：plan 内含 replace_nets，pcb_edit_apply 会先删旧线/旧过孔
python scripts/pcb_multilayer_router.py tmp/pcb_snapshot.json `
  --mode net --nets "PA8:8:1,2,16:8:16;PB15:8:1,2,16:8:16" `
  --out tmp/route_plan.json

python scripts/pcb_edit_apply.py tmp/pcb_snapshot.json tmp/route_plan.json `
  --out-snapshot tmp/updated_snapshot.json --out-js tmp/push_edits.js

# 手动 edits 如需整网拆旧，显式传 --replace-nets
python scripts/pcb_edit_apply.py tmp/pcb_snapshot.json tmp/manual_edits.json `
  --replace-nets "PA6,NRST" --out-js tmp/push_edits.js
```

`pcb_edit_apply.py` 默认用快照里的 `board.uuid` 作为目标 PCB；手写快照没有该字段时，追加 `--pcb-uuid <PCB文档UUID>`。

### 4.2 门禁

- `pcb_edit_apply.py` 会对比改动前后的离线违例集合：
  - `resolved > 0` 且 `introduced == 0` 才推送；
  - 若 `introduced > 0`，调整方案（多留 1~2 mil 余量 / 换路径 / 换小过孔）再试。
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
2. 在孤岛内找合法空位（避开所有其他网对象、焊盘孔）放 **外径 16 / 孔径 8 mil GND 过孔**（贴近孤岛焊盘亦可，同网可接触），通过 L15 平面接回主地；
3. 若孤岛较大/多个：每处补一颗；
4. `rebuildAllCopperRegions()` → save → 再查 ratlines；直至 0。

- +3V3 等内电层平面被长走线切分时：用 L1/L2 短同网走线桥接两处 +3V3 过孔。
- **L16 不是白板**：内层整板铺 +3V3 时，长走线横穿平面“颈部”会把平面切成孤岛；每次往内电层布线后必须重跑 ratlines，出现新飞线优先补缝合过孔恢复平面，而不是直接回退。
- 缝合过孔会改变 DRC（通常不增反减），补后必须重新完整 DRC。

## 7. 收尾

1. `checkDetailed` totalCount = 0 且 ratlines = 0 → 备份（如 `backup/<name>_rat0_drc0.eprj2`）。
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
| 8 mil 线与外径 24 / 孔径 12 过孔中心距 | ≥ 22.5（12+4+6.5） |
| 8 mil 线与外径 16 / 孔径 8 过孔中心距 | ≥ 18.5（8+4+6.5） |
| 20 mil 线与外径 24 / 孔径 12 过孔中心距 | ≥ 28.5（12+10+6.5） |
| 0603 器件间距（实测经验） | 焊盘 bbox 间距留 ≥ 30 mil 较稳（courtyard ≈ 外扩 13 mil/侧） |
| 过孔规则（JLC 多层） | 最小外径 0.3 / 孔径 0.2 mm（≈12/8 mil）；常用外径 0.6 / 孔径 0.3 mm（24/12 mil）；紧凑处外径 0.4 / 孔径 0.2 mm（16/8 mil） |

## 9. 坑清单

- LCEDA 删除/新建竞态（见 §5）。
- A* 连续换层可能产出**同坐标重复过孔** → 按 `(net, x, y)` 去重；重复过孔会造成零长度飞线或 Via-Via DRC。
- USB-C（TYPE-C-31-M-12 等）封装可能自带 **Slot Region** 禁布区（不在 `pads/vias` 中）：SMD 焊盘 ≥ 0.6 mm、走线 ≥ 1.1811 mm（≈46.5 mil）；USB 引脚从焊盘下边缘向下扇出，禁止在焊盘行横穿。
- 组件旋转（`rotation=180`）会交换 2-pad 器件的焊盘位置：旋转后必须重新导出焊盘坐标再规划布线。
- 每次 `rebuildAllCopperRegions()` 后，填充分区可能变化（个别孤岛出现/消失），以 DRC/ratlines 实测为准。
- 板框层 `layer === 11` 可能同时有主外框和强弱电隔离铣槽，不能假设只有 1 条 Polyline；按闭合外框 + 设计槽分别核对。
