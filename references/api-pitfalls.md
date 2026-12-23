# JLCEDA Pro V4.1.128 API 踩坑速查表

> 适用：`HALF_OFFLINE` 半离线 + `lceda-pro.exe invoke`。使用任何 API 前先在此核对；客户端 `doc api` 输出与本表冲突时以客户端为准。

## 一、会话 / 文档 / 环境

| # | 错误/危险写法 | 后果 | 正确写法 |
| :-: | :--- | :--- | :--- |
| 1 | 重启后沿用旧 `sessionId` 或只调 `activateDocument` | `SESSION_NOT_FOUND` / `DOCUMENT_NOT_ACTIVE` | 先 `lceda-pro session list`；操作前 `const tab = await eda.dmt_EditorControl.openDocument(uuid)` + `activateDocument(tab)` |
| 2 | 对已打开页面调 `waitForDocumentReady(tab, 30000)` | 白等 30s 超时 | 直接 `openDocument` + `activateDocument`；原理图再 `sch_Document.waitForAllDocsConsistent({timeoutMs:30000})` |
| 3 | `dmt_EditorControl.zoomToBoardOutline()` | `TypeError: is not a function` | `eda.pcb_Document.zoomToBoardOutline()`；原理图用 `dmt_EditorControl.zoomToAllPrimitives(tab)` |
| 4 | 重启后 PCB 只见顶层 | 非激活层处于隐藏/单层显示 | `pcb_Layer.setInactiveLayerDisplayMode(0)` + `setInactiveLayerTransparency(0)` + `selectLayer(1)` + `pcb_Document.zoomToBoardOutline()` |
| 5 | 用 `--args` 传几十 KB JSON / PowerShell 内联 `python -c "..."` | 命令行截断 / 引号解析错 | Python 把 JSON 写进临时 `.js` 顶部，`invoke --code-file`；检查逻辑写成独立 `.py` |

## 二、原理图

| # | 错误/危险写法 | 后果 | 正确写法 |
| :-: | :--- | :--- | :--- |
| 6 | 调 `sch_SourcePrimitive*`（update/add/removeNetLabel） | 半离线 CLI 下高概率挂起超时（忽略 `doc api` 里推荐 CLI 用 `SCH_SourcePrimitive*` 的静态注释） | 已打开并激活图页后，统一用 `sch_PrimitiveComponent / Pin / Wire / Attribute / Rectangle / Text` |
| 7 | `lib_Device.search("TPS2553")` 不带分页参数 | 全库检索 30s 超时 | `lib_Device.search("C55266", undefined, undefined, undefined, 5, 1)` |
| 8 | `sch_PrimitiveComponent.create` 传 16 位短缓存 UUID 或漏传 `addIntoPcb` | 16 位 UUID 挂死 120s；漏传 `addIntoPcb=true` 导致导出网表和转 PCB 漏掉该器件 | 查 32 位云端 UUID，并传满 8 参数：`create(dev, x, y, undefined, rot, mirror, true, true)` |
| 9 | 调 `sch_PrimitiveComponent.initUuid()` 或未绑定 UUID 就直接调 `createNetFlag` | `initUuid()` 超时；直接 `createNetFlag` 找不到符号报错，导致退化去贴文字标签 | 先调 `setNetFlagComponentUuid_Power(DEV_PWR)` 与 `setNetFlagComponentUuid_Ground(DEV_GND)` 绑定离线库持久 UUID，再 `createNetFlag("Power"\|"Ground", net, x, y, 0, false)` |
| 10 | 删掉用户拖放的临时电源/地符号后引用其 UUID | 报"获取器件详情失败" | 用离线库 `0819f05c4eef4c71ace90d822a990e87` 中：Power `c19033e4f560428090e4fc097513e5e3`、Ground `9a64ac5790a940f7ae40fc736dc6faff` |
| 10b | `sch_PrimitiveRectangle.create(x, y, w, h, ...)` 把 `y` 当左下角，或给 `sch_PrimitiveText.create` 传对象参数 | 原理图 Y 向上为正，矩形第 2 参数 `topLeftY` 是**顶部 Y**（框体向下占 `[topY-h, topY]`），当左下角会整体下移 `h`；`Text.create` 传对象直接报错 | 矩形：`create(x, topY, w, h, 6, 0, color, null, 1, 1/*虚线*/, 0)`；文本：`create(x, y, text, 0, color, null, fs, bold, false, false, 0)` |
| 11 | `sch_PrimitivePin.modify(id, { noConnected: true })` | 引脚 Y 坐标被正负取反飞出器件 | 必带原坐标：`modify(id, { x: pin.x, y: pin.y, noConnected: true })` |
| 12 | `sch_PrimitiveComponent.modify` 批量硬传 `mirror: false` | 原本镜像的器件（如 LDO）引脚左右反置 | 保留原 `mirror` 值；连线前用 `getAllPinsByPrimitiveId` 硬校验引脚坐标 |
| 13 | `sch_PrimitiveWire.create([[x1,y1],[x2,y2]], net)` | `Error: create failed!` | 扁平四元数组 `create([x1, y1, x2, y2], net)`，端点对齐 5 单位栅格 |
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
| 21 | `pcb_Document.importChanges(pcbUuid)` 或空白 PCB 未设叠层/板框就布线 | 默认 `force=false` 静默不更新；新建 PCB 默认仅 2 层且无板框；用 `Line.create` 画板框层(`11`)报错 | 按冻结层数 `pcb_Layer.setTheNumberOfCopperLayers(targetLayers)`（`2` 或 `4` 层正片）；板框用 `pcb_PrimitivePolyline.create('', 11, createPolygon(['R',0,0,W,H,0,R]), 8, false)`（**注意板内坐标 Y 全为负值 `[-H, 0]`**）；再 `importChanges(pcbUuid, true)` |
| 21b | `pcb_Layer.getAllLayers().filter(l => l.type === 'SIGNAL')` 直接当启用铜层数 | 返回结果包含未启用的停用内层（`layerStatus === 0`），误判层数 | 必须同时过滤 `l.type === 'SIGNAL' && l.layerStatus === 1` |
| 22 | `bool(pad.hole)` 判通孔 / 读 `pad.component` / 直接信 `pad.pad[1]` 当通孔宽度 | SOT-89 顶层贴片大焊盘带残留 `hole` 误判双面障碍；`pad.component` 为 `undefined`；**圆形通孔 `pad.pad` 返回 `["ELLIPSE", 1.7, 66.9]`（`1.7` 是枚举码），当成 `1.7 mil` 窄缝会被布线直接横穿短路！** | 通孔唯一判据 `pad.layer === 12`；父器件用 `String(pad.primitiveId).startsWith(comp.primitiveId)`；**通孔尺寸必加修正：`if (w0 < 10 && pad.layer === 12) w0 = h0 = Math.max(w0, h0, 63)`**；贴片 `rot % 180 ≈ 90` 时宽高对调 |
| 23 | `pcb_MathPolygon.createPolygon` 传点对数组或末尾 `'Z'` | 返回 `undefined` | 一维命令数组 `[x0,y0,'L',x1,y1,...,x0,y0]`（首尾重合不加 `'Z'`）或 `['R',x,y,w,h,rot,r]` |
| 24 | `overwriteCurrentRuleConfiguration(targetCfg)` 传外层对象或规则缺失时静默跳过/回退 `cfgs[0]` | 目标层规则未生效或误用错误规则；重启后还会退回双层板 | 按 `targetLayers`（2/4）匹配规则，未匹配直接 `throw Error`；传内层 `.config`：`overwriteCurrentRuleConfiguration(targetCfg.config)`，每次会话 DRC 前重设 |
| 25 | `for (const r of await pcb_Document.getRatlines())` | `TypeError: ratlines is not iterable` | 传 `{ limit: 500 }`，读 `.items` / `.total` |
| 26 | `pcb_Document.startAutoRouting` / `autoRouting` | 报 `top and bottom layer must be signal layers` 或 30 分钟仅 55% 且违规 | 禁用自动布线，自写几何受控布线器调 `pcb_PrimitiveLine.create` / `pcb_PrimitiveVia.create` |
| 27 | 用 `pcb_PrimitivePolyline.create` 画铜层走线 | GUI 泪滴工具不识别（只认 Track 导线） | 铜层走线必须用 `pcb_PrimitiveLine.create` |
| 28 | 差分对中间/细碎夹缝被灌入表层地铜 | 破坏 90Ω 阻抗、形成单极子铜须 | `pcb_PrimitiveRegion.create(layer, poly, [7] /* NO_POURS */, name, 8, false)` + `rebuildAllCopperRegions()` |

