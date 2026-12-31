# 画板工作流 SOP（命令、脚本模板与保存核验）

适用：嘉立创EDA专业版 `V4.1.148`（兼容 `V4.1.140` / `V4.1.128`），`HALF_OFFLINE` 半离线模式，Windows + PowerShell + `lceda-pro.exe` CLI；支持 `.eprj2` 与 `.eprj3`。

## 0. 环境与会话确认

```powershell
# PowerShell 注意：lceda-pro.exe 为 GUI 子系统程序，直接裸调不输出 stdout，交互执行必须管道接 | Out-String！
lceda-pro.exe doctor | Out-String                              # 检查本地桥接服务是否已连接
lceda-pro.exe session list | Out-String                        # 查询已有会话；重启后 sessionId 会变
lceda-pro.exe open --path <绝对路径.eprj2|.eprj3> --mode half_offline | Out-String
lceda-pro.exe mode query --session <sessionId> | Out-String    # 必须返回 HALF_OFFLINE
python scripts/check_eprj2.py <绝对路径.eprj2>                 # 只读审计 SQLite、分支、文档结构与最新 .epro2 备份
python scripts/check_eprj3.py <绝对路径.eprj3或目录>            # 只读审计索引、引用、源文件记录流与孤儿 POURED
```

- **会话获取标准顺序（防 `.eprj2` 文件锁卡在 `Start Page`）**：
  1. 先跑 `lceda-pro.exe session list | Out-String`；若目标 `.eprj2` / `.eprj3` 已经处于 `status: "alive"` 且 `mode: "HALF_OFFLINE"`（尤其是用户桌面 GUI 正打开该工程时），**直接复用该 `sessionId`**，操作完成后**绝不调用 `session close` 或关闭用户窗口**；
  2. 仅当目标工程尚未打开时，再执行 `lceda-pro open --path <绝对路径> --mode half_offline` 取返回的 `value.sessionId`。
- V4.1.140+ 的 `open` 默认 headless；确实需要可见窗口时才加 `--no-headless`。`--mode` 是 V4.1.140 新增参数，旧版本先以 `open --help` 核对。
- `mode switch --session <sessionId> --target half_offline` 只能切换本 CLI 打开的会话；用户从 GUI 打开的窗口会返回 `MODE_SWITCH_LOCKED`，不要尝试切换或关闭用户窗口，应改用 `open --mode half_offline` 新建 CLI 会话。
- 用户从欢迎页"最近工程"手动打开的会话，`session list` 中可能 `origin: "user", path: null`，保存位置未必是外部 `.eprj2` / `.eprj3`，务必用 `open --path` 或在 `save()` 后用 `os.stat` 核实磁盘文件更新。
- 写操作前先备份：`.eprj2` 用 `copy Project/.../<name>.eprj2 backup/<name>_before_<step>.eprj2`；`.eprj3` 用 `Copy-Item -Recurse <工程目录> backup/<name>_before_<step>`，**不能只备份 `.eprj3` 索引文件**。
- **备份后直接修改原工程**，不要默认创建 `_work` 工作副本；只有用户明确要求保留原工程不动时才使用副本。备份只是回退手段，不是改副本的理由。
- 安装路径不在 PATH 时用绝对路径，例如 `D:/CodeAPP/LCEDA/lceda-pro/lceda-pro.exe`（可用环境变量 `LCEDA_PRO` 覆盖，见 `scripts/invoke_save.py`）。
- `.eprj2` 是 SQLite 工程库，`check_eprj2.py` 只校验完整性和文档结构；设计数据位于 `history_data` 的不透明载荷中，完整 PCB 几何检查请用 `.epro2` 备份或受支持的导出文件。
- `.eprj3` 是文件夹工程：`.eprj3` JSON 索引 + `sch/`、`pcb/`、`panel/` 下的 `.esch2/.epcb2/.epan2` 记录流；`check_eprj3.py` 只读审计索引、源文件与孤儿 `POURED`。存量源文件可用 `lceda-pro format validate --lenient --file <源文件> | Out-String`（检查内层 `value.ok`，新生成文件用严格模式）复核；本 Skill 的工程修改仍统一走 EDA API + `save()`，避免与编辑器双向同步竞态。
- 本仓库所有连接 EDA 的 Python 脚本（`export_pcb_snapshot.py`、`export_sch_snapshot.py`、`export_manufacture.py`）均已通过 `scripts/_eda_client.py` 内置 `doctor` 冷启动自动预热（40s 上限），避免冷启动耗时 >15s 触发 `SPAWN_OWNER_TIMEOUT`。
- **从零新建空白工程与板子**（仅在新建项目时执行；V4.1.140+ 默认 `eprj3`，旧项目兼容可显式传 `eprj2`）：
  ```js
  const projectUuid = await eda.dmt_Project.createProject("ProjName", "Proj-Friendly", undefined, undefined, "desc", undefined, "eprj3");
  await eda.dmt_Project.waitForReady().catch(() => {});
  const boardName = await eda.dmt_Board.createBoard();
  await eda.dmt_Project.waitForReady().catch(() => {});
  ```

