# JLCEDA Pro V4.1.148 API 踩坑速查表

> 适用：`HALF_OFFLINE` 半离线 + `lceda-pro.exe invoke`。V4.1.148 为当前基线，V4.1.140 与 V4.1.128 为兼容基线，API/CLI 差异见第五节。使用任何 API 前先在此核对；客户端 `doc api` 输出与本表冲突时以客户端为准。

## 一、会话 / 文档 / 环境

| # | 错误/危险写法 | 后果 | 正确写法 |
| :-: | :--- | :--- | :--- |
| 1 | 重启后沿用旧 `sessionId` 或只调 `activateDocument` | `SESSION_NOT_FOUND` / `DOCUMENT_NOT_ACTIVE` | `open --path` 的返回值直接取 `value.sessionId`；`session list` 可能滞后或为空，仅作校验；操作前 `const tab = await eda.dmt_EditorControl.openDocument(uuid)` + `activateDocument(tab)` |
| 1b | V4.1.140+ 只查全局 `mode query`，或沿用旧的不带 `--session` 的 `mode switch` | 当前会话可能仍是 `ONLINE`/`OFFLINE`；`mode switch` 报参数错误；切换用户 GUI 窗口会返回 `MODE_SWITCH_LOCKED` | 用 `open --path <工程> --mode half_offline` 建立 CLI 会话；用 `mode query --session <sessionId>` 核验；`mode switch --session <sessionId> --target half_offline` 仅用于 CLI 打开的会话 |
| 1c | 新建 CLI/headless 会话后立即调用 `openDocument`、`sch_Source*` 或 DRC | `EXECUTION_ERROR` 或拿到空列表 | 先轮询 `eda.dmt_Project.waitForReady(undefined, 2000)` 直到返回 `true`，再 `getAllPcbsInfo()` / `getAllSchematicsInfo()` 取目标文档；`scripts/export_pcb_snapshot.py`、`export_sch_snapshot.py` 与 `check_pcb_drc_ratlines.js` 已内置该等待 |
| 1d | PowerShell 直接裸调 `lceda-pro.exe --help` / `open`（无管道），或客户端未启动时直接 `open` | PowerShell 对 GUI 子系统程序不捕获 stdout，输出为空；冷启动约 18~20s 超出 `open` 内置 15s 上限报 `SPAWN_OWNER_TIMEOUT` | PowerShell 交互命令统一加 `\| Out-String`（或走 Bash / Python `subprocess`）；脚本侧复用 `scripts/_eda_client.py` 自动轮询 `doctor` 预热就绪后再 `open` |
| 2 | 旧版对已打开页调 `waitForDocumentReady(tab, 30000)` 曾超时；PCB 调不存在的 `pcb_Document.waitForAllDocsConsistent` | V4.1.140 已修复 `waitForDocumentReady`（已打开页复用 ~3s 返回 `true`），但 `pcb_Document` 仍无 `waitForAllDocsConsistent` | 打开文档统一 `const tab = await eda.dmt_EditorControl.openDocument(uuid)` + `waitForDocumentReady(tab, 45000)` + `activateDocument(tab)`；原理图写入后加 `sch_Document.waitForAllDocsConsistent({timeoutMs:30000})` |
| 3 | `dmt_EditorControl.zoomToBoardOutline()` | `TypeError: is not a function` | `eda.pcb_Document.zoomToBoardOutline()`；原理图用 `dmt_EditorControl.zoomToAllPrimitives(tab)` |
| 4 | 重启后 PCB 只见顶层 | 非激活层处于隐藏/单层显示 | `pcb_Layer.setInactiveLayerDisplayMode(0)` + `setInactiveLayerTransparency(0)` + `selectLayer(1)` + `pcb_Document.zoomToBoardOutline()` |
| 5 | 用 `--args` 传几十 KB JSON / PowerShell 内联 `python -c "..."` | 命令行截断 / 引号解析错 | Python 把 JSON 写进临时 `.js` 顶部，`invoke --code-file`；检查逻辑写成独立 `.py` |
| 5b | `invoke` 超时后继续复用旧会话，或直接杀掉全部 `lceda-pro` | 后续命令无响应，或误杀用户正在编辑的窗口 | 先 `session list` 确认；只对确认卡死的会话 `session close` → `session abort`；状态不明时再重启客户端，重启前先确认工程已保存 |

