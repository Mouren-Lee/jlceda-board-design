# PCB DRC 清零与多层板收尾 Playbook

> 适用范围：布线基本完成（飞线少/0）、DRC 仍有几十~上百项间距违规；或修局部冲突（线-过孔/线-焊盘/线-线）时。
> 配套脚本：`export_pcb_snapshot.py`、`check_pcb_geom.py`、`pcb_offline_drc.py`、`pcb_multilayer_router.py`、`pcb_edit_apply.py`、`pcb_pour_fanout_plan.py`、`drc_guard.py`、`add_teardrops.py`、`check_pcb_drc_ratlines.js`。

## 0. 工具分工与数据流

| 工具 | 职责 | 默认阈值 / 边界 |
| :--- | :--- | :--- |
| `check_pcb_geom.py` | 5 大布线几何不变量、过孔离 SMD、异网净距；支持任意旋转焊盘 | `--clearance 6.5` 是防网格量化的安全余量，不是 JLC 最低线 |
| `pcb_offline_drc.py` | DRC-lite 两两净距预检 + 违例分簇 | `--clearance 6.0` 贴近 JLC 多层 1oz 的 `0.152 mm ≈ 5.984 mil`；不建模孔/槽/丝印/板边，矩形旋转按 0/90° 近似 |
| `pcb_multilayer_router.py` | 多端整网 / 多网整簇 Rip-up & Reroute / 单焊盘多层 A*（**仅用于普通低速数字网**），2 mil 网格、135° 汇合约束、严禁盘中孔、优先正交出焊盘 | 默认 `--layers 1,2`、过孔 **`24/12 mil`**（免小孔费）；多网传 `--nets` 时先一次性清光全簇再自动多轮换序重试（`--reroute-rounds 6`）；失败时自动锁定最小扩展数的受困焊盘并输出 `nearby_blocking_nets` 提示扩簇；输出绑定 `source_snapshot_sha256` |
| `pcb_edit_apply.py` | 读手动 edits 或路由器 plan → **基线 SHA-256 校验 + 离线 DRC-lite + 5 大几何不变量门禁** → 生成推送 JS | 默认校验 `source_snapshot_sha256` 杜绝跨快照版本叠线，`--clearance 6.0` + `check_pcb_geom` 0 新增错误才写出推送 JS；内置删除等待与回读确认 |
| `pcb_pour_fanout_plan.py` | 阶段 6 离线铺铜与电源/地 SMD 扇出规划器 → **20H 内缩多边形 + 合规过孔/短线扇出 + 双门禁校验** → 生成推送 JS | 4 层自动生成 `L15 GND`/`L16 电源`（默认内缩 `36 mil ≥ 31.4 mil`）+ `L1/L2 GND`（`16 mil`），2 层生成 `L2/L1 GND`；自适应 `10→8→6 mil` 短线 + `20/12 mil` 免费过孔（严格 `≥ 8.0 mil` 离 SMD、落在内层铜框内），0 新增违例才输出 JS |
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

**决策原则**：能“删冗余 / 换小过孔 / 移 2~4 mil”解决的不动整网；需要动多处或互相堵死走廊时（如 `PA9/PA10/PA11` 挤在同一走廊），**直接把互撞的整簇网络一次性传给 `pcb_multilayer_router.py --mode net --nets "NET1:...;NET2:...;NET3:..."`**（路由器会先清光全簇旧线再自动多轮 Rip-up & Reroute 换序求解，不要单独替换其中某一网或手工写几十个排列脚本）。

**4 层板层号映射与拥堵逃生顺序（杜绝无解死磕）**：
- **JLCEDA 4 层板铜层 ID**：`1 = Top`，`15 = Inner1_GND`（完整地平面，**严禁走信号线**），`16 = Inner2_PWR`（电源平面），`2 = Bottom`（**没有 `L3/L4` 编号**）。
- **阶段 5 vs 阶段 6 飞线口径**：阶段 5 只要求**非平面信号飞线 = 0**；4 层板的 `GND`（归 `L15`）与 `+3V3`（归 `L16`）飞线是在阶段 6 通过内电层铺铜 + 合规过孔消除的，**严禁因为还有 `GND/+3V3` 飞线而卡住不敢铺铜**！
- **拥堵簇 4 步逃生阶梯**：① 单网受阻时直接读路由器报错中的受困焊盘与 `nearby_blocking_nets`（**注意无底部散热盘的 `LQFP` 芯片中心腹地是合法的向内扇出通道**，若腹地里挡着多道并排走线如 `PB0`、`PA4`，必须全部并入同一 `--nets` 簇），一次性传给 `pcb_multilayer_router.py --mode net`（`1,2` 层 + `12:24`）→ ② 改用紧凑免加价过孔 `12:20` 或细线 `6` mil 颈缩 → ③ 仅对 `≤ 3~5` 条无法绕通的低速普通 GPIO 显式追加 `,16` 短距借道（严禁把 USB 差分/晶振/大批信号塞进 `L16`）→ ④ 若连续 2 轮仍通道死锁，**立刻停损并向用户申请微调局部阻容/排针位置**，不要原地盲修。

**基线指纹铁律**：每次向 EDA 推送修改并保存后，**必须重新跑 `export_pcb_snapshot.py` 导出新快照再跑下一轮路由**；`pcb_multilayer_router.py` 会在 `plan.json` 写入 `source_snapshot_sha256`，`pcb_edit_apply.py` 若检测到跨版本快照失配会直接 `BLOCKED`，避免把旧快照算出的线强叠到新快照上产生中心线重合。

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

