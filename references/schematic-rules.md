# 原理图工程师实线网格分区版面架构与三级连线铁律

> **核心目标**：画出的原理图必须达到资深硬件工程师量产手册水准（紧贴图框的**主题自适应实线网格分区** + 分区**底部居中大号粗体标题** + 同区核心回路实线直连 + 标准全局电源/接地符号 + 就近工程注释 + 可选 DNP 半透明灰化遮罩框），**严禁画出“全图每个引脚拉 20 单位孤立短桩 + 满屏 GND/+3V3 文字飞标、无分区网格、参数文字压导线”的偷懒网表图！**

---

## 1. 图幅选择与 A4 → A3 自动扩容规范

1. **图幅自适应升级阈值**：
   - 采用紧贴图框的实线网格分区（无多余外框留白与占位大备注框）时，`A4 (1170 × 825)` 可整洁容纳约 `≤ 35` 颗常规器件（且不含 `≥ 48` 脚主控芯片、功能分区 `≤ 6` 个）；
   - **凡总器件数 `> 35` 颗、或包含 `≥ 48` 引脚 MCU/主控、或包含多组双排多脚引出排针、或功能模块 `≥ 7` 个，开工第一步必须先将图幅升级为 `A3`**。V4.1.148 正式接口实测 A3 图框为 **`1655 × 1170`**，旧版/旧工程可能为 `1650 × 1170`；布局一律以回读的实际图框 BBox 为准，不要只信属性文字。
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