## 二、原理图

| # | 错误/危险写法 | 后果 | 正确写法 |
| :-: | :--- | :--- | :--- |
| 6 | 未等 `dmt_Project.waitForReady()` 就抢调 `sch_Source*`，或写完 `sch_Source*` 不等屏障就读网表/磁盘 | 工程树未就绪时报 `ok:false` 或旧版本挂起；写完立即读网表拿到旧快照 | V4.1.140/4.1.148 实测工程树 `waitForReady` 后，`sch_SourcePin.getGeometry` 仅 ~17 ms 即可返回全部引脚 `side` 出线朝向与旋转镜像后 `bodyBBox`（见 `scripts/export_sch_snapshot.py`）；画布批量创建继续推荐已充分验证的 `sch_PrimitiveComponent / Pin / Wire / Attribute / Rectangle / Text`，若配合 `easyeda-cli` 用 `sch_Source*` 写入则必等 `waitForPersistReady` / `waitForAllDocsConsistent` |
| 7 | `lib_Device.search("TPS2553")` 不带分页参数 | 全库检索 30s 超时 | `lib_Device.search("C55266", undefined, undefined, undefined, 5, 1)` |
| 8 | `sch_PrimitiveComponent.create` 传 16 位短缓存 UUID 或漏传 `addIntoPcb` | 16 位 UUID 挂死 120s；漏传 `addIntoPcb=true` 导致导出网表和转 PCB 漏掉该器件 | 查 32 位云端 UUID，并传满 8 参数：`create(dev, x, y, undefined, rot, mirror, true, true)` |
| 9 | 调 `sch_PrimitiveComponent.initUuid()` 或未绑定 UUID 就直接调 `createNetFlag` | `initUuid()` 超时；直接 `createNetFlag` 找不到符号报错，导致退化去贴文字标签 | 先调 `setNetFlagComponentUuid_Power(DEV_PWR)` 与 `setNetFlagComponentUuid_Ground(DEV_GND)` 绑定离线库持久 UUID，再 `createNetFlag("Power"\|"Ground", net, x, y, 0, false)` |
| 10 | 删掉用户拖放的临时电源/地符号后引用其 UUID | 报"获取器件详情失败" | 用离线库 `0819f05c4eef4c71ace90d822a990e87` 中：Power `c19033e4f560428090e4fc097513e5e3`、Ground `9a64ac5790a940f7ae40fc736dc6faff` |
| 10b | `sch_PrimitiveRectangle.create(x, y, w, h, ...)` 把 `y` 当左下角，或给 `sch_PrimitiveText.create` 传对象参数，或写死仅黑底可见颜色 | 原理图 Y 向上为正，矩形第 2 参数 `topLeftY` 是**顶部 Y**（框体向下占 `[topY-h, topY]`），当左下角会整体下移 `h`；`Text.create` 传对象直接报错；写死亮色在白底主题下不可读 | 主题自适应实线网格：`create(x, topY, w, h, 0, 0, null, null, 1, 0/*实线*/, 0)`；底部居中大标题：`create(cx, bottomY, text, 0, null, null, 24, true, false, false, 5)`（`color=null` 自动适配黑底绿/白底红） |
| 10c | 用 `getState_Designator()` 的真值判断图框或电源符号是否“无位号” | 图框/部分无位号符号会返回字符串 `"undefined"`（不是空串），会被当成普通器件；导致图框识别失败、器件计数多 1、A3 判定和属性修改落到错误对象 | 统一做 `cleanText`：`String(v ?? "").trim()`，把 `"undefined"` / `"null"` 归一化为空；图框再用“无位号、无网络、最大 BBox”识别，不要只看 designator |
| 11 | `sch_PrimitivePin.modify(id, { noConnected: true })` | 引脚 Y 坐标被正负取反飞出器件 | 必带原坐标：`modify(id, { x: pin.x, y: pin.y, noConnected: true })` |
| 12 | `sch_PrimitiveComponent.modify` 批量硬传 `mirror: false`、移动器件后再手动偏移其子属性、或用 `modify` 移动 `Power/Ground` 符号 | 原本镜像的器件（如 LDO）引脚左右反置；移动器件时 JLCEDA 会自动带动其子属性一起位移，再手动 `Attribute.modify` 叠加偏移会导致位号/型号跑偏 2 倍距离；对 `NetFlag` 调 `modify` 报错“仅当器件类型为元件时允许修改” | 保留原 `mirror` 值；移动器件后不要对子属性重复叠加同一位移量；移动 `Power/Ground` 符号必须 `delete(oldId)` + `createNetFlag(...)` 重建；连线前必须用 `getAllPinsByPrimitiveId` 回读实测引脚坐标，严禁按旧坐标推算导致导线过冲刺入器件本体 |
| 13 | `sch_PrimitiveWire.create([[x1,y1],[x2,y2]], net)` 或在已接 `Power/Ground` 符号的短线上显式传 `"GND"`/`"+3V3"` | 传嵌套数组报 `Error: create failed!`；接标准 `Power/Ground` 符号的导线传非空 `net` 会在短线上多出冗余的 `"GND"` 文本标签 | 扁平四元数组 `create([x1, y1, x2, y2], net)`，端点对齐 5 单位栅格；连接 `Power/Ground` 符号的导线传 `""`（由符号自动赋网名），或将导线 `Name` 属性设 `valueVisible: false` |
| 14 | 同网络 T 型分支不切分导线 | 网表不连通 | 在交点把长线切成端点严格重合的分段 |
| 15 | 给左侧 `NetLabel` 设 `rotation: 180` | 文字整个上下倒置 | `rotation: 0, alignMode: 9`（向右默认 `alignMode: 3`）；竖直向下末端 `rotation: 90, mirror: true`（存为 `alignMode: 1`） |
| 16 | `sch_PrimitiveAttribute.delete(labelId)` | 源码恒 `return false`，删不掉 | 删父导线 `sch_PrimitiveWire.delete(wireId)`，标签自动销毁；孤立标号可 `modify(id,{value:" ",valueVisible:false,x:-200,y:-200})` 移出隐藏 |
| 17 | 同区直连导线传 `net=""` | 网表被重命名为 `$1N...` 与 PCB 失配 | 主导线传原 `netName`，把该导线 `key==="Name"` 子属性 `valueVisible:false` |
| 18 | 批量并发 `sch_PrimitiveAttribute.modify` | 属性挪位丢失 | 逐个 `modify` + wait |
| 19 | `sch_Netlist.getNetlist()` / `Protel2` 文本网表 | 返回空串或严重滞后缓存 | `save()` 后在新 invoke 调 `sch_ManufactureData.getNetlistFile("x","JLCEDA")` 解析 JSON |
| 20 | 刚 `save()` 后同 invoke 立即查 DRC | 读到旧编译缓存（假 `CHECKFLOATPIN`） | 下一次独立 invoke 再查 `sch_Drc.check(false,false,true)` |