## 6. 阶段 5.0 电源/地前置扇出与阶段 6 铺铜/孤岛修补

### 6.1 推荐两步法：阶段 5.0 先扇出电源/地，阶段 6 再铺铜

- **阶段 5.0（新建板强烈要求，在布任何普通 GPIO 之前执行！）**：先加 `--no-pours` 抢先为全部 MCU/IC/去耦电容/TVS 的 `GND` 与 `+3V3` SMD 焊盘落位合规扇出过孔（100% 开放空间，彻底杜绝后期 `VDD/VSS` 被信号线围死无孔可下）：
  ```powershell
  python scripts/pcb_pour_fanout_plan.py tmp/pcb_snapshot.json --no-pours `
    --out-plan tmp/stage50_fanout_plan.json --out-js tmp/push_stage50_fanout.js
  python scripts/invoke_save.py <sid> tmp/push_stage50_fanout.js tmp/stage50_out.json
  ```
- **阶段 6（非平面信号飞线清零后执行）**：再运行 `scripts/pcb_pour_fanout_plan.py`（不带 `--no-pours`）一次性生成 **20H 内缩内电层铺铜 + 外层 GND 铺铜 + 补齐剩余合规 `20/12 mil` 扇出过孔**（严格满足 `≥ 8.0 mil` 阻焊桥、`≥ 0.30 mm (11.8 mil)` 同网/异网孔壁净距与双门禁），不要手写几十颗过孔的原始 JS：

```powershell
# 1. 先导出最新快照（确保不含旧快照残影）
python scripts/export_pcb_snapshot.py <project.eprj2|project.eprj3> --session <sid> --output tmp/pcb_snapshot.json

# 2. 离线规划 2/4 层铺铜 + 电源/地 SMD 扇出，并跑双门禁（DRC-lite + 5 大几何 + 20H）
python scripts/pcb_pour_fanout_plan.py tmp/pcb_snapshot.json `
  --out-plan tmp/stage6_plan.json `
  --out-snapshot tmp/pcb_after_stage6.json `
  --out-js tmp/push_stage6.js

# 3. 推送到 EDA（建过孔/短线/铺铜 + rebuildAllCopperRegions + save）
python scripts/invoke_save.py <sid> tmp/push_stage6.js tmp/stage6_out.json

# 4. 独立 invoke 复检原生 DRC 与剩余飞线
python scripts/invoke_save.py <sid> scripts/check_pcb_drc_ratlines.js tmp/drc_after_stage6.json
```

- 4 层板默认优先扇出主电源网（如 `+3V3` 到 `L16`，无外层铺铜兜底）再扇出 `GND`（到 `L15`）；若个别极挤引脚未能自动落孔，脚本会输出 `unconnected_clusters` 坐标与 `nearby_blocking_nets`。其中外层 `GND` 焊盘在 `rebuildAllCopperRegions()` 后多半已由 `Top_GND/Bot_GND` 铺铜连通，以第 4 步 `getRatlines()` 实测剩余清单为准，仅补仍残余的极少数飞线（如微挪 1 条遮挡线后重跑或单点补孔）。

### 6.2 新飞线（铺铜孤岛）的修补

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
| 孔到孔钻孔壁净距（含同网过孔！） | **≥ 0.30 mm (11.811 mil)**；两颗 `12 mil` 钻孔中心距 **≥ 24.0 ~ 25.0 mil**（注意 JLCEDA `checkDetailed()` 返回 `clearance: 1.1811` 单位为 **`10 mil`** 而非 `mm`，切勿误算成 `58.5 mil`！） |
| 0603 器件间距（实测经验） | 焊盘 bbox 间距留 ≥ 30 mil 较稳（courtyard ≈ 外扩 13 mil/侧） |
| 过孔规则（JLC 多层经济 vs 付费） | **免费/常规工艺底线：孔径 ≥ 0.3 mm（12 mil）、外径 ≥ 0.45~0.5 mm（常用 24/12 mil，紧凑 20/12 mil）**；孔径 `< 0.3 mm`（如 `16/8 mil = 0.4/0.2 mm`）虽在物理极限内但触发嘉立创**小孔加价**，非高密 BGA 禁用！ |

## 9. 坑清单

- LCEDA 删除/新建竞态（见 §5）。
- A* 连续换层可能产出**同坐标重复过孔** → 按 `(net, x, y)` 去重；重复过孔会造成零长度飞线或 Via-Via DRC。
- USB-C（TYPE-C-31-M-12 等）封装可能自带 **Slot Region** 禁布区（不在 `pads/vias` 中）：SMD 焊盘 ≥ 0.6 mm、走线 ≥ 1.1811 mm（≈46.5 mil）；USB 引脚从焊盘下边缘向下扇出，禁止在焊盘行横穿。
- 组件旋转（`rotation=180`）会交换 2-pad 器件的焊盘位置：旋转后必须重新导出焊盘坐标再规划布线。
- 每次 `rebuildAllCopperRegions()` 后，填充分区可能变化（个别孤岛出现/消失），以 DRC/ratlines 实测为准。
- 板框层 `layer === 11` 可能同时有主外框和强弱电隔离铣槽，不能假设只有 1 条 Polyline；按闭合外框 + 设计槽分别核对。
