# 伴生 Skill 接入设计

## 目标

`jlceda-board-design` 继续作为中低速嵌入式硬件的**领域工作流与审查层**；官方 Skill 作为可选的**基础能力层**。两者不互相替代，也不把官方 Skill 变成硬依赖。

## 分层架构

| 层级 | Skill | 职责 |
| :--- | :--- | :--- |
| 领域层 | `jlceda-board-design` | 需求冻结、原理图/PCB 设计规则、HALF_OFFLINE 安全流程、候选布局比较、几何检查、Gerber 检查、投板门禁 |
| CLI 基础层 | `easyeda-cli-skill` | 客户端检测、版本感知的命令发现、会话生命周期、安全打开/关闭、常规导出 |
| 格式基础层 | `easyeda-format-skill` | `.eprj3`、`.esch2`、`.epcb2` 等格式的类型查询、源文件生成和 JSON Schema 校验 |
| API 参考 / 扩展开发层 | `easyeda-api-skill` | 结构化 API 参考、扩展开发文档；v2.x 不再包含旧 WebSocket Bridge，实时 MCP/HTTP 可直接使用客户端原生 `lceda-pro --mcp stdio\|http` 或官方 `run-api-gateway` 扩展 |
| 扩展开发层 | `extension-dev-skill` | `pro-api-sdk`、`.eext` 扩展构建与调试 |

CuMind 不在默认依赖链中；它只在存在受支持格式（如 `.epro2`、`.epcb2`、`.eprj3`）时作为可选外部评分器。

## 能力与回退

| 需要做 | 优先使用 | 不可用时回退 |
| :--- | :--- | :--- |
| 检测客户端路径和版本 | `easyeda-cli-skill` | `LCEDA_PRO` → PATH → 默认安装路径 |
| 打开工程和管理会话 | `easyeda-cli-skill` | `lceda-pro open` / `session` |
| 查询 API 和调用 JS | `lceda-pro doc api` / `invoke` | `easyeda-api-skill` API 参考；实时 MCP/HTTP 操作使用官方 `run-api-gateway` 扩展 |
| `.eprj3` 源文件生成前校验 | `easyeda-format-skill` | `lceda-pro format validate` + 本仓库检查器 |
| `.eprj2` 结构审计 | `scripts/check_eprj2.py` | 无（只读 SQLite 审计） |
| `.eprj3` 结构审计 | `scripts/check_eprj3.py` | `lceda-pro format validate` + 源文件只读检查 |
| `.eprj2` / `.eprj3` PCB 几何导出 | `scripts/export_pcb_snapshot.py` | 无；必须通过 EDA API 读取 |
| PCB 几何和布局审查 | 本仓库 `check_pcb_geom.py` / `score_pcb_layout.py` | 原生 DRC + 人工分层图 |
| 插件/扩展开发 | `extension-dev-skill` | 不适用 |

## 接入原则

1. **领域层决定“做什么”**：硬件规则、安全门禁和交付标准由本仓库定义，官方 Skill 提供工具能力。
2. **CLI / 原生 MCP 是共同执行通道**：默认通过 `lceda-pro` CLI（或客户端原生 `lceda-pro --mcp stdio\|http`）与 EDA 交互；扩展侧实时 HTTP 网关亦可使用官方 `run-api-gateway` 扩展，不在本仓库另建私有桥接服务。
   - **与 `easyeda-cli` 的 `SCH_Source*` 协同规则**：在 V4.1.140/4.1.148 中必须先等待 `eda.dmt_Project.waitForReady()` 返回 `true`，随后调用 `sch_SourcePin.getGeometry` / `sch_SourceDocument.waitForPersistReady` 等只读或持久化屏障接口可在数十毫秒内稳定返回；画布图元批量创建继续推荐本仓库充分验证的 `sch_Primitive*`（若使用 `sch_Source*` 写入，必须按 `easyeda-cli` 要求等待 `waitForPersistReady` 与 `waitForAllDocsConsistent`）。
3. **格式层提前拦截错误**：生成 `.eprj3`/`.esch2`/`.epcb2` 时，优先用官方格式 Skill 或 `format validate` 在打开 EDA 前校验。
4. **不复制官方 Skill**：以伴生 Skill 或外部工具方式使用，避免同步维护和许可证风险；安装、版本和许可证以各自仓库为准。
5. **不绕过 EDA API 写工程**：`.eprj2` 的 `history_data` 不是公开几何接口；`.eprj3` 源文件虽为记录流，但编辑器打开时会双向同步。结构审计只读；正式几何快照、工程修改和验收仍必须通过 EDA API，`scripts/parse_eprj3_board.py` 的记录流解析只作无 EDA 会话的 advisory 诊断，不替代 API 快照或正式放行。
6. **可降级运行**：任何官方 Skill 不可用时，当前 Skill 的规则、脚本和人工检查仍可独立工作。
7. **结果可追溯**：使用伴生 Skill 时，在报告中注明来源、版本或校验方式；未执行的项目标记“未验证”。
8. **客户端优先**：官方 Skill 可能滞后于客户端版本；发生冲突时，以当前安装客户端的 `--help`、`doc api` 和 `doc format` 输出为准。V4.1.140+ 的 headless 默认和会话级 `mode` 尚未写入固定版 `easyeda-cli-skill`，本仓库的 `references/workflow-sop.md` 与 `references/api-pitfalls.md` 已按 V4.1.148 更新，并保留 V4.1.140 / V4.1.128 兼容分支。