// 3) 硬断言实际图框已扩容；用 cleanText 归一化 "undefined"/"null"，按“无位号、无网络、最大 BBox”找图框
const cleanText = v => { const s = String(v ?? "").trim(); return s === "undefined" || s === "null" ? "" : s; };
const comps = (await eda.sch_PrimitiveComponent.getAll()) || [];
let bbox = null, maxArea = 0;
for (const c of comps) {
  const des = cleanText(c.getState_Designator ? c.getState_Designator() : c.designator);
  const net = cleanText(c.getState_Net ? c.getState_Net() : c.net);
  if (des || net) continue;
  const pid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : c.primitiveId;
  const b = await eda.sch_Primitive.getPrimitivesBBox([pid]).catch(() => null);
  if (b && typeof b.minX === "number") {
    const area = (b.maxX - b.minX) * (b.maxY - b.minY);
    if (area > maxArea) { maxArea = area; bbox = b; }
  }
}
if (!bbox) throw new Error("drawing frame symbol not found");
const pageW = bbox.maxX - bbox.minX;
const pageH = bbox.maxY - bbox.minY;
if (pageW < 1650 || pageH < 1170) {
  throw new Error(`A3 upgrade failed: ${pageW} × ${pageH}`);
}
const titleBlock = { x0: pageW - 670, x1: pageW, y0: 0, y1: 200 };
```

3. **先扣标题栏，再切分实线网格分区（防止器件越界或撞标题栏）**：
   - 标题栏固定在右下角，宽约 `670`、高 `200`：`titleBlock = { x0: pageW - 670, x1: pageW, y0: 0, y1: 200 }`。A3 `1655×1170` 时为 `x=985..1655`，A4 `1170×825` 时为 `x=500..1170`。
   - 网格分区紧贴图框内边界（如内边距 `20~25` 单位）无缝拼接，所有与底带 `y < 205` 相交的左下分区必须满足 `x + w <= titleBlock.x0`；位于标题栏上方 `y >= 205` 的行可使用整页内框宽度。
   - **不再强制占用左下角画大块独立 Notes 框**，右下角标题栏左侧直接作为功能分区使用（例如“保护电路设计”或“接口与调试”）；关键工程说明采用**就近功能短注释**（详见 §2）。
   - **先测器件 `bodyBBox` 再定网格尺寸（防纯文本模型猜错大符号尺寸出框）**：对 MCU、多脚排针、Type-C 等大符号，严禁拍脑袋猜宽高；应先创建器件并用 `sch_SourcePin.getGeometry`（或 `export_sch_snapshot.py`）回读实测 `bodyBBox` 宽高，按实测包围盒反算并校准各实线网格区的宽/高（上/左/右各留 `20~30` 单位，底部留 `45~55` 单位标题安全带），最后再画网格框与连线。
   - 布局完成后必须逐个计算器件/导线/文字的 BBox，断言它们位于所属网格分区内且距网格边 `20~30` 单位（并避开分区底部居中标题区），断言无任何图元与标题栏矩形相交；不满足就停止，不得进入连线或导出阶段。
   - `scripts/export_sch_snapshot.py` 会记录 `sheet.page_bbox`、`sheet.title_block_bbox` 与所有主功能分区矩形 `zones`（自动识别 `solid_zone` 实线网格区与 `dnp_mask` 灰化遮罩子框）；`python scripts/check_sch_graph.py <snapshot.json> --strict-layout` 会自动把 `[OUTSIDE-ZONE]`、`[OUTSIDE-PAGE]`、`[TITLE-BLOCK-OVERLAP]` 升级为硬错误，必须为 0 后才能进入网表/PCB 阶段。

---

## 2. 工程师实线网格分区 + 底部居中大标题 + 主题自适应配色（强制版面结构）

1. **紧贴图框的表格化网格信号流布局（按板卡实际子系统动态切分）**：
   - 将图框内有效区域按 **2~3 列 × 2~4 行**切分为紧密对齐的实线网格功能区块（右下角格留给标题栏），整体遵循**左上能源 → 核心/协议展开 → 下方接口/指示/保护**的资深硬件工程师阅读流：
     - **左上区**：`电源`（外部供电入口、防反接/保险丝/ESD 保护、DC-DC/LDO 稳压转换）；
     - **中上/右上区**：`主控 / MCU核心` 或 `核心桥接与高速/通信转换`（如协议转换板的 `232`、`TTL`、`485` 按行整齐铺开）；
     - **中下/左下区**：`传感器与模拟前端`、`功率驱动与隔离`、`电平切换与输出`、`指示灯`、`保护电路设计` 等。
   - **电气隔离区特别版面铁律**：若板卡含光耦/数字隔离器或 AC 220V 强电继电器触点，必须在隔离器件处将两侧划为独立网格区并加标注 `"电气隔离带 Isolation Barrier"`，隔离侧必须使用独立的电源/地网络名（如 `ISO_VCC`、`ISO_GND`），严禁与系统 `GND` 混用！
2. **主题自适应配色铁律（实测已验证：黑底自动绿、白底自动红/深色）**：
   - **网格分区边框、底部大号模块标题、就近工程注释一律传 `color = null`**（`V4.1.148` 实测落盘为 `strokeColor: null` / `color: null`），完全跟随嘉立创EDA编辑器当前主题色——**深色（黑底）主题下自动渲染为绿色/浅色，浅色（白底）主题下自动渲染为暗红色/深色**，切换主题或导出白底 PDF 均自动保持高对比度，**严禁写死彩色虚线框或仅在黑底可见的浅色文字**！
   - **可选/不焊接（DNP）备选电路遮罩框**：若原理图包含备选方案或默认不贴片电路，使用中性半透明灰实线填充矩形框住（`color: "#808080"`、`fillColor: "rgba(128,128,128,0.22)"`、`lineType: 0`、`fillStyle: 1`），黑白双背景下均清晰可辨。
   - **就近空白处工程注释铁律（Proximity Annotation）**：针对单个器件或局部子电路的说明文字（如 `SW1` 复位说明、`JP1` 跳线说明、电容分组说明、`H3` 调试口线序等）**必须放在对应元器件正上方、正下方或侧方最近的空白处**（`color: null`、`fontSize: 10~11`），严禁把元器件说明统一堆在分区最底部远离目标器件或挤压模块大标题！
   - **分区底部标题专属保留带（Title Safe Band）**：每个实线网格分区底部必须预留 `≥ 45~55` 单位的无器件、无导线、无 `Power/Ground` 符号的专属空白带，要求模块大标题上沿低于该分区所有图元/地标最底端至少 `12` 单位（`title_bbox.maxY <= zone_content_minY - 12`），严禁模块大标题压住元器件或底部 `GND` 符号！
3. **实线网格分区、底部居中大标题与 DNP 遮罩精确 API 模板（注意 `topY` 为左上角顶部 Y！）**：
   - **坐标系特别警示**：原理图 Y 轴向上为正，`sch_PrimitiveRectangle.create(topLeftX, topLeftY, width, height, ...)` 的第二个参数是**矩形顶部 `topY`**，矩形实际覆盖的 Y 区间为 **`[topY - height, topY]`**！所有所属器件、导线、电源/地符号、网络标号必须留在所属网格区内，距上/左/右边留 `20~30` 单位，距底边留 `45~55` 单位以避开底部居中大标题。

```js
// 1) 绘制主题自适应实线网格分区矩形 + 分区底部居中大号粗体标题（color 传 null 自动跟随深/浅主题）
// 参数顺序: (topLeftX, topLeftY, width, height, cornerRadius=0, rotation=0, color=null, fillColor=null, lineWidth=1, lineType=0/*实线*/, fillStyle=0/*无填充*/)
for (const z of plan.zones) {
  await eda.sch_PrimitiveRectangle.create(z.x, z.topY, z.w, z.h, 0, 0, null, null, 1, 0, 0);
  // 标题放在分区内部底部水平居中 (z.x + z.w / 2, z.topY - z.h + 18)，字号 22~26，粗体 bold=true，居中 alignMode=5
  await eda.sch_PrimitiveText.create(
    z.x + z.w / 2,
    z.topY - z.h + 18,
    z.title,
    0,
    null,
    null,
    z.titleFs || 24,
    true,
    false,
    false,
    5
  );
}

