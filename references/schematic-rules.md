# 原理图模块化分区版面架构与三级连线铁律

> **核心目标**：画出的原理图必须达到工业级硬件手册水准（彩色虚线功能分区框 + 编号粗体模块标题 + 同区实线直连 + 标准全局电源/接地符号 + 底部使用说明与设计备注框），**严禁画出“全图每个引脚拉 20 单位孤立短桩 + 满屏 GND/+3V3 文字飞标、无分区框、参数文字压导线”的偷懒网表图！**

---

## 1. 图幅选择与 A4 → A3 自动扩容规范

1. **图幅强制升级阈值**：
   - 仅当总器件数 `< 20` 颗且功能分区 `≤ 4` 个时，允许使用默认 `A4 (1170 × 825)`；
   - **凡总器件数 `≥ 20` 颗、或包含 `≥ 32` 引脚 MCU/主控、或包含双排多脚引出排针、或功能模块 `≥ 5` 个，开工第一步必须先将图幅升级为 `A3`**。V4.1.148 正式接口实测 A3 图框为 **`1655 × 1170`**，旧版/旧工程可能为 `1650 × 1170`；布局一律以回读的实际图框 BBox 为准，不要只信属性文字。
2. **用正式页面属性接口升幅，并回读实际图框 BBox 硬断言**：

```js
// 1) 打开并激活目标原理图图页；页面尺寸只能通过正式接口修改
const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
if (!pages || !pages.length) throw new Error("no schematic page");
const targetPage = pages[0]; // 多页工程按目标页 UUID/名称替换
const tab = await eda.dmt_EditorControl.openDocument(targetPage.uuid);
if (!tab || !(await eda.dmt_EditorControl.waitForDocumentReady(tab, 45000))) {
  throw new Error("schematic page not ready");
}
await eda.dmt_EditorControl.activateDocument(tab);
await eda.dmt_Project.waitForReady();

// 2) Size 是写入专用键；不要改图框的 Size/Page Size/Width/Height 文本属性
await eda.dmt_Schematic.modifySchematicPageTitleBlock(undefined, {
  Size: { showTitle: false, showValue: false, value: "A3" },
});
await eda.dmt_Project.waitForReady();
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 });

// 3) 硬断言实际图框已扩容；仅改属性文字会在这里被抓出来
const comps = await eda.sch_PrimitiveComponent.getAll();
const sheet = comps.find(c => !c.designator && !c.name && c.x === 0 && c.y === 0);
if (!sheet) throw new Error("drawing frame symbol not found");
const bbox = await eda.sch_Primitive.getPrimitivesBBox([sheet.primitiveId]);
const pageW = bbox.maxX - bbox.minX;
const pageH = bbox.maxY - bbox.minY;
if (pageW < 1650 || pageH < 1170) {
  throw new Error(`A3 upgrade failed: ${pageW} × ${pageH}`);
}
const titleBlock = { x0: pageW - 670, x1: pageW, y0: 0, y1: 200 };
```

3. **先扣标题栏，再划分功能区（防止器件越界和说明框压标题栏）**：
   - 标题栏固定在右下角，宽约 `670`、高 `200`：`titleBlock = { x0: pageW - 670, x1: pageW, y0: 0, y1: 200 }`。A3 `1655×1170` 时为 `x=985..1655`，A4 `1170×825` 时为 `x=500..1170`。
   - 所有与底带 `y < 225` 相交的分区框必须满足 `x + w <= titleBlock.x0 - 25`；只有位于标题栏上方 `y >= 225` 的分区才可使用整页宽度。
   - “使用说明与设计备注 (Notes)”框放在标题栏左侧，A3 推荐 `x=40, y=25, w=910, h=165`（右缘 `950`，与标题栏 `985` 留 `35` 间隙）；A4 按 `w = titleBlock.x0 - 40 - 35` 计算，不得跨过 `titleBlock.x0`。
   - 先按“页面 BBox − 标题栏 − 25 单位边距”得到可用区域，再在可用区域内切分功能区；不得先按 `1650×1170` 画满整页再事后挪框。
   - 布局完成后必须逐个计算器件/导线/文字的 BBox，断言它们位于所属分区框内且距边 `25~35` 单位，并断言说明框与标题栏矩形不相交；不满足就停止，不得进入连线或导出阶段。
   - `scripts/export_sch_snapshot.py` 会记录 `sheet.page_bbox`、`sheet.title_block_bbox` 与所有虚线分区矩形 `zones`；`python scripts/check_sch_graph.py <snapshot.json> --strict-layout` 会自动把 `[OUTSIDE-ZONE]`、`[OUTSIDE-PAGE]`、`[TITLE-BLOCK-OVERLAP]` 升级为硬错误，必须为 0 后才能进入网表/PCB 阶段。