## 四、导出 / 截图 / 文件

| # | 错误/危险写法 | 后果 | 正确写法 |
| :-: | :--- | :--- | :--- |
| 29 | 调 `pcb_ManufactureData.getPngFile` 或硬编码旧 `@projUuid` 拼 `tabId` | 界面卡死无响应，或截图返回 `undefined` | `const actualTab = await eda.dmt_EditorControl.openDocument(pcbUuid)`，再 `getCurrentRenderedAreaImage(actualTab)` |
| 30 | 原理图 `getPngFile({resolution:{width:2800}})` | 超 60s 或 `bad filter type` | 宽度 `2000~2200`，`--timeout 120000`；用户编辑时不要导出 |
| 31 | 调 `sys_FileSystem.saveFile(file)` 导出制造文件 | 弹原生保存框阻塞自动化 | JS 内 `new Uint8Array(await file.arrayBuffer())` 转 Base64 回传 Python 写盘 |
| 32 | 按 UTF-8 + 逗号解析嘉立创 `BOM.csv`/`CPL.csv` | 乱码/列错 | 实为带 `FF FE` 头的 UTF-16LE + 制表符 `\t` |
| 33 | 直接写 `.eprj2` | 损坏工程 | `.eprj2` 是 SQLite 3，只读可 `sqlite3.connect('file:...?mode=ro', uri=True)`，写入只走 EDA API + `save()` |
| 34 | `save()` 返回 `true` 就认为落盘 | 在线/半离线都可能未真正落盘 | `os.stat` 核对 `.eprj2` 的 `st_mtime`/`st_size`，`getSplitScreenTree()` 全部 `isUnSaved === 0` |

## 五、版本差异提醒（V2 改版实测补充）

- `sch_PrimitiveComponent.modify` 支持 `designator` 字段可改位号。
- 修改属性/标签后需逐个 wait + get。
- 标签存导线远端；`sch_PrimitiveWire.delete` 会连带删标签。
- `pcb_PrimitivePad.getAll()` 返回对象无 `.component`、`parentPrimitiveId` 可用。
- 泪滴：V4.1.128 未开放原生一键泪滴 API，仅在 GUI【工具 → 泪滴】生成（参数见 `pcb-rules.md` §6）；`getGerberFile` 图层枚举中存在 `"TearDrop"` 导出开关。