## 三、PCB

| # | 错误/危险写法 | 后果 | 正确写法 |
| :-: | :--- | :--- | :--- |
| 21 | 把 PCB UUID 传给 `importChanges`；对 V4.1.140 及更早版本漏传 `force`，或在 V4.1.148 继续依赖 `force` 参数；空白 PCB 未设叠层/板框就布线 | 第一个参数实际是**原理图 UUID**，传 PCB UUID 会导错对象或返回 `false`；V4.1.140 默认 `force=false`，会等待用户确认或静默不导入；V4.1.148 已移除 `force` 并始终自动全量导入。新建 PCB 默认仅 2 层且无板框；用 `Line.create` 画板框层(`11`)报错；V4.1.140 起 `PCB_PrimitiveLine` / `Arc` 层类型已收窄为铜层 | 同 Board 关联原理图直接省略参数：V4.1.148+ 调 `importChanges()`；V4.1.140 及更早调 `importChanges(undefined, true)`。需指定原理图时传 `schematicUuid`，不是 PCB UUID。按冻结层数 `pcb_Layer.setTheNumberOfCopperLayers(targetLayers)`（`2` 或 `4` 层正片）；板框用 `pcb_PrimitivePolyline.create('', 11, createPolygon(['R',0,0,W,H,0,R]), 8, false)`（**注意板内坐标 Y 全为负值 `[-H, 0]`**） |
| 21b | `pcb_Layer.getAllLayers().filter(l => l.type === 'SIGNAL')` 直接当启用铜层数 | 返回结果包含未启用的停用内层（`layerStatus === 0`），误判层数 | 必须同时过滤 `l.type === 'SIGNAL' && l.layerStatus === 1` |
| 22 | `bool(pad.hole)` 判通孔 / 读 `pad.component` / 直接信 `pad.pad[1]` 当通孔宽度 | SOT-89 顶层贴片大焊盘带残留 `hole` 误判双面障碍；`pad.component` 为 `undefined`；**圆形通孔 `pad.pad` 返回 `["ELLIPSE", 1.7, 66.9]`（`1.7` 是枚举码），当成 `1.7 mil` 窄缝会被布线直接横穿短路！** | 通孔唯一判据 `pad.layer === 12`；父器件用 `String(pad.primitiveId).startsWith(comp.primitiveId)`；**通孔尺寸必加修正：`if (w0 < 10 && pad.layer === 12) w0 = h0 = Math.max(w0, h0, 63)`**；贴片 `rot % 180 ≈ 90` 宽高对调，非正交角度（如 `45°` 菱形主控）须转局部旋转坐标系求距 |
| 23 | `pcb_MathPolygon.createPolygon` 传点对数组或末尾 `'Z'` | 返回 `undefined` | 一维命令数组 `[x0,y0,'L',x1,y1,...,x0,y0]`（首尾重合不加 `'Z'`）或 `['R',x,y,w,h,rot,r]` |
| 24 | `overwriteCurrentRuleConfiguration(targetCfg)` 传外层对象或规则缺失时静默跳过/回退 `cfgs[0]` | 目标层规则未生效或误用错误规则；重启后还会退回双层板 | 按 `targetLayers`（2/4）匹配规则，未匹配直接 `throw Error`；传内层 `.config`：`overwriteCurrentRuleConfiguration(targetCfg.config)`，每次会话 DRC 前重设；可直接用 `scripts/check_pcb_drc_ratlines.js` |
| 25 | `for (const r of await pcb_Document.getRatlines())` | `TypeError: ratlines is not iterable` | 传 `{ limit: 500 }`，读 `.items` / `.total` |
| 26 | `pcb_Document.startAutoRouting` / `autoRouting` | 报 `top and bottom layer must be signal layers` 或 30 分钟仅 55% 且违规 | 禁用自动布线，自写几何受控布线器调 `pcb_PrimitiveLine.create` / `pcb_PrimitiveVia.create` |
| 27 | 用 `pcb_PrimitivePolyline.create` 画铜层走线 | GUI 泪滴工具不识别（只认 Track 导线） | 铜层走线必须用 `pcb_PrimitiveLine.create` |
| 28 | 差分对中间/细碎夹缝被灌入表层地铜 | 破坏 90Ω 阻抗、形成单极子铜须 | `pcb_PrimitiveRegion.create(layer, poly, [7] /* NO_POURS */, name, 8, false)` + `rebuildAllCopperRegions()` |
| 28b | 把 `pcb_PrimitivePour.getAll()` 当实铜填充，或直接把 `pcb_PrimitivePoured` 的填充子路径当板级坐标算 20H | 覆铜边框与填充实体是两个图元类；子路径可能是局部/内部坐标，直接比较会得到错误 bbox 与错误 20H 结论 | 覆铜轮廓用 `pcb_PrimitivePour.getAll()` → `getState_ComplexPolygon().getSource()`；填充数量用 `pcb_PrimitivePoured.getAll()` → `getState_PourFills().length`；快照示例见 `scripts/export_pcb_snapshot.py` |