### 0.1 启动、会话丢失与超时恢复

- 正常启动优先 `lceda-pro open --path <绝对路径.eprj2|.eprj3> --mode half_offline`（V4.1.140+ 默认 headless；需要可见窗口才加 `--no-headless`），直接取返回值里的 `value.sessionId`；`session list` 可能不会立即出现新会话，不要只依赖它。
- 若直接用短生命周期 `exec_command` 启动 GUI 出现 `EPIPE`/进程退出，或 `Start-Process -WindowStyle Hidden` 后命令空间不可用：用一个常驻控制台启动 EDA，等待约 12 s 后再 `open --path`。
  ```powershell
  Start-Process -FilePath 'C:\Windows\System32\cmd.exe' `
    -ArgumentList @('/k', '"D:\CodeAPP\LCEDA\lceda-pro\lceda-pro.exe"')
  Start-Sleep -Seconds 12
& 'D:\CodeAPP\LCEDA\lceda-pro\lceda-pro.exe' open --path 'D:\path\to\project.eprj2'
# .eprj3 同理：把路径换成 ...\project\project.eprj3
  ```
- `invoke` 超时后先 `lceda-pro session list` 确认会话状态；只对确认卡死的会话执行 `session close` → `session abort`，不要无差别杀全部 `lceda-pro` 进程（可能误杀用户正在编辑的窗口）。状态不明时再重启客户端，重启前先确认用户工程已保存。
- 操作文档前：`const tab = await eda.dmt_EditorControl.openDocument(uuid)` + `activateDocument(tab)`；`pcb_Document.waitForAllDocsConsistent` 不存在（仅原理图有），PCB 写入后使用短暂等待 + `save()` + 磁盘 `st_mtime`/`st_size` 核验。

## 1. 需求、板型与层数约束冻结

在动手前把以下内容写进方案并请用户确认：
1. **板卡功能边界与子系统**：供电来源（USB 5V / 工业 12V~24V / 单节锂电池 / 纽扣电池）与整板峰值电流预算、主控选型（或无主控扩展板）、传感器/通信接口（I2C/SPI/UART/RS-485/CAN）、功率负载电流与感性/阻性类型、强弱电隔离要求；
2. **层数决策（2 层 vs 4 层自适应）**：
   - **优先推荐 4 层板（`JLC04161H-7628`）**：含 `≥ 48` 脚 `0.5 mm` 细间距 MCU、USB/RS-485/CAN 差分总线、`12V/24V` DC-DC 开关电源与精密 ADC 混合信号、无线射频模组或高密度双面布局（嘉立创 `≤ 100×100 mm` 四层打样性价比极高，完整 `L15 GND` 平面可大幅降低 EMI 与布线难度）；
   - **可选 2 层板**：简单传感器转接板、按键/灯板、低脚数单芯片小板、直插继电器底板，或用户明确要求双面板批量降本时采用（严格执行 `pcb-rules.md` §3.2 的底层连续地平面与星形宽电源走线规范）；
3. **机械与工艺约束**：板框尺寸与圆角、单面经济型 SMT（基础库优先）vs 双面手工电烙铁焊、固定不动的结构件（连接器/排针/定位孔/FPC 座上下接方向）、特殊外观（沉金露铜环、开槽隔离）。约束一旦确认，脚本里把固定件硬编码跳过移动。

## 2. 原理图分区架构与构建（必读 `references/schematic-rules.md`）

0. **图幅扩容与实线网格分区规划（开工第一步）**：
   - 凡 `> 35` 颗器件、或含 `≥ 48` 脚主控/多组双排长排针、或 `≥ 7` 个功能模块，**必须先用 `DMT_Schematic.modifySchematicPageTitleBlock` 正式接口升级为 A3**（V4.1.148 实测 `1655×1170`，旧版可能为 `1650×1170`），并回读实际图框 BBox 断言通过（代码见 `schematic-rules.md` §1），严禁只改图框属性文字或硬塞在 A4 导致参数文字撞导线！
   - 扣除右下角标题栏（宽约 `670`、高 `200`，即 `x0 = pageW - 670`）后，紧贴图框内壁按 2~3 列 × 2~4 行切分实线网格功能区，用 `sch_PrimitiveRectangle.create(x, topY, w, h, 0, 0, null, null, 1, 0, 0)` 绘制**主题自适应实线网格框**（`color=null` 自动适配黑底绿/白底红，注意 `topY` 为顶部 Y，框体向下覆盖 `[topY-h, topY]`），配 `sch_PrimitiveText.create(..., null, null, 24, true, false, false, 5)` 在每个分区**底部居中**放置大号粗体模块标题；关键说明采用就近注释（`color=null`），备选/不焊接电路用半透明中性灰遮罩框。布局后逐个断言器件/导线/文字 BBox 在所属分区内且不与标题栏相交。
   - 导出原理图快照后运行 `python scripts/check_sch_graph.py <snapshot.json> --strict-layout`；`[OUTSIDE-ZONE]`、`[OUTSIDE-PAGE]` 与 `[TITLE-BLOCK-OVERLAP]` 必须为 0。
   - **严格执行三级连线分层（严禁全图所有引脚拉 20 单位短桩贴文字飞标！）**：
     1. **同分区内部电路**：必须用正交导线直接连通（局部无标号网络在一段主导线赋 `netName` 并隐藏其 `Name` 属性文字）；
     2. **全局电源与地（`GND / +3V3 / +5V / VBUS / VDDA`）**：必须先调 `setNetFlagComponentUuid_Power / Ground` 绑定离线系统库 UUID，再调 `createNetFlag("Power" | "Ground", net, x, y, 0, false)` 放置标准电源横杠和接地符号（**严禁用 `"GND"` / `"+3V3"` 纯文本 NetLabel 代替**）；
     3. **跨分区信号与排针引出**：仅跨区信号才用 `25~35` 单位水平引线 + 单端对齐 `NetLabel`。
- **四段式轻量 `invoke` 切分与写前硬守卫（严禁把整板全塞进单次 60s `invoke`）**：
  - 任何大型原理图构建/重构必须拆成轻量独立 `invoke`（单次耗时控制在 10~25s 内）：`① 查库与器件创建` → `② 回读引脚实测坐标 + Python 离线算线与防撞` → `③ 批量连线/实线网格/标题 + save()` → `④ 独立 invoke 导出网表 + sch_Drc + 快照`。
  - 修改存量原理图前，脚本头部**必须加写前硬守卫**，防止页面未激活（`comps.length === 0`）时误删或误保存：
    ```js
    const comps = (await eda.sch_PrimitiveComponent.getAll()) || [];
    if (comps.length < 1) throw new Error("Guard failed: active schematic has 0 components, abort without save");
    ```
1. **先查库再建器件**：`eda.lib_Device.search("C55266", undefined, undefined, undefined, 5, 1)` 拿 32 位云端 UUID 和 `libraryUuid`，再 `sch_PrimitiveComponent.create(dev, x, y, undefined, rot, mirror, true, true)`（**第 7/8 参数 `addIntoBom=true, addIntoPcb=true` 必须显式传 `true`**，否则导出网表和转 PCB 会漏器件）。裸调 `search("关键字")` 会全量检索 30s 超时。
2. **全局电源/地符号绑定与创建**：半离线系统库 `libraryUuid: "0819f05c4eef4c71ace90d822a990e87"` 中持久存在：
   - `Power`（`+5V` / `+3V3` / `VBUS` / `VDDA` 通用）：`uuid: "c19033e4f560428090e4fc097513e5e3"`；
   - `Ground`（`GND`）：`uuid: "9a64ac5790a940f7ae40fc736dc6faff"`；
   - **调用 `createNetFlag` 前必须先执行 `await eda.sch_PrimitiveComponent.setNetFlagComponentUuid_Power(...)` 和 `setNetFlagComponentUuid_Ground(...)`**，否则半离线创建会失败！不要 `initUuid()`（半离线超时）；不要引用用户拖放的临时符号 UUID。
3. **坐标系与旋转**（Y 轴向上为正，直接使用 `getAll()` 同一坐标系，不要自行取反）：
   - `rot=90` 逆时针 90°：`(lx,ly)->(-ly,lx)`；`rot=180`：`(-lx,-ly)`；`rot=270` 顺时针 90°：`(ly,-lx)`。
   - 极性电容等符号引脚顺序可能与无极性阻容相反，摆位后必须按实际坐标核对。
   - 移动已有器件时保留原 `mirror` 值（批量传 `mirror:false` 会把原本镜像的器件引脚左右反置）。
4. **连线前硬断言**：所有器件摆位后、画第一根线前，遍历 `getAllPinsByPrimitiveId(id)` 与规划的引脚坐标逐一比对（误差 `< 0.1`），不匹配立即中止。
5. **导线**：`eda.sch_PrimitiveWire.create([x1, y1, x2, y2], net)`，扁平四元数组；端点满足 `x % 5 == 0 && y % 5 == 0`。同网络 T 型汇合处把长线在交点切成端点严格重合的分段；不同网络十字交叉只要交点不是任何线段端点就不会短接。
6. **网络标号**：`createNetLabel` 可能返回 `undefined`，创建后用 `getAll()` 按坐标回查 ID。向左延伸用 `rotation:0, alignMode:9`（严禁 `rotation:180`，文字会上下倒置）；向右默认 `alignMode:3`。删除 `sch_PrimitiveAttribute.delete` 恒无效，删父导线即可连带删除 NetLabel。
7. **保留自定义网络名且不显示冗余文字**：主导线创建时传入 `netName`，再找到该导线 `key === "Name"` 子属性 `modify(attrId, { valueVisible: false })`，防止网表退化为 `$1N...` 匿名网。
8. **属性挪位**逐个 `modify` + wait，批量并发易丢失。
9. **NC 引脚**：`sch_PrimitivePin.modify(pinId, { x: pin.x, y: pin.y, noConnected: true })`，必须带回原坐标。
10. 写完后 `await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 })` + `await eda.sch_Document.save()`，核对磁盘文件。

## 3. 网表校验

`save()` 之后，**在下一次独立 `invoke`** 中执行：

```js
const file = await eda.sch_ManufactureData.getNetlistFile("netlist", "JLCEDA");
// 解析 JSON 中每个器件的 pinInfoMap[].net，统计网络数、已连引脚数、NC 引脚列表
const drc = await eda.sch_Drc.check(false, false, true);   // 期望 []
// 注：V4.1.148 已无 sch_Drc.checkComponentOverlaps，器件/文字/导线防撞统一由 check_sch_graph.py --strict-layout 离线核验
```

- 预期网表（器件/网络/连接引脚/NC 列表）写成基线 JSON 保存，与导出结果逐网络逐引脚比对，要求 **0 差异**。
- `sch_Netlist.getNetlist()` 已废弃返回空串；`Protel2` 文本网表缓存滞后，不可作准。
- 大批改完立即在同一 invoke 查 DRC 可能读到旧编译缓存（全图假 `CHECKFLOATPIN`），隔一次 invoke 再查。
- **原理图快照导出与图论/防撞/硬件 ERC-Plus 一键复检**：
  ```powershell
  python scripts/export_sch_snapshot.py <工程.eprj2|.eprj3> --output tmp/sch_snapshot.json
  python scripts/check_sch_graph.py tmp/sch_snapshot.json --strict-layout
  ```
  自动利用 V4.1.140/4.1.148 `sch_SourcePin.getGeometry` 提取引脚 `side` 出线方向与旋转镜像后 `body_bbox`，离线核验 6 大图论断言、文字压导线、导线穿器件本体、同连通岛重复标签及 `BOOT0/I2C/LSE/USBLC6` 硬件选型静态规则。
- **原理图整页截图多模态视觉终检（进入 PCB 前的硬门槛）**：导出 `2000~2200 px` 宽原理图 PNG 并由 Agent 亲自目检（详见 `schematic-rules.md` §5），确认主题自适应实线网格分区与底部居中大标题完整、关键电路配有就近注释、同区核心回路已实线直连、电源/地全部使用标准图形符号、无任何阻容参数文字压导线或图元出框。

## 4. 空白 PCB 初始化（2/4 层自适应）与从原理图同步到 PCB

```js
// 1) 按冻结的层数 targetLayers (2 或 4) 初始化铜层（保持正片 'SIGNAL'，勿改负片）
if (targetLayers === 4) {
  await eda.pcb_Layer.setTheNumberOfCopperLayers(4);
  await eda.pcb_Layer.modifyLayer(15, { name: "Inner1_GND" });
  await eda.pcb_Layer.modifyLayer(16, { name: "Inner2_PWR" });
} else {
  await eda.pcb_Layer.setTheNumberOfCopperLayers(2);
}
// 2) 绘制圆角板框 (layer = 11 必须用 Polyline，板内 Y 坐标范围为 [-H, 0]!)
const existingOutline = (await eda.pcb_PrimitivePolyline.getAll()).filter(p => p.layer === 11);
if (existingOutline.length === 0) {
  const outline = eda.pcb_MathPolygon.createPolygon(["R", 0, 0, widthMil, heightMil, 0, cornerRadiusMil]);
  await eda.pcb_PrimitivePolyline.create("", 11, outline, 8, false);
}