---

## 2. 模块化彩色虚线分区框 + 编号标题 + 设计说明栏（强制版面结构）

1. **通用嵌入式网格化信号流分区布局（按板卡实际子系统动态裁剪）**：
   - 将全图按板卡包含的实际子系统划分为 **2 ~ 4 行对齐的矩形功能区块**（支持有 MCU 主板、多外设控制板，也支持**无 MCU 的纯电源/传感器/通信转接/功率驱动扩展板**），整体遵循**从左到右（输入 → 处理 → 输出）、从上到下（电源/核心 → 信号/外设 → 接口/说明）**的物理流向：
     - **顶行（能源与核心层）**：`外部供电输入、防反浪涌与锂电管理` → `多级稳压转换（DC-DC / LDO / 模拟 VDDA）` → `主控核心 / 无线模组与外部存储`（无主控板则为“核心转换/处理芯片”）；
     - **中行（采集、时钟与总线层）**：`晶振时钟、复位与启动配置` → `传感器与精密模拟前端（运放 / ADC / 检流）` → `通信接口与现场总线（USB / UART / I2C / SPI / RS-485 / CAN）`；
     - **底行（功率执行、人机交互与备注层）**：`功率负载驱动与光耦隔离（继电器 / 电机 / MOS / 蜂鸣器）` + `人机交互与对外扩展口（LED / 按键 / 显示 FPC / 排针 / SWD）` + **`使用说明与设计备注 (Notes)` 专用框**（紧邻右下角标题栏左侧）。
   - **电气隔离区特别版面铁律**：若板卡含光耦/数字隔离器或 AC 220V 强电继电器触点，必须在隔离器件处将两侧划为独立虚线框（或加纵向双虚线隔离带并标 `"电气隔离带 Isolation Barrier"`），隔离侧必须使用独立的电源/地网络名（如 `ISO_VCC`、`ISO_GND`），严禁与系统 `GND` 混用！
2. **通用嵌入式功能语义配色表**：
   - 外部连接器 / USB / 通用高速接口：`#4DA6FF`（科技蓝）
   - 电源输入防护 / 锂电充电 / LDO / DC-DC：`#FF6B6B`（电源红）或 `#FF9F43`（警示橙，用于防反接/防倒灌限流开关/宽压 Buck）
   - 主控 MCU / 无线 SoC 模组 / 存储：`#4ECDC4`（青绿）
   - 时钟 / 复位 / 电平转换 / 数字逻辑：`#26DE81`（翠绿）
   - 传感器 / 运放调理 / 精密 ADC 模拟前端：`#A29BFE`（淡紫）
   - 现场通信总线（RS-485 / RS-232 / CAN / I2C / SPI）：`#F7B731`（琥珀黄）
   - 功率驱动 / 电机 / 继电器 / 光耦与强电隔离区：`#E17055`（珊瑚红橙）
   - 状态指示灯 / 按键 / 编码器 / 显示屏接口：`#FD79A8`（柔粉）
   - 使用说明与设计备注框：`#8899AA`（灰蓝边框，内部正文 `#CCCCCC` / 重点 `#99CCFF`）
3. **分区框与标题绘制精确 API 模板（注意 `topY` 为左上角顶部 Y！）**：
   - **坐标系特别警示**：原理图 Y 轴向上为正，`sch_PrimitiveRectangle.create(topLeftX, topLeftY, width, height, ...)` 的第二个参数是**矩形顶部 `topY`**，矩形实际覆盖的 Y 区间为 **`[topY - height, topY]`**！所有所属器件、导线、电源/地符号、网络标号必须留在框内且距四边至少留 **`25 ~ 35` 单位内边距**；相邻两个分区框之间留 **`15 ~ 30` 单位外间距**（预留框顶标题高度）。
   - **必含“使用说明与设计备注 (Notes)”分区框**：必须在图面底部放置一个独立备注框，写清 3~5 条关键工程信息（供电预算与限流值、跳线帽/BOOT 档位功能、调试口/排针关键约定、连线规范说明）。