## 四、导出 / 截图 / 文件

| # | 错误/危险写法 | 后果 | 正确写法 |
| :-: | :--- | :--- | :--- |
| 29 | 调 `pcb_ManufactureData.getPngFile` 或硬编码旧 `@projUuid` 拼 `tabId` | 界面卡死无响应，或截图返回 `undefined` | `const actualTab = await eda.dmt_EditorControl.openDocument(pcbUuid)`，再 `getCurrentRenderedAreaImage(actualTab)` |
| 30 | 原理图 `getPngFile({resolution:{width:2800}})` | 超 60s 或 `bad filter type` | 宽度 `2000~2200`，`--timeout 120000`；用户编辑时不要导出 |
| 31 | 调 `sys_FileSystem.saveFile(file)` 导出制造文件 | 弹原生保存框阻塞自动化 | JS 内 `new Uint8Array(await file.arrayBuffer())` 转 Base64 回传 Python 写盘 |
| 32 | 按 UTF-8 + 逗号解析嘉立创 `BOM.csv`/`CPL.csv` | 乱码/列错 | 实为带 `FF FE` 头的 UTF-16LE + 制表符 `\t` |
| 33 | 直接写 `.eprj2` 数据库，或在编辑器打开时手改 `.eprj3` 源文件；只备份 `.eprj3` 索引文件；对编辑器存量 `.esch2/.epcb2` 裸跑严格 `format validate` | `.eprj2` 损坏；`.eprj3` 双向同步冲突；只拷 `.eprj3` 索引会漏掉 `sch/` 与 `pcb/` 导致无法回滚；严格 `format validate` 顶层 `ok:true` 但内层 `value.ok:false` 报大量存量缺省字段 `SCHEMA_REQUIRED` | 修改统一走 EDA API + `save()`；备份使用 `drc_guard.py` / `_eda_client.py` 整目录复制；存量 `.eprj3` 源文件用 `lceda-pro format validate --lenient --file <path>` 并检查 `value.ok` 及 `REF_DANGLING` |
| 34 | `save()` 返回 `true` 就认为落盘 | 在线/半离线都可能未真正落盘 | `os.stat` 核对 `.eprj2` 文件或 `.eprj3` 工程源文件/索引的 `st_mtime`/`st_size`，`getSplitScreenTree()` 全部 `isUnSaved === 0` |
| 35 | `pcb_MathPolygon.createPolygon` 画折线多边形后 `pcb_PrimitiveFill.create` 报 `Cannot read properties of undefined (reading 'primitiveId')` | 折线路径未显式闭合，Fill 内部取不到闭合面；`'R'`/`'CIRCLE'` 模式不触发 | 折线路径末尾追加首点：`[x0, y0, 'L', x1, y1, ..., x0, y0]` |
| 36 | `lib_Footprint.getGeometry(fpUuid, "project")` 读取系统库封装 | 系统库封装返回 `null`，拿不到 `fullBBox`/焊盘 | 第二条参数必须传 `libraryUuid`：`lib_Footprint.getGeometry(fpUuid, libraryUuid)`；可先用 `lib_Footprint.get(fpUuid)` 取库 UUID（LCSC 系统库常用 `0819f05c4eef4c71ace90d822a990e87`）；字段不确定时先跑 `scripts/probe_eda_api.js` |
| 37 | 只调 `pcb_Document.clearRouting()` 就认为旧走线清干净 | `clearRouting()` 主要清理导线/过孔，不保证清理铺铜、区域、填充和 Polyline；误删会丢板框 | 逐类遍历删除残留图元，**保留 `layer === 11` 的板框 Polyline**，最后 `rebuildAllCopperRegions()` + `save()` |
| 38 | 依赖 `pcb_PrimitiveLine.getAll()` 的原始属性名（如统一用 `width` 或 `lineWidth`） | 不同版本字段名不同（导线常见 `lineWidth`，过孔常见 `diameter`/`hole`），脚本取到 `undefined` | 脚本中优先用 `getState_LineWidth()` / `getState_Diameter()` 等状态 getter；`Line.create` 参数名是 `width`，读取字段是 `lineWidth`；快照导出统一归一化为 `width` / `outer_dia` / `drill_dia`；升级后先跑 `scripts/probe_eda_api.js` |
| 39 | 找板框用 `pcb_PrimitiveLine.getAll()` 过滤 `layer === 11` 找不到（返回 0 条）；`pcb_Primitive.getPrimitiveBoardLine()` 在 V4.1.140/4.1.148 返回 `undefined` | 板框不是 Line，而是 Polyline 对象 | 用 `pcb_PrimitivePolyline.getAll()` 过滤 `layer === 11`；其 `polygon` 形如 `{"polygon": ["R", x0, y0, x1, y1, 0, corner]}`（坐标 mil） |
| 40 | 想查 DRC 报出的 `Slot Region` 对象却不在 pads/vias/tracks 里（`obj2Type="Slot Region"`，id 如 `3593337049a2ae9de55`） | Slot Region 是封装内部的隐藏对象，不在 `pcb_PrimitivePad.getAll()` 里；USB-C 下方误放器件/走线会触发 | 用 `eda.pcb_Primitive.getPrimitivesBBox([id])` 反查包围盒；**单个 id 单独调用**（一次传多个 id 返回的是并集，循环调用会看起来像累积）；USB-C Slot Region 约束为 SMD 焊盘 ≥ 0.6 mm、走线 ≥ 1.1811 mm，USB 引脚应从焊盘下边缘向下扇出 |
| 41 | 想按网络/区域统计 DRC 违例 | `checkDetailed().violations[]` 的 `obj1/obj2` 是 primitiveId，与导出行列表不一致会错配 | 用 `export_pcb_snapshot.py` 导出的 id 建立 id→对象映射，再按 obj1/obj2 用并查集分簇；回归对比键包含类型/网络/间距/层/位置 |
| 42 | 批量 `delete(id)` 后马上 `create` 同网络线段/过孔，结果出现“删不掉的旧线段”，且 id 变了、端点被改 | `delete()` 返回 true 但生效有延迟；紧接着 `create` 同网线段时 LCEDA 会把新旧共线/相邻线段自动合并 | 必须：循环 delete → 等 600~800 ms → `getAll()` 确认该网络计数为 0 → 再 create；推送脚本内加 wait |
| 43 | 出现 length=0 的飞线（start 与 end 同坐标），或 Via-Via 违规 | A* 连续换层可能在同一格点生成两颗完全重合的过孔；同网重复过孔仍会被 DRC/飞线逻辑判为问题 | 按 (net, x, y) 对新增过孔去重；已存在重复时删掉多余那颗后 rebuild + save 再查 |
| 44 | 用 `add_teardrops.py` 加完等效泪滴后在 `pours/lines` 里查不到数量 | 该脚本生成的等效泪滴是 `pcb_PrimitiveFill` 图元（GUI 原生泪滴则不是独立 Fill） | 脚本方案用 `eda.pcb_PrimitiveFill.getAll().length` 与 `.created.json` 核对；若未来客户端开放官方原生泪滴 API 则直调原生接口 |
| 45 | `Component.modify(id,{rotation:...})` 旋转 2-pad 器件后按旧坐标布线 | 旋转绕组件原点进行，两个焊盘的位置互换 | 修改后重新导出/读取焊盘坐标，再做扇出与布线规划 |
| 46 | 用 `pcb_PrimitiveLine.create` 创建多段共线线段，导出时数量/端点与计划不一致 | LCEDA 自动合并同网共线的相邻/重叠线段（保留或改写 primitiveId） | 不要依赖“创建=导出”；以导出快照为准做后续校验，pin/端点匹配用容差 |
| 47 | 假设 `checkDetailed({ includeGroups: true }).violations` 是分组对象或按 `groups` 读总数 | 当前版本 `violations` 是数组，`groups` 结构可能不存在，统计为 0 或报错 | 读 `Array.isArray(drc.violations)` 后按 `ruleName + errorType` 自行统计；总数看 `drc.totalCount` |
| 48 | 假设 `layer === 11` 只有 1 条 Polyline（板框） | 强弱电隔离铣槽也画在 `layer 11`，会把合法槽误判为多余板框或删掉 | 区分主闭合外框与设计内槽；验收时要求“主外框 1 个 + 槽与设计一致”，不是无条件仅 1 条 |
| 49 | 把 `checkDetailed().violations[]` 中的 `minDistance` / `clearance` 当成毫米（`mm`）换算 | 例如 `Hole vs Hole` 报错 `clearance: 1.1811`，误读为 `1.1811 mm (46.5 mil)` 会把两颗 12 mil 过孔中心距算成荒谬的 `58.5 mil`，导致全板误判无孔可放 | **JLCEDA `checkDetailed()` 返回的 `minDistance` / `clearance` 单位是 `10 mil`（`0.254 mm`）！** `1.1811 × 10 = 11.811 mil = 0.3000 mm`（嘉立创标准孔壁净距，含同网过孔；两颗 `12 mil` 钻孔中心距 `≥ 24.0 ~ 25.0 mil` 即可） |