// 3) 版本兼容导入原理图变更：
//    第一个参数是原理图 UUID，不是 PCB UUID；同 Board 关联原理图可省略。
//    V4.1.148+ 只接受 uuid；V4.1.140 及更早必须用第二个参数 force=true。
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
await (editorVersionAtLeast('4.1.148')
  ? eda.pcb_Document.importChanges()
  : eda.pcb_Document.importChanges(undefined, true));
await eda.pcb_Document.save();
```

- 布局 `modify` 并 `save()` 后，**必须重新调用 `pcb_PrimitivePad.getAll()` 回读真实世界焊盘坐标**供布线器使用（禁止手算背面镜像偏移；注意修正 `ELLIPSE` 通孔 `pad.pad[1] === 1.7` 枚举假宽度，详见 `pcb-rules.md` §1）。

### 4.1 多方案布局、同条件试布与选版（可选，借鉴 CuMind）

> 本节借鉴 CuMind 的“多候选布局 → 同条件试布 → 统一评估 → 用户选版”思路，不引入其代码、模型权重或运行依赖。仅在整板布局、整板重构或存在明显布局取舍时启用；局部修线、单器件移动可直接按当前布局继续。

1. **固定优先级**：电气正确性 > 电路性能 > 布局合理性 > 布线效率 > 整齐度。低优先级收益不能抵消高优先级缺陷；任何候选都不得突破本 skill 的安全间距、载流、参考面和隔离规则。
2. **建立基线**：先备份 `.eprj2` 文件或 `.eprj3` 工程目录，记录文件指纹、PCB 名称/ID、器件、引脚网络、板框、层叠、规则、禁布区和固定件；固定件的位置、角度、面别、锁定状态以及受保护走线/铜形保持不变。
3. **生成候选**：从同一基线复制 2~4 份独立副本（整板重构默认 4 份，小型板可减为 2~3 份并说明原因）。候选至少体现以下差异：
   - A 关键链路优先：按接口、收发器和主控引脚方向缩短端到端连接；
   - B 通道优先：调整功能块相对位置或朝向，减少交叉、预留扇出和跨区通道；
   - C 电源与回流优先：围绕电源入口、转换器和主要负载组织供电、回流与散热；
   - D 空间与装配优先：优化正反面分配、模块分组、出线方向、可焊性和可达性。
   仅挪阻容、换布线顺序或随机打散不算新布局；无法形成有效候选时列出阻挡条件和可放宽项，不擅自解锁。
4. **逐块摆位与试布（以 `Anchor-Satellite` 模块簇为最小移动单元）**：直接继承原理图功能分区，先在每个模块内部围绕核心锚点芯片（`Anchor`）把卫星阻容（`Satellite`）按 `0°/90°` 对齐紧贴引脚预组装好（接口模块保持“连接器→TVS→滤波/串阻→收发器”贴边一字链），再按三档密度将模块房间摆入板框并留出模块间走廊（移动候选方案时整块平移/旋转或做 L 型柔性咬合，严禁把卫星阻容拆散乱塞到其他模块空隙）；去耦电容按“电源脚 → 电容 → 地”的完整路径检查。每个模块收尾时，在副本中试走内部网络和跨模块出入口，检查裸焊盘、过孔和邻网；清掉试线后再调整。
5. **同条件整板试布**：各候选使用同一套规则、离线规划器、资源预算和补布机会；记录每轮结果，保留最佳真实副本及各轮平均表现，禁止拼接不同轮次的最优指标。试布线只存在于临时副本，不能写入正式工程。
6. **统一评估**：先看硬门槛和实际铜形，再看候选差异。可选的只读评分器（如本机已安装 CuMind）只能作为辅助证据，不能替代 `scripts/check_pcb_geom.py`、EDA 原生 DRC、飞线检查和分层图目检；缺失证据标为未知，不用估值填表。
7. **交用户选版**：提供候选差异、最佳/平均接通率、未连分支、关键链路、过孔、主要风险和推荐方案；推荐不等于确认。用户选定 A/B/C/D 或组合/修改意见后，若组合或改摆位需重新试布并再次确认。
8. **选版后再正式布线**：记录选中方案和文件指纹，使用选中布局的干净副本开始；若正式工程被并行修改，停止并重新确认。

## 5. 批量注入的标准结构

```
Python 生成脚本：
  读取 verified_plan.json → 渲染 "const plan = {...};" 到 tmp/apply_xxx.js 顶部
  再拼接通用注入逻辑 → 用 lceda-pro invoke --session <sid> --code-file tmp/apply_xxx.js --timeout 180000