## 推荐接入顺序

1. 先接入 `easyeda-cli-skill`，统一客户端检测、会话和导出。
2. 再接入 `easyeda-format-skill`，用于 `.eprj3` 生成和格式预检。
3. 需要查 API、写扩展或做扩展开发时，再接 `easyeda-api-skill`；需要实时 MCP/HTTP 操作时，再安装官方 `run-api-gateway` 扩展。
4. 只有开发 EDA 插件/扩展时，才接 `extension-dev-skill`。

## 显式安装脚本

`scripts/install_companions.py` 默认只打印安装计划，不下载、不写入；只有显式传入 `--yes` 才执行。默认只安装推荐的两个 Skill，并固定到脚本内的 Git 提交：

```powershell
python scripts/install_companions.py                         # 预览默认目标目录
python scripts/install_companions.py --all-targets           # 预览所有已检测到的 Agent 技能目录
python scripts/install_companions.py --yes                   # 安装 easyeda-cli + easyeda-format
python scripts/install_companions.py --all-targets --yes     # 同步安装至所有已检测 Agent 目录（如 CODEX_HOME + ~/.agents/skills）
python scripts/install_companions.py --yes --with-api        # 额外安装 easyeda-api
python scripts/install_companions.py --yes --all             # 安装四个官方 Skill
python scripts/install_companions.py --target <skills-dir> --yes
```

- 目标目录按 `CODEX_HOME/skills`、`~/.codex/skills`、`~/.agents/skills`、`~/.claude/skills` 的顺序自动选择。
- 已存在的目录默认跳过；只有显式传入 `--force` 才替换。
- `--install-node-deps` 才在 `easyeda-format` 目录执行 `npm install`；默认不自动安装 Node 依赖。`easyeda-api` v2.x 不包含桥接服务，也不需要 Node 依赖。
- 脚本不会安装 CuMind，也不会下载模型权重。

## 版本边界

- 当前实测基线：嘉立创 EDA 专业版 `V4.1.148`，`HALF_OFFLINE`；兼容基线为 `V4.1.140` 与 `V4.1.128`。
- `easyeda-cli-skill` 推荐客户端 `V4.1.118+`；当前基线满足。其固定提交 `0bbcd31` 仍是上游 `HEAD`，但内容尚未覆盖 V4.1.140+ 的 `open` 默认 headless、`open --mode`、会话级 `mode query/switch` 和 `extension` 命令，实际使用以客户端 `--help` 与本仓库 SOP 为准。
- `easyeda-format-skill` 已固定到 `v2026-12-24`（`c0ffeb4`），同步了 2026-12-24 格式资料（id 校验放宽、字段可空化、8 位颜色等），仓库协议改为 Apache-2.0；V4.1.140 与 V4.1.128 的 `format-types.schema` 相同，V4.1.148 的 `0.3.117` 格式 schema 进一步放宽了 8 位颜色、可空字段和命名颜色等约束，写盘前仍以客户端 `format validate` 为准。
- `easyeda-api-skill` 已固定到 `v2.0.1`（`9c1ae6a`）：v2.x 面向扩展开发者，不再包含旧 WebSocket Bridge；实时操作使用官方 `run-api-gateway` 扩展。上游 `v2.0.3` 已发布，但其 API 文档与 `v2.0.1` 相同，尚未反映 V4.1.148 的 `0.3.117` schema；版本差异以本仓库 `references/api-pitfalls.md` 和客户端 `doc api` 为准。
- `extension-dev-skill` 固定提交 `d9148cba` 与上游 `HEAD` 一致。
- `.eprj2` 由 `check_eprj2.py` 只读审计，PCB 几何由 `export_pcb_snapshot.py` 通过 API 导出。
- `.eprj3` 由 `check_eprj3.py` 只读审计索引、引用和源文件记录流；`export_pcb_snapshot.py` 同样支持 `.eprj3`，源文件可用 `lceda-pro format validate` 复核。

## 不在本设计范围内

- 不在本仓库复制官方 Skill 源码、格式文档或模型权重。
- 不把 CuMind V11 作为必需依赖。
- 不绕过 EDA API 直接修改 `.eprj2` SQLite 或 `.eprj3` 工程源文件。
- 不把模型评分或单一工具结果当作最终投板结论。