```js
// 1) 绘制彩色圆角虚线分区框 + 框顶左对齐粗体编号标题
// 参数顺序: (topLeftX, topLeftY, width, height, cornerRadius=6, rotation=0, color, fillColor=null, lineWidth=1, lineType=1/*虚线*/, fillStyle=0)
for (const z of plan.zones) {
  await eda.sch_PrimitiveRectangle.create(z.x, z.topY, z.w, z.h, 6, 0, z.color, null, 1, 1, 0);
  // 标题放在框顶外侧左上方 (z.x + 4, z.topY + 6)，字号 13，粗体 bold=true
  await eda.sch_PrimitiveText.create(z.x + 4, z.topY + 6, z.title, 0, z.color, null, 13, true, false, false, 0);
}

// 2) 绘制“使用说明与设计备注 (Notes)”框内的多行说明文本（行距 22~25 单位，字号 11）
for (const n of plan.notes) {
  await eda.sch_PrimitiveText.create(n.x, n.y, n.text, 0, n.color || "#CCCCCC", null, n.fs || 11, false, false, false, 0);
}
```

---

## 3. 三级连线分层铁律（严禁“全图短桩 + 满屏飞标”）

原理图必须严格按信号层级区分三种连接表达方式，**严禁在所有引脚上无脑拉 20 单位短线贴文字标签**：

### 第一级：同分区内部关联器件 → 必须用正交绿线直接连通！
- **适用范围**：处于同一功能分区框内的上下游电路——例如：
  - `USB1` 的 `D+/D-/VBUS` 直连同框 `USBLC6-2SC6` 再出线；
  - `VBUS → 自恢复保险丝 → 输入电容 → 磁珠 → LDO 输入 → LDO 输出 → 钽电容/去耦电容` 全程用水平主干母线 + 竖直支路直连；
  - 晶振 `Y1/Y2` 两脚与两侧负载电容直连；
  - 复位按键 `SW1`、上拉电阻、滤波电容三者汇合节点直连；
  - 指示灯 `LED` 与其串联限流电阻直连；配电开关 `ILIM` 脚与限流电阻直连。
- **内部无标号网络的网表命名保留技巧**：同区内部直连的局部节点（如 `LED_PWR_A`、`VBUS_F`、`U7_ILIM`）不需要在图面上显示多余的文字标签，但若全部传 `net=""` 会退化为 `$1Nxxxx` 匿名网。正确做法是在该网络**其中一段主导线**创建时传入语义名 `netName`，随后找到该导线的 `key === "Name"` 子属性隐藏文字：

```js
const cw = await eda.sch_PrimitiveWire.create(w.line, w.net || "");
// 若该段为同区内部局部网络的命名代表段，隐藏图面文字但保留底层网络名：
if (cw && w.hideLabel) {
  const attrs = await eda.sch_PrimitiveAttribute.getAll();
  const nameAttr = attrs.find(a => a.parentPrimitiveId === cw.primitiveId && a.key === "Name");
  if (nameAttr) await eda.sch_PrimitiveAttribute.modify(nameAttr.primitiveId, { valueVisible: false });
}
```

- **T 型节点强制切分**：多条同网支路（如并联去耦电容组接入水平电源主干线）交汇于 T 型节点时，**必须把水平主干线在每个 T 型交点处切分为端点严格重合的分段**，否则软件不会生成电气连接点（Junction Dot）。

### 第二级：全局电源与地（`GND` / `+3V3` / `+5V` / `VBUS` / `VDDA`） → 强制使用标准 `Power` 与 `Ground` 符号！
- **严禁事项**：**绝对禁止**在阻容、芯片或排针的电源/地引脚旁横拉一根短线写上 `"GND"` 或 `"+3V3"` 纯文本 `NetLabel`！
- **必须先绑定离线持久 UUID 再调用 `createNetFlag`**：在半离线模式下，调用 `createNetFlag` 前**必须先执行一次 `setNetFlagComponentUuid_Ground` 和 `setNetFlagComponentUuid_Power`**（否则 `createNetFlag` 找不到默认符号会报错或静默失败，这正是许多 Agent 退化为贴文字标签的根源！）：

