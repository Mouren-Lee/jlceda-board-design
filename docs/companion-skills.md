# 伴生 Skill 接入设计

## 目标

`jlceda-board-design` 继续作为中低速嵌入式硬件的**领域工作流与审查层**；官方 Skill 作为可选的**基础能力层**。两者不互相替代，也不把官方 Skill 变成硬依赖。

## 分层架构

| 层级 | Skill | 职责 |
| :--- | :--- | :--- |
| 领域层 | `jlceda-board-design` | 需求冻结、原理图/PCB 设计规则、HALF_OFFLINE 安全流程、候选布局比较、几何检查、Gerber 检查、投板门禁 |
| CLI 基础层 | `easyeda-cli-skill` | 客户端检测、版本感知的命令发现、会话生命周期、安全打开/关闭、常规导出 |
| 格式基础层 | `easyeda-format-skill` | `.eprj3`、`.esch2`、`.epcb2` 等格式的类型查询、源文件生成和 JSON Schema 校验 |
| API 调试层 | `easyeda-api-skill` | 结构化 API 查询、WebSocket Bridge、在线调试 |
| 扩展开发层 | `extension-dev-skill` | `pro-api-sdk`、`.eext` 扩展构建与调试 |

CuMind 不在默认依赖链中；它只在存在受支持格式（如 `.epro2`、`.epcb2`、`.eprj3`）时作为可选外部评分器。

## 能力与回退

| 需要做 | 优先使用 | 不可用时回退 |
| :--- | :--- | :--- |
| 检测客户端路径和版本 | `easyeda-cli-skill` | `LCEDA_PRO` → PATH → 默认安装路径 |
| 打开工程和管理会话 | `easyeda-cli-skill` | `lceda-pro open` / `session` |
| 查询 API 和调用 JS | `lceda-pro doc api` / `invoke` | `easyeda-api-skill` Bridge（调试场景） |
| `.eprj3` 源文件生成前校验 | `easyeda-format-skill` | `lceda-pro format validate` + 本仓库检查器 |
| `.eprj2` 结构审计 | `scripts/check_eprj2.py` | 无（只读 SQLite 审计） |
| `.eprj2` PCB 几何导出 | `scripts/export_pcb_snapshot.py` | 无；必须通过 EDA API 读取 |
| PCB 几何和布局审查 | 本仓库 `check_pcb_geom.py` / `score_pcb_layout.py` | 原生 DRC + 人工分层图 |
| 插件/扩展开发 | `extension-dev-skill` | 不适用 |

## 接入原则

1. **领域层决定“做什么”**：硬件规则、安全门禁和交付标准由本仓库定义，官方 Skill 提供工具能力。
2. **CLI 是共同执行通道**：默认通过 `lceda-pro` CLI 与 EDA 交互；WebSocket Bridge 仅在需要持续调试或扩展开发时启用。
3. **格式层提前拦截错误**：生成 `.eprj3`/`.esch2`/`.epcb2` 时，优先用官方格式 Skill 或 `format validate` 在打开 EDA 前校验。
4. **不复制官方 Skill**：以伴生 Skill 或外部工具方式使用，避免同步维护和许可证风险；安装、版本和许可证以各自仓库为准。
5. **不直接写 `.eprj2`**：`.eprj2` 的 `history_data` 不是公开几何接口；结构审计只读 SQLite，几何读取必须通过 EDA API。
6. **可降级运行**：任何官方 Skill 不可用时，当前 Skill 的规则、脚本和人工检查仍可独立工作。
7. **结果可追溯**：使用伴生 Skill 时，在报告中注明来源、版本或校验方式；未执行的项目标记“未验证”。

## 推荐接入顺序

1. 先接入 `easyeda-cli-skill`，统一客户端检测、会话和导出。
2. 再接入 `easyeda-format-skill`，用于 `.eprj3` 生成和格式预检。
3. 有持续调试或扩展需求时，再接 `easyeda-api-skill`。
4. 只有开发 EDA 插件/扩展时，才接 `extension-dev-skill`。

## 显式安装脚本

`scripts/install_companions.py` 默认只打印安装计划，不下载、不写入；只有显式传入 `--yes` 才执行。默认只安装推荐的两个 Skill，并固定到脚本内的 Git 提交：

```powershell
python scripts/install_companions.py                         # 预览
python scripts/install_companions.py --yes                   # 安装 easyeda-cli + easyeda-format
python scripts/install_companions.py --yes --with-api        # 额外安装 easyeda-api
python scripts/install_companions.py --yes --all             # 安装四个官方 Skill
python scripts/install_companions.py --target <skills-dir> --yes
```

- 目标目录按 `CODEX_HOME/skills`、`~/.codex/skills`、`~/.agents/skills`、`~/.claude/skills` 的顺序自动选择。
- 已存在的目录默认跳过；只有显式传入 `--force` 才替换。
- `--install-node-deps` 才在 `easyeda-format` / `easyeda-api` 目录执行 `npm install`；默认不自动安装 Node 依赖。
- 脚本不会安装 CuMind，也不会下载模型权重。

## 版本边界

- 当前实测基线：嘉立创 EDA 专业版 `V4.1.128`，`HALF_OFFLINE`。
- `easyeda-cli-skill` 推荐客户端 `V4.1.118+`；当前基线满足。
- `.eprj2` 由本仓库的只读审计和 API 快照导出处理。
- `.eprj3` 目录工程由 CLI、格式 Skill 和本仓库后续适配共同处理。

## 不在本设计范围内

- 不在本仓库复制官方 Skill 源码、格式文档或模型权重。
- 不把 CuMind V11 作为必需依赖。
- 不绕过 EDA API 直接修改 `.eprj2` SQLite。
- 不把模型评分或单一工具结果当作最终投板结论。