// 2) （可选）绘制不焊接/备选电路（DNP）半透明灰化遮罩框（黑底/白底通用中性灰）
for (const m of plan.dnpMasks || []) {
  await eda.sch_PrimitiveRectangle.create(
    m.x, m.topY, m.w, m.h, 0, 0, "#808080", "rgba(128,128,128,0.22)", 1, 0, 1
  );
}

// 3) 绘制就近工程注释文本（color=null 跟随主题，字号 10~12，左对齐 alignMode=3）
for (const n of plan.notes || []) {
  await eda.sch_PrimitiveText.create(n.x, n.y, n.text, 0, null, null, n.fs || 11, false, false, false, 3);
}
```

---

## 3. 三级连线分层铁律（严禁“全图短桩 + 满屏飞标”）

> **`sch_PrimitiveWire.create(line, net)` 第二个参数 3 行速查表（机械执行，绝不出错）**：
> | 导线用途 | `net` 参数写法 | 图面文字处理 |
> | :--- | :--- | :--- |
> | 连接标准 `Power` / `Ground` 符号的短线 | 传 **`""`**（空串） | 由 `Power/Ground` 符号自动赋网，图面不产生多余 `"GND"`/`"+3V3"` 杂字 |
> | 同分区内部局部直连线（如 `VBUS_F`、`VBAT_EXT`、`SWD_3V3`） | 仅 1 段主导线传语义网名，其余段传 `""` | 立刻将主导线 `Name` 属性设 `valueVisible: false` 隐藏文字，保留底层网名 |
> | 跨分区信号引线 / 排针引出 / 同区独立密集子组标号 | 传目标网络名 | 保持 `valueVisible: true`，且强制 `wire_len ≥ text_len + 15` |
>
> **引脚出线方向铁律（防导线倒穿器件本体）**：`export_sch_snapshot.py` 已通过 `sch_SourcePin.getGeometry` 提供每个引脚的 `side`（`left`/`right`/`top`/`bottom`）。任何从引脚出发的第一段导线**必须严格沿 `side` 方向外伸至少 `10~15` 单位再拐弯**（`left → -X`、`right → +X`、`top → +Y`、`bottom → -Y`），严禁反方向拉直线穿回器件 `body_bbox`！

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
- **电位方向法则（强制）**：高电位电源（`VBUS` / `+5V` / `+3V3` / `VCC`）符号一律**朝上**（`rot = 0`），低电位地（`GND`）符号一律**朝下**（`rot = 0`）；严禁将 `GND` 符号向上拐或倒置。
- **夹缝引脚严禁硬塞 `Power`/`Ground` 符号**：当电源或地引脚夹在上下两条信号脚之间（如 `USBLC6-2SC6` 的 `Pin 2: GND`、`Pin 5: VBUS`），垂直夹缝不足以容纳符号高度时，**严禁在夹缝内直接向上/向下硬插 `Power`/`Ground` 符号导致压住相邻信号线或标号**；必须将电源/地导线水平引出至相邻信号线及标号外侧的空白区，再按标准方向向上挂 `Power`、向下挂 `Ground`（0 交叉、0 重叠）。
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

### 第三级：跨分区信号、多脚排针引出与同区独立密集子组 → 短引线 + 单端对齐 `NetLabel`
- **适用范围**：
  - 跨功能分区传递的信号线（如 MCU 引出的 `PA0~PA15`、`PB0~PB15`、`NRST`、`BOOT0`、`USB_DP/DM` 到其他分区或引出排针分区）；
  - 同分区内若存在独立且引脚密集的辅助子组（如 `SP3232` 的 4 颗电荷泵电容 `C5~C8`、多路并联防反接/限流保护管等），允许将辅助器件就近成组紧凑排布，并用短引线 + `NetLabel` 与主芯片对接，避免强行拉长绕线制造交叉；
  - 仍严禁把整张图的简单上下游电路拆成全屏 20 单位孤立短桩。
- **引线与对齐标准（长网络名必延长导线，严禁压元器件）**：
  - 从引脚正交引出导线并在远端/中段放置 `NetLabel`，**导线长度必须大于网络名文字渲染长度加安全余量（`wire_len ≥ text_len + 15`，通常至少 `35 ~ 60` 单位；网络名较长时须进一步延长导线再挂标号）**，严禁因导线过短导致 `NetLabel` 戳入或重叠元器件本体（如竖直阻容/LED 之间的短线上挂长网名压进电阻体内）；
  - 若仅为同区内部局部串联节点（无跨区引用需求），优先隐藏 `Name` 属性文字（保留底层网络名），或在确需显示时先拉长导线再放置标号；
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

3. **全品类器件（阻容 + 开关/跳线/晶振/TVS/LDO）位号与参数文字防撞规范（含中英文 BBox 公式）**：
   - **离线文字包围盒估算公式（供纯文本/弱空间模型直接算坐标，严禁靠猜）**：
     - 字符总宽 `w = Σ (ord(ch) > 127 ? 1.05 : 0.62) × fontSize`（中文全角按 `1.05×fs`，ASCII 按 `0.62×fs`），高 `h = fontSize`；
     - 水平文字（`rot = 0`）：`alignMode = 3` 向右占 `[x, x + w]`，`alignMode = 9` 向左占 `[x - w, x]`，`alignMode = 5` 居中占 `[x - w/2, x + w/2]`；
     - 竖排文字（`rot = 90`）：`alignMode = 3` 从锚点**向上**占 `[y, y + w]`（`rot = 270` 向下占 `[y - w, y]`）；
     - 放置任何标题、注释或元器件属性前，用该公式算出 `bbox` 并外扩 `3` 单位安全边距，断言与所有 `body_bbox`、`flags`、`wires` 及其他文本 **0 相交**后再写入。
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

## 5. 原理图阶段强制“整页截图 + 分区局部放大多模态视觉终检”门禁（含纯文本模型降级模式）

`sch_Drc.check() === []` 且 JSON 网表 `0` 差异**只能证明电气连通，不能证明版面合格**。

> **无视觉/纯文本模型降级模式（如 DeepSeek V3 / R1 等不支持看图的模型）**：
> 1. **严禁**在未看到图片的情况下声称“8 项视觉目检已通过”；
> 2. 必须运行 `python scripts/export_sch_snapshot.py <工程> --output tmp/sch_snapshot.json` 与 `python scripts/check_sch_graph.py tmp/sch_snapshot.json --strict-layout`（仅当存在固定引脚相邻反向电源对时允许加 `--allow-cross`），**将全部机器碰撞项（`OUTSIDE-ZONE`、`TITLE-BLOCK-OVERLAP`、`BODY-WIRE`、`FLAG-WIRE`、`TEXT-BODY/FLAG/TEXT/WIRE`、`ATTR-BODY/FLAG/TEXT`、`LABEL-BODY/FLAG`）严格清零至 `errors = 0`**；
> 3. 导出高清预览图 PNG 后，把文件路径提交给用户做最终肉眼确认，并明确标注“已完成机器全量碰撞清零，待用户目检”。

具备多模态看图能力的 Agent 在进入 PCB 阶段前，**必须**导出 `2000~2200 px` 宽整页高清预览图（必要时对密集分区裁剪放大）并**亲自目视逐条勾选以下 8 项**：

1. - [ ] 所有功能模块是否均已用**主题自适应实线网格（`color=null, lineType=0`）**紧贴图框清晰切分，且每个分区底部居中配有大号粗体中文模块标题、关键子电路旁配有就近工程注释（备选/不焊接电路已用半透明灰框标识）？
2. - [ ] 模块内部信号流是否遵循**从左到右**（左侧输入连接器已正确镜像使引脚朝右，无右进左出倒画；同区直连网络无重复双贴同名 `NetLabel`）？
3. - [ ] 同分区内部核心上下游电路是否已用实线直连（而非偷懒拉满屏 `20` 单位孤立短桩）？集中放置的 MCU 去耦电容组是否已加目标引脚归属注释？
4. - [ ] 全图 `+5V / +3V3 / VBUS / VDDA / GND` 是否均已使用**带竖直引线段（`Δy ≥ 15`）**的标准电源横杠与接地符号（无纯文字电源飞标、无直接横挂在水平线末端的歪地标）？
5. - [ ] 电源/阻容/跳线/排针区内是否实现了**零异网十字穿线**（上排电容 `GND` 竖线绝未刺穿下排 `+3V3` 水平母线、排针无跨信号脚竖线桥接 `GND`、`JP1/U2` 无交叉绕线）？
6. - [ ] 全图是否 **0 颗黄色浮空悬空导线端点**（无过冲死端残桩线）？
7. - [ ] 是否有任何位号、型号或参数文字重叠——**特别放大检查四脚开关 `SW`、跳线 `JP`、晶振 `Y` 是否出现 `"1SW1 2"` 位号夹在引脚号中间或参数压竖线**？
8. - [ ] 是否有任何器件、导线、电源/地符号或 `NetLabel` 戳出所属实线网格区、被分区底部居中大标题压住（底部保留带不足）或撞上右下角标题栏？所有元器件级说明文字是否都紧贴对应元器件附近的空白处？

任何一项不满足，必须在离线 Python 脚本中修正坐标/断言并重刷画布，直至视觉效果干净规整。
