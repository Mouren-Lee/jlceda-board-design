# Case · AT32F407RCT7 最小系统核心板（合成 4 层回归案例）

> **性质说明**：本案例是 `tests/fixtures/build_synthetic_fixtures.py` 生成的确定性快照，不是实际投板工程。它用于验证 4 层板从 snapshot（只读快照）到审板报告的离线链路，不包含 Gerber、BOM/CPL、原生 DRC 或实物测试证据。

## 设计意图

- 板框 `35 × 60 mm`，4 层：`L1/L2` 为信号层，`L15/L16` 为内电层铺铜。
- `L15/L16` 覆铜相对板框内缩约 `0.80 mm`，用于验证 `GEO-09-POUR-20H` 的 20H 检查。
- 13 个网络、12 个器件，覆盖基础走线、过孔、铺铜和器件焊盘，用于验证几何门禁、离线 DRC、布局评分与 advisory（提示级规则）输出。
- 夹具有意保留 1 条长 45° 斜线和 26 个悬空线头候选，用于验证“硬门禁通过、提示项要求人工复核”的状态语义。

## 文件

- `input/pcb_snapshot.json`：案例输入快照（12 器件 / 35 焊盘 / 14 走线 / 4 过孔 / 13 网络）。
- `expected/summary.json`：确定性期望结果（硬门禁、几何、离线 DRC、布局评分、advisory 指标与关键规则）。
- `SHA256SUMS`：输入与期望结果的 SHA-256 指纹。
- `verify.py`：复跑校验脚本。

## 复跑

在仓库根目录执行：

```powershell
python cases/at32f407rct7_minsys/verify.py
python scripts/pcb_review.py `
  cases/at32f407rct7_minsys/input/pcb_snapshot.json `
  --output-json tmp/case_at32_review.json `
  --output-html tmp/case_at32_review.html
```

预期结果：

- `verify.py` 输出 `PASS case_at32f407rct7_minsys: ...`。
- 审板报告：`hard_gate_status=pass`、`delivery_status=review_required`。
- 关键规则：`GEO-09-POUR-20H=pass`、`ROUTE-ADV-02-LONG-DIAGONAL=fail(1)`、`ROUTE-ADV-04-DANGLING-STUB=fail(26)`、`ROUTE-ADV-07-PAD-EXIT=pass(0)`、`ROUTE-ADV-08-RETURN-VIA=pass(0)`。

## 边界

- 由于没有 Gerber、原生 DRC 和制造文件，`DRC-01-NATIVE` / `RAT-01-NATIVE` / `GER-*` 保持 `not_applicable`，不能据此宣称可投板。
- 本案例是确定性合成夹具；真实工程案例应在脱敏并确认许可后另建，不能把本快照当作真实板卡验收证据。