```js
const LIB = "0819f05c4eef4c71ace90d822a990e87";
await eda.sch_PrimitiveComponent.setNetFlagComponentUuid_Power({
  uuid: "c19033e4f560428090e4fc097513e5e3", libraryUuid: LIB
});
await eda.sch_PrimitiveComponent.setNetFlagComponentUuid_Ground({
  uuid: "9a64ac5790a940f7ae40fc736dc6faff", libraryUuid: LIB
});

// 电源符号朝上（rot = 0，横杠在上方，连接点即为 (nf.x, nf.y)，从器件向上拉一段 >=15~20 单位竖线接至此点）：
await eda.sch_PrimitiveComponent.createNetFlag("Power", nf.net /* "+3V3" | "+5V" | "VBUS" | "VDDA" */, nf.x, nf.y, 0, false);

// 接地符号朝下（rot = 0，三横线在下方，连接点即为 (nf.x, nf.y)，从器件向下拉一段 >=15~20 单位竖线接至此点）：
await eda.sch_PrimitiveComponent.createNetFlag("Ground", "GND", nf.x, nf.y, 0, false);
```

### 第三级：跨分区信号与多脚排针引出 → 短引线 + 单端对齐 `NetLabel`
- **适用范围**：**仅限跨功能分区传递的信号线**（如 MCU 引出的 `PA0~PA15`、`PB0~PB15`、`NRST`、`BOOT0`、`USB_DP/DM` 到其他分区或引出排针分区）。
- **引线与对齐标准**：从引脚正交水平引出 `25 ~ 35` 单位导线，在导线**远端顶点**放置 `NetLabel`：
  - 向右引出：`rotation: 0, alignMode: 3`（默认左对齐向右延伸）；
  - 向左引出：创建后通过 `getAll()` 查回属性 ID，执行 `modify(id, { rotation: 0, alignMode: 9 })`（右对齐向左延伸，**严禁设 `rotation: 180` 导致文字倒置**）。

---

## 4. 版面抗交叉规范、全器件属性避让与离线六大图论硬断言

1. **模块内部从左到右信号流与连接器自动镜像（严禁右进左出倒画！）**：
   - 左侧外部输入分区（如 `1. USB Type-C 输入与 ESD 保护`）必须遵循 **`左：连接器本体 → 中：ESD/保险丝 → 右：滤波/出线`** 的正方向阅读流；
   - **立创库符号朝向核查**：部分连接器符号（如 `TYPE-C-31-M-12 C165948`）在 `rot = 0, mirror = false` 时引脚默认**朝左**！将其放在分区左侧作输入口时，**必须传 `mirror = true`（或 `rot = 180`）使信号引脚朝右**面向后级 `USBLC6-2SC6`，绝不可把输入座丢在框右边往左倒着连线。
   - **同区直连禁止重复双贴 `NetLabel`**：同框内已用实线直连的通路，**只允许在跨区出口末端放 1 次 `NetLabel`**，严禁在中间连线上再重复贴同名标签。
   - **流经式 ESD / TVS（如 `USBLC6-2SC6`）分段网络命名与零外绕旁路线铁律**：
     - **反面陷阱**：`USBLC6-2SC6` 封装内部已用金属键合线将 `Pin 1—Pin 6`、`Pin 3—Pin 4` 直通相连；若在原理图把输入和输出都设成同一个 `USB_DP / USB_DM` 网络，并在 `D1` 符号外围上、下方画两条跨接红线把 `1-6`、`3-4` 框起来，既在图面上像“用导线把 TVS 短路旁路”，又会导致 PCB 网表合并成一个网、布线器直接从 `USB1` 飞线去主控而把 TVS 甩成无效分支残桩！
     - **标准画法**：连接器 `USB1` 到 `D1` 左侧输入脚（`Pin 1 / Pin 3`）赋局部网络名 **`USB_DP_IN / USB_DM_IN`**（隐藏导线 `Name` 文字，不贴标签，更**不画绕芯片顶/底的外部跨接线**）；`D1` 右侧输出脚（`Pin 6 / Pin 4`）引出跨区网络 **`USB_DP / USB_DM`** 接后级串阻——信号在图面干净利落“左进右出”，且在 PCB 网表层 **100% 物理强制走线先穿 `D1.1/3` 焊盘、再从 `D1.6/4` 焊盘出来去主控**！
   - **连接器电源/接地脚就近独立落标（严禁绕连接器外框拉 U 形包边线）**：如 Type-C 右侧引出的 `A1B12 / B1A12 (GND)` 与左侧外壳脚 `EH1~4 (GND)`，应在左右两侧各自就近下挂独立的 `Ground` 符号，**严禁从右侧拉长线贴着连接器顶边/底边绕一大圈去连左侧外壳脚**（极易擦碰左上角位号 `USB1` 与引脚号）。

