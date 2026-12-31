# 投板前终检 CheckList

只有以下 8 项全部绿灯，才能向用户报告"可直接打板"。报告时附上每项实测数字。涉及 EMC、拼板、接口或安规的项目，还须同时通过文末“补充检查”；补充检查不替代上面 8 项硬门禁。

> `scripts/pcb_review.py` 生成的 `pcb_review.json` / `pcb_review.html` 是本 CheckList 的证据索引和覆盖边界记录；可用 `--native-drc` 和 `--gerber` 接入对应实测结果，但仍**不能替代**下面 8 项，尤其不能替代第 7 项制造包完整性与导出时序核验。报告中的 `local_gates_passed` 不是打板放行结论。

- [ ] **1. 落盘无未保存项**：`getSplitScreenTree()` 中所有原理图与 PCB 标签页 `isUnSaved === 0`；磁盘 `.eprj2` 文件或 `.eprj3` 工程源文件/索引的 `st_mtime`/`st_size` 在最后一次 `save()` 后已更新；已做阶段备份（`.eprj3` 为整个目录备份）。
- [ ] **2. 原理图分区版面、三级连线与 PCB 网表 100% 一致**：原理图已按功能划分为主题自适应实线网格区（`color=null, lineType=0`）+ 分区底部居中大号粗体标题 + 就近工程注释（超过 35 器件或含 ≥48 脚主控已扩 A3，输入接口左置顺向流，DNP 备选电路已加半透明灰框），同区核心回路实线直连、电源/地全部采用带竖直引线的标准 `Power/Ground` 图形符号（**0 悬空残桩线、0 上排 GND 刺穿下排电源母线、阻容及 `SW/JP/Y` 全品类位号无压线/压脚号**，已通过 PNG 8 项视觉自检）；原理图与 PCB 导出的 `JLCEDA` JSON 网表逐网络、逐引脚比对 **0 差异**，且 `pcb_PrimitiveComponent.getAll().length` 与原理图器件数一致；有意悬空引脚全部标 NC；`sch_Drc.check` = `[]`；无器件重叠。
- [ ] **3. 对应层数 DRC 0 违规 & 0 飞线**：按板卡实际层数（4 层切 `JLCPCB Capability(Multiple Layers Board)`，2 层切双层板规则）调用 `overwriteCurrentRuleConfiguration(targetCfg.config)`，确认 `pcb_Drc.checkDetailed` 的 `totalCount === 0`、`getRatlines({limit:500}).total === 0`；逐类统计 `violations`，确认 `copperThickness1oz`、`otherClearance`、`Common` 均为 0；板框层 `layer === 11` 有 1 个主闭合外框，若设计含强弱电隔离铣槽则槽数与图纸一致（不能把合法槽误判为多余板框）。
- [ ] **4. 走线几何与工艺门禁全 0（`check_pcb_geom.py --clearance 6.0` 实测 `total_errors === 0`）与功率/过孔工艺达标**：0 非 45° 歪线、0 直角（85°~95°）、0 锐角酸角（< 85°）、0 非 135° 拐角（含 T/十字交点）、**0 盘中孔（Via-in-Pad）与 0 贴盘过孔（全部同网/异网过孔距 SMD 焊盘边缘 ≥ 8.0 mil 且内部过孔盖油——原生 DRC 不查同网盘中孔，必须跑 `check_pcb_geom.py` 硬验！）**；异网铜距以原生 DRC 为准（离线 `--clearance 6.0` 同步为 0）；过孔钻孔 `≥ 0.30 mm (≈11.8 mil)` 免小孔附加费、铜环差 `outer - drill ≥ 0.20 mm (≈7.8 mil)`；晶振及其负载电容同在顶层 `L1` 且 `0` 过孔、投影区无异网穿线；USB 差分同层紧耦合对称且设 `NO_POURS`；4 层板内电层 `L15/L16` 独立内缩 `≥ 0.80~1.0 mm (≈31.4~40 mil)` 且 `L16` 电源平面未被大批信号线切碎；功率走线满足峰值载流（1 oz 外层 1A ≥ 35~40 mil，0.5A ≥ 20~25 mil）。
- [ ] **5. 通用嵌入式硬件选型深度复核**：① 电容降额（5V 轨 ≥10µF 用 ≥0805/25V，12V/24V 输入配电解/固态阻尼与正确 `Vrwm` TVS，AMS1117 输出 ESR 匹配）；② 电源安全（12V/24V 防反接 P-MOS 含 `G-S` 稳压管、对外供电防倒灌限流、锂电路径管理、PTC 与下游预算自洽）；③ 总线与模拟（I2C 2.2~4.7k 上拉、SPI 多从机 CS 上拉、CAN/485 电平与 120Ω 终端、5V 信号未直入非 FT 模拟 ADC 脚且高阻分压并采样电容）；④ 功率驱动（继电器/电磁阀/蜂鸣器必并反向续流二极管、3.3V 驱动用逻辑电平 MOS 且 `G-S` 下拉）；⑤ 主控（晶振 `2*(CL-C_stray)` 与低阻跨导达标、`BOOT0` 串 10kΩ / ESP32 Strapping 无冲突、`NRST` 复位电容为 `100 nF` 未阻塞 SWD、`PA15/PB3/PB4` 复用已注明关闭 JTAG、`LSE` 未直连长排针、`3.3V` 轨 LED 未误用 3.1V 翠绿灯配 1kΩ）。
- [ ] **6. Gerber `G36` 多边形 0 孤岛 & 多孔缝合**：解析 `Gerber.zip` 全部启用铜层文件确认 0 悬空死铜，紧耦合差分走廊与天线区无表层杂铜，每块保留的局部 GND 铺铜 ≥ 2 颗地过孔缝合；4 层板内电层分割不重叠且带 GND 平衡铜，2 层板底层 GND 连续度达标且跨线处有地桥过孔；拼板、工艺边与光学点按 `references/emc-dfm-rules.md` §9 复核。
- [ ] **7. 制造包齐全且时间戳最新**：仅在 DRC 0 + 飞线 0（第 3/4 项）后导出；`Gerber.zip`（含所有启用铜层 `GTL / [G1 / G2] / GBL`、阻焊 `GTS/GBS`、丝印 `GTO/GBO`、锡膏 `GTP/GBP`、边框 `GKO` 及钻孔 `.DRL`）、`BOM.csv/.xlsx`（优先立创基础库 Basic Part）、`CPL.csv` 全部非空，生成时间晚于最后一次 `save()`。
- [ ] **8. 顶/底/内电层截图视觉终检通过**：肉眼确认接口功能丝印齐全且无遮挡、无位号重叠、无丝印压过孔或侵入露铜环、极性元件（钽电容 `+` / 二极管 / 芯片 1 脚）标识清晰；保险丝/电池/认证安规标识按 `references/emc-dfm-rules.md` §11 复核。