## 五、版本 API / CLI 变化

> 核对来源：V4.1.140 客户端内置 `pro-api/0.3.112.ad720ead/api-types.schema.json` 与 V4.1.128 `pro-api/0.3.101.420b48f4/api-types.schema.json` 的结构化 diff，以及两版 `--help`。V4.1.140 的 `format-types.schema` 与 V4.1.128 完全相同（SHA-256 一致），无设计文件格式字段变化。

### 5.1 CLI 变化

- `open` 默认改为 headless；`--headless true` 仍是默认行为，需要可见窗口时用 `--no-headless`。
- `open` 新增 `--mode <online|half_offline|offline>`，可直接为 CLI 会话指定运行模式；返回的 `mode` 是实际生效模式。
- `mode` 改为会话级：`mode query --session <sessionId>` 读取会话模式；`mode switch --session <sessionId> --target ...` 只允许切换 CLI 打开的会话，用户 GUI 窗口返回 `MODE_SWITCH_LOCKED`，不再全局切换。
- 新增 `extension install|uninstall|set-status` 命令（均需 `--session`）。
- 本 Skill 推荐固定流程：`open --path <工程> --mode half_offline` → 取 `value.sessionId` → `mode query --session <id>` 确认 `HALF_OFFLINE`。

### 5.2 API schema 变化（0.3.101 → 0.3.112）