2. **零穿母线铁律（Zero Bus-Piercing）与多脚器件零交叉绕线范式**：
   - **严禁上排器件 `GND` 竖线刺穿下排水平电源母线**：当同一电源分区内分上下两排布置（如上排 `VBUS → F1 → +5V`、下排 `+3V3 → FB1 → VDDA`）时，两排电容中心垂直间距必须 **`Δy ≥ 145 ~ 165` 单位**，保证**上排所有 `GND` 符号最底端高于下排水平母线及 `Power` 符号最顶端 `≥ 25` 单位**（严禁上下排间距仅 `85` 单位导致上排电容 `GND` 竖线直直穿过下排 `+3V3` 母线！）。
   - **`SOT-223` LDO（如 `AMS1117 C6186`：左 `1:GND / 2:VOUT / 3:VIN`，右 `4:VOUT`）标准零交叉画法**：
     - 切勿让左侧上方 `Pin 1 (GND)` 与 `Pin 2 (VOUT)` 直接往下拉线横切 `Pin 3 (VIN)` 的 `+5V` 输入线！
     - **零交叉走法**：输入 `+5V` 母线走芯片下方低位水平线（如 `y = y_u2 - 45`），在靠近芯片左侧处垂直折上接入最下脚 `Pin 3 (VIN)`；中间脚 `Pin 2 (VOUT)` 向左短出后**向上绕过芯片顶部**与右侧 `Pin 4 (VOUT)` 汇合输出 `+3V3`；最上脚 `Pin 1 (GND)` 向左拉出至最外侧后向下挂 `GND` 符号（底端高于低位 `+5V` 母线 `≥ 15` 单位）——**4 个引脚 0 交叉**！
   - **排针/跳线零交叉与 `Power/Ground` 必带竖直引线铁律**：
     - **每个 `Power` 符号前必须有一段向上竖线（`Δy ≥ 15 ~ 20`），每个 `Ground` 符号前必须有一段向下竖线（`Δy ≥ 15 ~ 20`）**，严禁把 `Ground` 三角直接横贴在水平导线的末端！
     - **严禁跨中间信号脚竖向桥接两个 `GND/Power` 引脚**：例如排针 `Pin 3 = GND, Pin 4 = NRST, Pin 5 = GND`，严禁在 `Pin 4` 的 `NRST` 标签外侧拉一根竖线把 `Pin 3` 和 `Pin 5` 圈起来（既交叉/包夹信号，又极难看）；应各自独立向下拉短竖线挂各自的 `GND` 符号，或在定义排针线序时直接让 `GND` 引脚相邻。
     - **无极性 2 脚跳线（`JP`）择优朝向**：上脚接向上走的 `+3V3`、下脚接向下走的信号/下拉电阻（若符号脚序相反则设 `rot = 180`），严禁上脚往下走、下脚往上走人为制造十字交叉。
   - **集中放置的电源稳压电容与 MCU 去耦电容组必须按职能分段精准标注（严禁混标！）**：在同一条 `+3V3` 母线上，**左侧 LDO 输出稳压/防自激电容组**（如 `C5 10µF 钽电容 + C6/C18`）与**右侧主控各电源脚高频去耦电容组**（如 `C7~C10 100nF`）必须分两段独立标注（如左标 `"C5/C6/C18: U2 输出稳压滤波"`，右标 `"C7~C10: U1 VDD_1~3 & VBAT 就近去耦 (≤3mm)"`）——**绝不可把 LDO 钽电容笼统标进 `U1` 去耦组**，否则 PCB 阶段自动布局会把钽电容搬离 LDO 输出端诱发自激振荡！