## 补充检查（EMC / DFM / 拼板，按项目适用）

以下项目按板卡实际情况勾选；不适用项标注 `N/A`，未验证项如实写明“未验证”：

- [ ] 关键信号回流路径连续，0 跨分割（或已做 GND 桥接）；连接器不压分割。
- [ ] 4 层板 `L15` 完整 GND；2 层板 `L2 ≥75%` 连续 GND + 跨线地桥。
- [ ] 时钟/复位/差分/模拟/开关反馈换层处有 GND 缝合过孔；两组差分不共用缝合过孔。
- [ ] 3W 规则、时钟包地、相邻层正交、差分紧耦合已检查。
- [ ] 去耦电容就近下主地、上拉/下拉排阻至少 2~3 个过孔。
- [ ] 滤波器输入/输出不交叉、滤波地低阻抗、接口滤波靠连接器。
- [ ] 细间距器件沿长轴出线、同网 PAD 不铺满、0402 及以下花连/线连。
- [ ] 电源树逐级检查载流、压降、换层过孔、磁珠/0Ω 电阻两侧宽度。
- [ ] 拼板尺寸/工艺边/V-CUT/邮票孔/实连接/分板应力已检查。
- [ ] 光学点数量、L 型/Z 型分布、距板边 6mm、6mm 净空、次表层完整。
- [ ] 保险丝/电池/安规标识齐全；爬电距离/电气间隙按现行标准复核。
- [ ] 明确记录未做的 EMC 预兼容测试、安规认证、高速/RF 专项验证。