- 内置 API schema 的 `$defs` 由 723 增至 745：新增 23 个类型、移除 1 个类型（`TPCB_LayersOfLine`）。
- `PCB_PrimitiveLine` / `PCB_PrimitiveArc` 的层参数和状态 getter 由 `TPCB_LayersOfLine` 收窄为 `TPCB_LayersOfCopper`；板框、丝印等非铜层几何改用 `PCB_PrimitivePolyline`。`PCB_PrimitivePolyline` 改用新增的 `TPCB_LayersOfPolyline`，其中仍包含 `layer 11` 板框；旧代码引用已移除的 `TPCB_LayersOfLine` 需相应替换。
- 新增丝印颜色 API：`PCB_PrimitiveComponent.setSilkColor(primitiveIds, color)`（alpha）；`IPCB_PrimitiveComponent` / `IPCB_PrimitiveAttribute` / `IPCB_PrimitiveFill` 新增 `getState_SilkColor` / `setState_SilkColor`（组件侧为 alpha，属性/Fill 为 public）；对应 modify options 新增 `silkColor`（RGB HEX，`null` 恢复默认）。
- 光追 3D 预览：`PCB_RayTracerEngine` 新增 `resumeRender`、`getMaterials`、`setMaterial`；`exportImage` 支持 `width` / `height` / `timeoutMs`；`getRenderConfigurations` 的返回值可能为 `null`。这些是 beta 接口，仅用于 3D 预览/材质，不替代 2D PCB 几何检查。
- 新增 `SYS_DeviceStandardization`（alpha：`getPendingDevices` / `applyDevices`）及 18 个配套类型；新增 `SYS_FormatConversion.convertStepToObj`、`IPCB_PrimitivePoured.getState_Net`。
- 网络类 / 等长组数据项新增 `mixed` 字段，用于表示组内成员网络特殊色不一致（`true` 时 `color` 为 `null`）；仅在读取对应分组数据时使用。
- `EPCB_AutoRoutingCornerStyle` 与 `IPCB_AutoRoutingProps.cornerStyle` 已标记 deprecated：自动布线现仅支持 45°；本 Skill 仍禁用自动布线。
- `SCH_PrimitiveWire.create` / `SCH_PrimitiveBus.create` 返回 `undefined` 表示创建失败（如非法多段线坐标组），调用后先判空；通信层无响应（超时）时仍抛异常。
- 仍无原生泪滴创建 API；`getGerberFile` 的 `TearDrop` 导出开关不变。