3. **全品类器件（阻容 + 开关/跳线/晶振/TVS/LDO）位号与参数文字防撞规范**：
   - **并联滤波/去耦电容推荐竖直并排**：无极性电容设 `rot = 90/270`（极性钽电容核对 `+` 脚朝上），水平中心间距 **`Δx ≥ 45 ~ 55` 单位**，上方连入水平电源母线、下方连入水平地母线或独立接地符号，并将 `Designator` 与 `Value/Name` 统一挪到元件右侧 `(x + 12, y + 5)` 与 `(x + 12, y - 10)`，`rotation: 0`（发光二极管带箭头图形更宽，右移 `x + 22`）。
   - **水平放置的 2 脚阻容若上下叠放**：中心垂直间距必须 **`Δy ≥ 55 ~ 65` 单位**（严禁按 `Δy = 25~30` 密集叠放导致阻容值文字压下方导线）。
   - **严禁仅用 `/^(R|C)/` 正则挪阻容而漏掉 `SW / JP / Y / D / U`！**（真实翻车点：4 脚立贴轻触开关 `SW1 C318884` 的 `1/2` 脚从顶部伸出，默认位号 `"SW1"` 恰好卡在引脚号 `1` 与 `2` 之间拼成粘连的 `"1SW1 2"`，型号横穿底部引线！）——**所有上下出线或紧凑符号（`SW`、`JP`、`Y`、`D`、`FB`、`F`）都必须显式把 `Designator` 与 `Name` 移至无引脚出线一侧的外部空白区**（如 `SW1` 统一移至右侧 `(x + 32, y + 8)` 与 `(x + 32, y - 10)`，`alignMode: 3`）。

4. **创建新器件必传 `addIntoBom=true, addIntoPcb=true`**：
   - `await eda.sch_PrimitiveComponent.create(dev, x, y, undefined, rot, mirror, true, true)` —— 第 7、8 参数必须为 `true`，否则导出 `JLCEDA` 网表或转 PCB 时会漏掉器件！
   - 若符号引脚自带 `.5` 半格偏移，导线与该引脚相连的一端**必须使用 `getAllPinsByPrimitiveId` 实测精确坐标**，不得强行四舍五入导致脱开断网。

5. **Python 离线六大图论与几何硬断言（错误数 = 0 才允许注入 EDA）**：
   1. **连通完备性**：对每个预期网络构建导线邻接表求连通分量（Islands）；所有非 NC 引脚必须被覆盖，且每个连通分量至少含一个该网的 `NetLabel`、`NetFlag` 或同框内部多引脚直连锚点；
   2. **零擦碰异网引脚（Short Check）**：遍历所有导线线段，检查全图所有异网/NC 引脚坐标是否落在线段端点或线段内部，发现擦碰立即报错；
   3. **零异网平行重叠与零端点误触**：异网平行线段不得有任何共线重叠；异网正交十字交叉处，交点绝不能是任一线段的端点（`VERTEX TOUCH` 会产生真实电气短接！）；
   4. **零同网共线折返重叠（Same-Net Collinear Overlap Check）**：同一网络的任意两条线段也不得发生共线区间重叠（防止手写坐标往返叠线）；
   5. **零悬空过冲死端残桩（Zero Degree-1 Dangling Wire Stub）**：计算导线无向图每个顶点的度数 `deg(v)`；**凡 `deg(v) == 1` 的末端顶点，必须严格命中某个器件引脚、`NetFlag` 锚点或 `NetLabel` 锚点**——任何未命中的度 1 顶点即为过冲悬空残桩（会在图面留下黄色浮空圆点），必须报错拦回！
   6. **异网正交十字交叉门禁（Orthogonal Crossing Gate）**：显式检测所有 `net_a != net_b` 的水平线段与竖直线段内点十字交叉；**电源/滤波、晶振、复位/BOOT、LED、USB 接口与排针分区内部强制要求 `0` 处异网十字交叉**（仅固定引脚顺序的 IC 侧面相邻反向电源对在确需交叉时允许豁免，且相邻竖线水平间距须 `Δx ≥ 25`）。