```

- 不要用 `--args` 传几十 KB JSON（Windows 命令行长度限制）；不要把复杂 Python 内联在 `python -c "..."`。
- JS 注入脚本应幂等：先清空同类旧图元（保留板框 `layer===11` 与固定连接器），再按计划批量创建，最后 `rebuildAllCopperRegions()` + `save()`。
- 每批写入后 `getAll()` 回读校验，分块保存。

## 6. 每次重启后的显示恢复

```js
await eda.pcb_Layer.setInactiveLayerDisplayMode(0);
await eda.pcb_Layer.setInactiveLayerTransparency(0);
await eda.pcb_Layer.selectLayer(1);
await eda.pcb_Document.zoomToBoardOutline();   // 在 pcb_Document 上，不是 dmt_EditorControl
```

## 7. DRC 与几何终检（匹配 2 层 / 4 层工艺规则）

```js
const targetLayers = 4; // 按实际板卡填 2 或 4
const cfgs = await eda.pcb_Drc.getAllRuleConfigurations();
// 4 层板选 Multiple Layers Board (6/6mil, 过孔外径/孔径 24/12mil)；2 层板选 Two Layers / 2 Layers / Double 双层规则
const targetCfg = targetLayers === 4
  ? cfgs.find(c => /Multiple Layers/i.test(c.name))
  : cfgs.find(c => /2\s*Layers|Two\s*Layers|Single.*Double|Double/i.test(c.name));