### 5.3 V4.1.140 既有实测行为（跨版本继续核对）

- `sch_PrimitiveComponent.modify` 支持 `designator` 字段可改位号。
- 修改属性/标签后需逐个 wait + get。
- 标签存导线远端；`sch_PrimitiveWire.delete` 会连带删标签。
- `pcb_PrimitivePad.getAll()` 返回对象无 `.component`、`parentPrimitiveId` 可用。
- `pcb_Primitive.getPrimitiveBoardLine()` 仍为未实现，返回 `undefined`；找板框用 `pcb_PrimitivePolyline.getAll()` 过滤 `layer === 11`。
- 泪滴：V4.1.140/4.1.148 均未开放原生一键泪滴 API；可用 GUI【工具 → 泪滴】（参数见 `pcb-rules.md` §6）或 `scripts/add_teardrops.py` 生成等效 `pcb_PrimitiveFill`；`getGerberFile` 图层枚举中存在 `"TearDrop"` 导出开关。
- 字段探查结论：`pcb_MathPolygon.createPolygon` 的 `'L'` 路径必须显式闭合（见 #35）；`lib_Footprint.getGeometry` 对系统库必须传 `libraryUuid`（见 #36）。

### 5.4 V4.1.148 相对 V4.1.140 的 API / 格式变化