```python
# 离线硬断言 4/5/6 核心检测代码片段（并入离线规划脚本）：
from collections import Counter
q = lambda x, y: (round(x, 2), round(y, 2))  # 量化到 0.01 单位，避免 .5 半格或浮点回读误报
deg = Counter()
for s in WIRES:
    deg[q(s['x1'], s['y1'])] += 1
    deg[q(s['x2'], s['y2'])] += 1
valid_terminals = ({q(p['x'], p['y']) for p in PINS.values() if not p['nc']}
                   | {q(f['x'], f['y']) for f in FLAGS}
                   | {q(l['x'], l['y']) for l in LABELS})
for pt, d in deg.items():
    if d == 1 and pt not in valid_terminals:
        errors.append(f"DANGLING-WIRE-STUB at {pt}")

for i, s in enumerate(WIRES):
    for j in range(i + 1, len(WIRES)):
        t = WIRES[j]
        if collinear_overlap(s, t):  # 不论同网异网均禁止共线重叠！
            errors.append(f"COLLINEAR-OVERLAP {s['net']}/{t['net']} {s} vs {t}")
        if s['net'] != t['net']:
            # 异网水平-竖直内点十字交叉检测
            h, v = (s, t) if s['y1'] == s['y2'] and t['x1'] == t['x2'] else ((t, s) if t['y1'] == t['y2'] and s['x1'] == s['x2'] else (None, None))
            if h and v:
                hx0, hx1 = sorted((h['x1'], h['x2'])); vy0, vy1 = sorted((v['y1'], v['y2']))
                if hx0 < v['x1'] < hx1 and vy0 < h['y1'] < vy1:
                    warnings_or_errors.append(f"ORTHO-CROSS {h['net']}@{h['y1']} x {v['net']}@{v['x1']}")
```

---

## 5. 原理图阶段强制“整页截图 + 分区局部放大多模态视觉终检”门禁

`sch_Drc.check() === []` 且 JSON 网表 `0` 差异**只能证明电气连通，不能证明版面合格**。在进入 PCB 阶段前，Agent **必须**导出 `2000~2200 px` 宽整页高清预览图（必要时对密集分区裁剪放大）并**亲自目视逐条勾选以下 8 项**：

1. - [ ] 所有功能模块是否均已用彩色虚线圆角框清晰围合，且配有编号粗体标题与底部 `使用说明与设计备注 (Notes)` 框？
2. - [ ] 模块内部信号流是否遵循**从左到右**（左侧输入连接器已正确镜像使引脚朝右，无右进左出倒画；同区直连网络无重复双贴同名 `NetLabel`）？
3. - [ ] 同分区内部上下游电路是否已用实线直连（而非偷懒拉满屏 `20` 单位孤立短桩）？集中放置的 MCU 去耦电容组是否已加目标引脚归属副标题？
4. - [ ] 全图 `+5V / +3V3 / VBUS / VDDA / GND` 是否均已使用**带竖直引线段（`Δy ≥ 15`）**的标准电源横杠与接地符号（无纯文字电源飞标、无直接横挂在水平线末端的歪地标）？
5. - [ ] 电源/阻容/跳线/排针区内是否实现了**零异网十字穿线**（上排电容 `GND` 竖线绝未刺穿下排 `+3V3` 水平母线、排针无跨信号脚竖线桥接 `GND`、`JP1/U2` 无交叉绕线）？
6. - [ ] 全图是否 **0 颗黄色浮空悬空导线端点**（无过冲死端残桩线）？
7. - [ ] 是否有任何位号、型号或参数文字重叠——**特别放大检查四脚开关 `SW`、跳线 `JP`、晶振 `Y` 是否出现 `"1SW1 2"` 位号夹在引脚号中间或参数压竖线**？
8. - [ ] 是否有任何器件、导线、电源/地符号或 `NetLabel` 戳出分区虚线框外或撞上右下角标题栏？

任何一项不满足，必须在离线 Python 脚本中修正坐标/断言并重刷画布，直至视觉效果干净规整。
