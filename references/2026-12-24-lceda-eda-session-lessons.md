# 2026-12-24 嘉立创 EDA 会话与 PCB 生成问题记录

> 适用场景：在 Windows 上通过 `lceda-pro.exe` CLI 操作半离线 `.eprj2` 工程，完成四层 PCB 初始化、导入、布局、离线布线与 DRC 校验。

## 0. 工作方式约定

- 写入前先复制 `.eprj2` 到 `backup/<project>_before_<step>.eprj2`。
- **备份后直接修改原工程**，不要默认创建 `_work` 工作副本；只有用户明确要求保留原工程不动时才使用副本。
- 每次写入后显式 `save()`，并核对磁盘 `.eprj2` 的 `mtime` / `size`。
- 离线布线脚本 0 错误不等于 EDA DRC 0；必须写入 PCB 后重新跑 `pcb_Drc.checkDetailed()` 和 `getRatlines()`。

## 1. EDA 反复打开、进程退出与会话丢失

### 现象

- 用 `exec_command` 直接执行 `lceda-pro.exe open --path ...` 后，进程退出或日志出现 `EPIPE`。
- 使用 `Start-Process -WindowStyle Hidden` 启动时，窗口存在但 `session list` 为空，CLI 命令空间未加载。
- `invoke` 超时后，旧 session 可能仍占用渲染进程，后续命令无响应。
- `session list` 为空时，`open --path` 返回的 `sessionId` 仍可能可用。

### 已验证解决办法

使用一个常驻控制台启动 EDA，再通过 CLI 绑定工程：

```powershell
Get-Process -Name 'lceda-pro' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Process -FilePath 'C:\Windows\System32\cmd.exe' `
  -ArgumentList @('/k', '"D:\CodeAPP\LCEDA\lceda-pro\lceda-pro.exe"')
Start-Sleep -Seconds 12

& 'D:\CodeAPP\LCEDA\lceda-pro\lceda-pro.exe' open --path `
  'D:\path\to\project.eprj2'
Start-Sleep -Seconds 8
& 'D:\CodeAPP\LCEDA\lceda-pro\lceda-pro.exe' session list
```

要点：

- 使用 `cmd /k` 保持控制台不退出，避免标准输出管道断开导致 `EPIPE`。
- `open --path` 的返回值里直接取 `value.sessionId`；不要假设 `session list` 一定立即有内容。
- 若 EDA 已卡死或 `invoke` 超时后状态不明，先杀掉全部 `lceda-pro` 进程，再按上述方式重启。
- 尽量使用绝对路径；工程路径不要依赖当前工作目录。

### 文档切换

- 操作原理图前：`openDocument(原理图页 UUID)`，必要时 `waitForAllDocsConsistent`。
- 操作 PCB 前：`openDocument(PCB UUID)` + `activateDocument(tabId)`。
- `eda.pcb_Document.waitForAllDocsConsistent` 不存在；该方法只用于原理图文档。PCB 写入后使用短暂等待 + `save()` + 文件时间戳核验。

## 2. 常用 API 与踩坑

### 2.1 获取系统库 Footprint 几何

`eda.lib_Footprint.getGeometry(uuid, 'project')` 对系统库封装会返回 `null`。必须传系统库 UUID：

```js
const lib = '0819f05c4eef4c71ace90d822a990e87';
const geo = await eda.lib_Footprint.getGeometry(footprintUuid, lib);
```

也可以用 `eda.lib_Footprint.get(uuid)` 先读出 `libraryUuid`。

### 2.2 写入走线、过孔与清理

```js
await eda.pcb_PrimitiveVia.create(net, x, y, hole, dia);
await eda.pcb_PrimitiveLine.create(net, layer, sx, sy, ex, ey, width, false);
```

- 写之前用 `pcb_Document.clearRouting()` 清理旧走线/过孔。
- `clearRouting()` 不保证清理铺铜、区域、填充和所有 Polyline；需要分别遍历删除。
- 保留 `layer === 11` 的板框 Polyline，不要误删。
- 写完后 `pcb_PrimitivePour.rebuildAllCopperRegions()`，再 `save()`。

### 2.3 DRC 规则与统计

- 重启后 DRC 规则可能回到双层规则；每次校验前重新执行：

```js
const cfgs = await eda.pcb_Drc.getAllRuleConfigurations();
const multi = cfgs.find(c => /Multiple Layers/i.test(c.name));
await eda.pcb_Drc.overwriteCurrentRuleConfiguration(multi.config);
```