> 核对来源：V4.1.148 客户端内置 `pro-api/0.3.117.5bee4478/api-types.schema.json` 与 V4.1.140 `pro-api/0.3.112.ad720ead/api-types.schema.json` 的结构化 diff，以及 `lceda-pro doc api` 与 2026-12-28 更新记录。两版 API `$defs` 均为 745 个，新增 1 个、移除 1 个，**没有新增工作流方法**。

- **破坏性语义变化：`PCB_Document.importChanges`**
  - V4.1.140：`importChanges(uuid?, force?)`；`force` 默认 `false`，会进入用户确认流程。`HALF_OFFLINE` 自动化必须显式传 `force=true`。
  - V4.1.148：`importChanges(uuid?)`；移除 `force` 参数，调用即跳过确认、自动全量导入并等待完成。
  - `uuid` 是**原理图 UUID**，不是 PCB UUID；同一 Board 已关联原理图时直接省略，传错对象会导致导入失败或返回 `false`。
  - 跨版本脚本不要硬编码第二种写法；先读版本再分支：

```javascript
function editorVersionAtLeast(target) {
  const raw = String(
    eda.sys_Environment.getEditorCurrentVersion(true) ||
    eda.sys_Environment.getEditorCurrentVersion() || ''
  );
  const current = raw.split(/[^0-9]+/).filter(Boolean).slice(0, 3).map(Number);
  const wanted = target.split('.').map(Number);
  if (current.length < 3 || wanted.length < 3) return false;
  for (let i = 0; i < 3; i++) {
    if (current[i] !== wanted[i]) return current[i] > wanted[i];
  }
  return true;
}

async function importSchematicChanges(schematicUuid) {
  return editorVersionAtLeast('4.1.148')
    ? eda.pcb_Document.importChanges(schematicUuid)
    : eda.pcb_Document.importChanges(schematicUuid, true);
}
```

  - `SYS_Environment.getEditorCurrentVersion` 在 V4.1.128 / V4.1.140 / V4.1.148 均存在，可安全用于能力分支；不要把布尔参数继续传给 V4.1.148 当作兼容方案。
- **3D 预览外观选项（beta）**：新增 `IDMT_Pcb3DPreviewAppearanceOptions`；`DMT_EditorControl.openPcb3DPreview(tabId?, splitScreenId?, previewOptions?)` 新增可选 `previewOptions`，只覆盖本次预览的基板材质、颜色、喷镀、背景和层发散等外观，不写回工程数据，不替代 2D 几何/DRC 检查。
- **内部类型清理**：移除 `IAutoRouteBoardSources`，未新增替代的自动布线工作流 API；本 Skill 继续禁用自动布线。
- **丝印颜色状态接口转正**：`IPCB_PrimitiveComponent` / `IPCB_PrimitiveAttribute` / `IPCB_PrimitiveFill` 的 `getState_SilkColor` / `setState_SilkColor` 可见性由 `alpha` 升为 `public`；`PCB_PrimitiveComponent.setSilkColor` 仍为 `alpha`。未新增原生泪滴 API。
- **格式 schema 以放宽为主**：`format-types.schema` 的 `$defs` 仍为 199 个，无新增/删除、无 `required` 变化；语义变化主要是 8 位颜色、可空字段、命名颜色和少量正则校验修正。V4.1.148 可能写出旧版严格校验器不接受的值；回退到 V4.1.140 前先用当前客户端的 `format validate --lenient` 复核，不要假设新文件可无验证降级。
- **CLI 会话模型未发现变化**：`open --mode half_offline`、会话级 `mode query/switch` 与 `HALF_OFFLINE` 门禁继续沿用。