## 常用核验命令模板

```js
// 1) 未保存状态
const tree = await eda.dmt_EditorControl.getSplitScreenTree();
// 检查所有页面 isUnSaved === 0

// 3) 按实际层数 (2 或 4) 切 DRC + 查飞线
const targetLayers = 4; // 按实际板卡填 2 或 4
const cfgs = await eda.pcb_Drc.getAllRuleConfigurations();
const targetCfg = targetLayers === 4
  ? cfgs.find(c => /Multiple Layers/i.test(c.name))
  : cfgs.find(c => /2\s*Layers|Two\s*Layers|Single.*Double|Double/i.test(c.name));
if (!targetCfg) throw new Error(`未找到 ${targetLayers} 层板 DRC 规则配置，中止 DRC 避免误用默认规则`);
await eda.pcb_Drc.overwriteCurrentRuleConfiguration(targetCfg.config);
const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
const rat = await eda.pcb_Document.getRatlines({ limit: 500 });
// drc.totalCount === 0, rat.total === 0
```

```js
// 2) 网表（须在 save() 后的下一次独立 invoke 中执行）
const f = await eda.sch_ManufactureData.getNetlistFile("netlist", "JLCEDA");
// 解析 JSON 与基线逐网络逐引脚比对
const schDrc = await eda.sch_Drc.check(false, false, true); // []
```


```powershell
# 4) 离线验收尺子（原理图 6 断言 / PCB 几何与工艺门禁 / Gerber G36 死铜）
python scripts/check_eprj2.py Project/<工程>.eprj2 --json
python scripts/check_eprj3.py Project/<工程>.eprj3 --json
python scripts/export_pcb_snapshot.py Project/<工程>.eprj2 --session <sessionId> --output tmp/pcb_snapshot.json
python scripts/export_pcb_snapshot.py Project/<工程>.eprj3 --session <sessionId> --output tmp/pcb_snapshot.json
python scripts/export_manufacture.py Project/<工程>.eprj2 --output-dir manufacture
python scripts/check_sch_graph.py tmp/sch_plan.json
python scripts/pcb_offline_drc.py tmp/pcb_snapshot.json --clusters --json tmp/offline_drc.json
python scripts/check_pcb_geom.py tmp/pcb_snapshot.json --via-smd-min 8.0 --clearance 6.0
python scripts/score_pcb_layout.py tmp/pcb_snapshot.json --json
python scripts/check_gerber_g36.py manufacture/Gerber.zip --meta tmp/pcb_snapshot.json --min-vias 2  # 若已加泪滴（GUI 或 add_teardrops.py）追加 --expect-teardrops
python scripts/pcb_review.py tmp/pcb_snapshot.json --gerber manufacture/Gerber.zip --expect-teardrops --output-json tmp/pcb_review.json --output-html tmp/pcb_review.html
```

## 交付报告应包含的数字

- 原理图：器件数 / 网络数 / 连接引脚数 / NC 数 / 原理图 DRC 数
- PCB：层数、板框尺寸、DRC 违规数、飞线数、走线段数、过孔数、过孔规格
- 几何：直角/锐角/非 135° 数、过孔离 SMD 最小距离、Gerber 孤岛数、GND 铜皮缝合覆盖率
- 文件：备份路径、`manufacture/` 下各文件路径与时间戳
- 未验证项如实写明"未验证"，不用"应该没问题"代替实测。