- `getRatlines({ limit: 500 })` 返回 `{ items, total }`，要读 `.items`。
- `checkDetailed({ includeGroups: true })` 的 `violations` 可按 `ruleName + errorType` 分组统计。
- 常见分组：`copperThickness1oz`（安全间距）、`otherClearance`（器件间距）、`Common`（未连接）。
- 离线布线的“0 errors”只代表布线器自身约束通过，不代表 EDA DRC 通过。

### 2.4 底部器件镜像

- 底层器件落位后必须 `save()` 并重新读取 `pcb_PrimitivePad.getAll()`。
- 不要手算底层焊盘坐标；底部镜像、旋转和丝印方向都可能与顶层不同。
- 通孔焊盘唯一判据是 `pad.layer === 12`；不要用 `bool(pad.hole)` 判断。

## 3. 本次四层板生成中的布局/布线问题

### 3.1 1×20P 排针决定最小高度

- 2.54 mm 间距的 1×20P 排针本体长度约 `51.55 mm`。
- 板高至少约 `53 mm`，否则排针无法留出合理板边余量。

### 3.2 板宽不能只看器件占位

- 43 个器件、40 路 GPIO、Type-C、LDO、双晶振、排针和阻容同时存在时，`25 mm` 宽度下 U1 两侧没有足够空间放扇出过孔。
- `27 mm` 宽度可在 U1 两侧各留约 `80 mil` 的过孔/扇出区，是本次更可制造的折中。
- 板框最小化的前提是：DRC 0、飞线 0、过孔可放、器件可焊；不能只追求外形尺寸。

### 3.3 四层叠层与内层使用

- L15 保留完整 GND。
- L16 可以放少量 GPIO 扇出信号，但会切开电源铺铜；若使用 L16 走信号，需要在剩余区域铺 +3V3，并在验收时检查电源连通和铜皮孤岛。
- 优先把长距离、低优先级 GPIO 放到 L16，关键 USB、晶振、复位、电源留在表层。

### 3.4 确定性总线与 A*

- 侧边 GPIO 总线使用固定通道（约 16 mil 间距）比完全依赖 A* 更稳定，尤其适合 1×20P 排针的扇出。
- 总线通道应贴近排针，给 U1 侧留出过孔区。
- 顶层总线可直接从 U1 顶层 SMD 焊盘出线；底层总线必须通过合法过孔连接，不能直接在底层从顶层焊盘坐标起线。
- 不要在 H1 总线走廊内放 LED、按键等器件；D2/D3 等器件应避开 `x=701..765` 这类通道区域。
- 底层电容不要放在 U1 扇出过孔正下方；否则会阻塞过孔或引入间距错误。

### 3.5 网格与间距

- `5 mil` 网格 + `6.5 mil` 名义间距，因网格量化和对角切角，实际 DRC 仍可能出现 0~4 mil 的间距违规。
- `3 mil` 网格更准确但 A* 明显变慢，且更容易因过孔/焊盘障碍而失败。
- 更稳妥的做法是：先用 `5 mil` 网格完成拓扑布线，再用 EDA DRC 找出真实违规，针对违规段局部重布或增大网格精度。
- 布局阶段必须用 `fullBBox` 检查器件间距，不能只看焊盘；本次 `C5/C6` 的 `otherClearance` 就是器件外框间距不足。

## 4. 验收清单

写入 PCB 后至少检查：

1. `pcb_PrimitiveComponent.getAll().length` 与原理图器件数一致。
2. 所有网络 `getRatlines({ limit: 500 }).total === 0`。
3. 4 层 DRC 规则下 `checkDetailed().totalCount === 0`。
4. 逐类统计 `violations`，确认 `copperThickness1oz`、`otherClearance`、`Common` 均为 0。
5. 检查板框层 `layer === 11` 只有 1 个闭合板框。
6. 检查铺铜数量、孤岛和缝合过孔；4 层板至少保证 L15 完整 GND。
7. 只有 DRC 0 + 飞线 0 后，才导出 Gerber/BOM/CPL 并声明可投板。

## 5. 本次会话结论

- 已生成一版 `27 × 53 mm` 四层板草稿，包含 43 器件、435 段走线、85 颗过孔、4 块铺铜。
- 该草稿仍有 23 条飞线和 148 项 DRC，不能作为投板文件。
- 下次应直接备份后修改原工程，并在布局阶段优先保证 U1 两侧扇出区和过孔空间，避免再次在 25 mm 宽度下反复重布。