if (!targetCfg) throw new Error(`未找到 ${targetLayers} 层板 DRC 规则配置，中止 DRC 避免误用默认规则`);
await eda.pcb_Drc.overwriteCurrentRuleConfiguration(targetCfg.config); // 传内层 .config
const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });   // drc.totalCount === 0
const rat = await eda.pcb_Document.getRatlines({ limit: 500 });         // rat.total === 0
```

- 规则不持久化，每次重启会话跑 DRC 前都要重设。可直接用 `scripts/check_pcb_drc_ratlines.js` 一次性输出规则名、DRC 分类计数和飞线明细；该脚本会切换文档，用户正在编辑时改用独立会话。
- `checkDetailed({ includeGroups: true }).violations` 每项包含 `ruleName`、`errorType`、`obj1/obj2`（图元 ID）、`obj1Type/obj2Type`、`position`，可按 `ruleName + errorType` 分组统计（常见分组：`copperThickness1oz` 安全间距、`otherClearance` 器件间距、`Common` 未连接）；`getRatlines({ limit: 500 })` 返回 `{ items, total }`，`items` 可按 `net` 统计飞线网络。离线布线 0 error 不等于 EDA DRC 0，必须写入后在独立 `invoke` 复检。
- 几何与离线校验分工：规划/重布预检运行 `python scripts/check_pcb_geom.py tmp/pcb_snapshot.json --via-smd-min 8.0 --clearance 6.5`（留 `0.5 mil` 网格余量）；阶段 7 终检运行 `python scripts/check_pcb_geom.py tmp/pcb_snapshot.json --via-smd-min 8.0 --clearance 6.0`（对齐嘉立创 `0.152 mm ≈ 5.984 mil` 基线，严查原生 DRC 不报的直角/锐角/同网盘中孔/孔径/环宽/内层 `20H`）；`python scripts/pcb_offline_drc.py tmp/pcb_snapshot.json --clusters --json tmp/offline_drc.json` 用于快速违例分簇；原理图前置运行 `python scripts/check_sch_graph.py tmp/sch_plan.json`；Gerber 死铜运行 `python scripts/check_gerber_g36.py manufacture/Gerber.zip --meta tmp/board_meta.json --min-vias 2`（凡已执行泪滴统一追加 `--expect-teardrops`）。
- 泪滴策略（**原生 API 优先，脚本作无 API 版本兜底**）：若未来客户端升级开放了官方原生泪滴生成 API（可用 `probe_eda_api.js` 核查），直接调用原生 API 并停用脚本；当前无原生 API 版本下使用 `python scripts/add_teardrops.py plan tmp/pcb_snapshot.json -o tmp/teardrop_plan.json` 与 `python scripts/add_teardrops.py apply tmp/teardrop_plan.json --session <sessionId> --project <绝对路径.eprj2|.eprj3>`（写前自动备份、原地写入与 DRC 复检回滚），详见 `pcb-rules.md` §6。

### 7.1 从 `.eprj2` / `.eprj3` 导出 PCB 快照与布局评分

- `.eprj2` 的 `history_data` 不是可直接读取的设计 JSON；`.eprj3` 的源文件是记录流，但完整 PCB 几何仍以 JLCEDA API 只读导出为准，禁止直接写 SQLite 或绕过 EDA API 改工程。
- 用户未在编辑关键页面时可复用现有会话；若用户正在编辑，省略 `--session` 使用独立 headless 会话，避免切换用户页面：

```powershell
python scripts/export_pcb_snapshot.py Project/<工程>.eprj2 --session <sessionId> --output tmp/pcb_snapshot.json
python scripts/export_pcb_snapshot.py Project/<工程>.eprj3 --output tmp/pcb_snapshot.json
python scripts/check_pcb_geom.py tmp/pcb_snapshot.json --via-smd-min 8.0 --clearance 6.0
python scripts/score_pcb_layout.py tmp/pcb_snapshot.json --json
```

- 省略 `--session` 时脚本以 headless 方式打开 `.eprj2` / `.eprj3` 并自动关闭；脚本会重试等待工程树就绪。若当前客户端未启动或文档未就绪，先打开 JLCEDA Pro 重试，或改用 `--visible`。
- `.eprj3` 可传工程目录（自动定位其中唯一的 `.eprj3` 索引）或索引文件本身；目录内有多个索引时必须显式指定索引文件。
- 无 EDA 会话时，仅对 `.eprj3` 可用 `python scripts/parse_eprj3_board.py Project/<工程>.eprj3 --output tmp/pcb_snapshot_offline.json` 解析 `.epcb2` 记录流；输出带 `fidelity.authoritative=false`，只作只读诊断/advisory 预检，不能替代 API 快照或正式投板放行。`.eprj2` 不支持几何离线解析。
- 多 PCB 工程用 `--board <名称或UUID>` 指定目标；快照只写入 `tmp/`，不写回工程。
- `score_pcb_layout.py` 是启发式参考分，会纳入 `check_pcb_geom.py` 的几何错误；它不是 CuMind V11 模型分，不能替代原生 DRC、飞线和人工分层图检查。
- 局部修线/整网重布闭环（普通低速 GPIO 默认走外层 `1,2` + 免费标准过孔 `12:24`，详见 `pcb-drc-cleanup-playbook.md` §3–§5）：
  ```powershell
  python scripts/pcb_multilayer_router.py tmp/pcb_snapshot.json --mode net --nets "PA8:8:1,2:12:24" --out tmp/route_plan.json
  python scripts/pcb_edit_apply.py tmp/pcb_snapshot.json tmp/route_plan.json --out-snapshot tmp/updated_snapshot.json --out-js tmp/push_edits.js
  python scripts/invoke_save.py <sessionId> tmp/push_edits.js tmp/push_out.json
  ```
  `pcb_edit_apply.py` 会自动读取 plan 的 `replace_nets` 先删旧线/旧过孔，内置删除等待与回读确认；手动 edits 可用 `--replace-nets NET1,NET2`。

## 8. 截图与导出

- **PCB 截图**：

```js
const actualTab = await eda.dmt_EditorControl.openDocument(pcbUuid);
const blob = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(actualTab);
// 转 base64 回传写盘
```

  分视图：`setLayerVisible/setLayerInvisible` 控制顶层 `[1,3,5,11,12]`、底层 `[2,4,6,11,12]`、内电层 `[16,11,12]`；严禁 `pcb.getPngFile`。

- **原理图截图**：`eda.sch_ManufactureData.getPngFile({ resolution: { width: 2000~2200 } })`，配 `--timeout 120000`；宽 2800 易超时或坏图。先征得用户同意，用户编辑时不要导出。
- **制造文件导出**：不要 `sys_FileSystem.saveFile`（弹原生保存框阻塞）。在 JS 中对 `getGerberFile / getBomFile / getPickAndPlaceFile` 返回的 `File` 调 `await file.arrayBuffer()` 转 Base64 回传，由 Python 直接写入 `manufacture/`。已封装为 `scripts/export_manufacture.py`：默认独立 headless `HALF_OFFLINE` 会话，输出 `Gerber.zip` / `BOM.csv` / `CPL.csv` 与含 SHA-256 的 `manufacture_manifest.json`。
- 嘉立创导出的 `BOM.csv` / `CPL.csv` 是 **UTF-16LE + 制表符 `\t`** 编码；读取需按此解码。PCB 内部坐标单位 mil（`1 unit = 0.0254 mm`），`layer 1/2` 对应 CPL 的 `T/B`。

## 9. 会话与 CLI 常见问题

| 现象 | 原因 | 处理 |
| :--- | :--- | :--- |
| `SESSION_NOT_FOUND` / `DOCUMENT_NOT_ACTIVE` | 重启后 session 变化或标签页未激活 | 重新 `open --path` 取返回的 `value.sessionId`（或 `session list` 校验）；操作前 `openDocument(uuid)` + `activateDocument(tab)`，原理图配 `waitForAllDocsConsistent` |
| `MODE_SWITCH_LOCKED` | V4.1.140+ 只允许切换 CLI 打开的会话，用户 GUI 窗口被锁定 | 不要切用户窗口；用 `open --path ... --mode half_offline` 新建 CLI 会话，并用 `mode query --session <id>` 复核 |
| 对已打开页面调 `waitForDocumentReady` 卡 30s | 已就绪页不再触发 ready 事件 | 直接 `openDocument` + `activateDocument` |
| `zoomToBoardOutline is not a function` | 挂错对象 | 用 `eda.pcb_Document.zoomToBoardOutline()`；原理图全图居中用 `dmt_EditorControl.zoomToAllPrimitives(tab)` |
| 半离线保存后重启丢内容 | 只调了 `waitForAllDocsConsistent` 未 `save()`，或 `save()` 未落盘 | 显式 `save()` + `os.stat` 核对磁盘 `.eprj2` 或 `.eprj3` 源文件 |
| 刚 `save()` 后网表/DRC 异常 | 编译缓存未刷新 | 下一次独立 `invoke` 复检 |
| `sch_SourcePrimitive*` 挂起超时 | 半离线桥接无响应 | 改用 `sch_Primitive*` |
