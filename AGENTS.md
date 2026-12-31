# Repository Guidelines

## 中文说明

以下英文章节是完整贡献规范，这里提供快速摘要：

- 本仓库是嘉立创 EDA 专业版的 Agent Skill。`SKILL.md` 是执行入口，详细规则应按任务需要从 `references/` 加载；`scripts/invoke_save.py` 用于在运行中的 JLCEDA 会话执行脚本，`scripts/check_eprj2.py` / `scripts/check_eprj3.py` 可只读审计 `.eprj2` / `.eprj3`，`scripts/export_pcb_snapshot.py` 通过 EDA API 导出 PCB 几何快照。
- 仓库没有构建系统；使用标准库 `unittest` 与 `tests/run_cases.py` 的 3 个离线可运行案例。提交前至少执行 `python -m unittest discover -s tests -p "test_*.py" -v`、`python tests/run_cases.py`、`python -m compileall -q scripts` 和 `git diff --check`。
- 保持 `README.md` 双语，核心技能与参考文档以中文为主；命令、API、参数名和标识符应保持原样。修改阈值或流程后，同步核对 `SKILL.md` 与对应参考文档。
- 外部文献/参考资料（PDF、Datasheet、厂商文档等）统一放入 `datasource/`；该目录已在 `.gitignore` 中忽略，不纳入 Git。提炼后的规则写入 `references/`，来源只写文献名称/版本，不引用本地路径。
- 禁止直接写入 `.eprj2` 的 SQLite 数据库，也禁止绕过 EDA API 手改 `.eprj3` 工程源文件；所有工程修改必须通过 EDA API。使用 `HALF_OFFLINE`，写前备份 `.eprj2` 文件或整个 `.eprj3` 工程目录，调用 `save()` 后核验磁盘状态。
- 提交信息使用简洁的祈使句，例如 `Add bilingual README`。PR 需说明目的、影响文件、验证结果；涉及 EDA 流程时补充版本、证据和未验证步骤。
- 发布版本由根目录 `VERSION` 驱动，标签使用 `v<版本号>`，安装包按版本号命名（不使用日期）；GitHub Release 标题与说明必须中英双语（中文在前、English 在后），包含变更、验证结果、安装包名称与 SHA-256。

## Project Structure & Module Organization

- `SKILL.md` is the agent-facing entry point, defining the workflow, hard gates, and reference routing.
- `references/` contains task-specific guidance for workflows, schematics, hardware, PCB design, API pitfalls, and release checks. Load only relevant files.
- `docs/` contains the archived master reference and the companion-skill layering/fallback design.
- `tests/` contains offline `unittest` coverage, three runnable offline regression cases (`run_cases.py`, per-board case scripts, and fixtures), and an opt-in live client upgrade regression runner (`run_live_smoke.py`).
- `datasource/` is a local, untracked folder for external reference documents (PDFs, datasheets, vendor manuals); do not commit its contents.
- `scripts/` contains stdlib-only Python and JS helpers: `_eda_client.py` (shared CLI discovery, `doctor` cold-start pre-warming, and `.eprj2`/`.eprj3` path normalization), `invoke_save.py` (CLI wrapper), `check_eprj2.py` / `check_eprj3.py` (read-only project auditors), `export_sch_snapshot.py` / `export_pcb_snapshot.py` (EDA API schematic & PCB geometry exporters), `export_manufacture.py` (Gerber/BOM/CPL exporter), `parse_eprj3_board.py` (advisory `.eprj3` record-stream board parser), `pcb_review.py` / `rule_registry.py` (rule-driven review and HTML report), `probe_eda_api.js` (API field/rule/teardrop probe), `check_pcb_drc_ratlines.js` (live 2/4-layer DRC & ratline check), `score_pcb_layout.py` (stage-aware heuristic layout & modular cohesion scorer), `check_sch_graph.py` (schematic 6-invariant, text/body collision & hardware ERC-Plus checker), `check_pcb_geom.py` (PCB geometry, Via-in-Pad/Thermal-EP, drill/annular, and 20H checker), `pcb_offline_drc.py` (DRC-lite pre-check & violation clustering), `pcb_multilayer_router.py` (2 mil octilinear multi-layer A* router), `pcb_astar_router_template.py` (single-layer A* template), `pcb_edit_apply.py` (offline dual-gate edit verifier & push JS generator), `pcb_pour_fanout_plan.py` (Stage 6 2/4-layer 20H pour & compliant SMD fanout via planner + dual-gate JS generator), `add_teardrops.py` (`pcb_PrimitiveFill` teardrop fallback when no native API exists), `check_gerber_consistency.py`, `check_gerber_g36.py`, and `drc_guard.py`.
- There is no application source tree or external package dependency.

## Build, Test, and Development Commands

There is no build system or package manager. Run checks from the repository root:

- `python -m compileall -q scripts` validates Python syntax across all helper scripts (cross-shell safe, including PowerShell).
- `python tests/run_cases.py` runs the three offline cases and must end with `ALL 3 TEST CASES PASSED`.
- `git diff --check` detects whitespace errors.
- `python scripts/invoke_save.py <session> <code_file> <out_file> [args_json] [timeout_ms]` runs a script in a live JLCEDA session.
- Set `LCEDA_PRO` to override the helper's default executable path.

## Coding Style & Naming Conventions

- Use clear Markdown headings, short paragraphs, tables, and valid relative links.
- Preserve document language: `README.md` is bilingual; `SKILL.md` and `references/` are primarily Chinese. Keep identifiers verbatim.
- Keep Python standard-library-only, using four spaces, `snake_case` functions, and uppercase constants. No formatter or linter is configured.
- Avoid duplicating detailed rules in `SKILL.md`; update the relevant reference and its routing entry.

## Testing Guidelines

Standard-library `unittest` is used; no coverage threshold is configured. Cross-check modified thresholds, API signatures, and commands against related references, and confirm referenced files exist. Verify EDA procedures against the documented `V4.1.148` baseline (with `V4.1.140` / `V4.1.128` compatibility) and `HALF_OFFLINE`, or label unverified steps explicitly.

## Commit & Pull Request Guidelines

History uses concise, imperative, sentence-case subjects such as `Add bilingual README`. Keep commits focused and avoid type prefixes.

Pull requests should explain the purpose, list affected files, link related issues, and summarize validation. Include EDA-version details and screenshots or exported evidence for workflow changes; identify untested steps.

## Release Guidelines

- Drive the release version from `VERSION` (SemVer), tag it as `v<version>`, and name install archives by version; do not use dates in release or archive names.
- GitHub Release titles and notes must be bilingual: Chinese first (`## 中文说明`) and English second (`## English`), covering changes/fixes, verification results, install archive name, and SHA-256.
- Run the full offline checks and confirm GitHub Actions is green on Ubuntu and Windows before publishing a release.

## Security & Configuration Tips

- Never write `.eprj2` SQLite databases directly or bypass the EDA API to hand-edit `.eprj3` source files; modify projects through the EDA API.
- Use `HALF_OFFLINE`, back up the `.eprj2` file or entire `.eprj3` project folder before writes, call `save()`, and verify disk state.
- Do not commit local `.eprj2` files, `.eprj3` project folders, backups, manufacturing exports, or credentials.
- Keep external reference documents in the untracked `datasource/` directory; do not commit them or link to local paths from tracked docs.
- Avoid calls that activate documents or block the editor while the user is editing.

## Agent-Specific Instructions

Begin with `SKILL.md` and read only required references. Preserve safety gates and verifiable reporting. When adding a reference, update the routing table; do not weaken a rule without version-specific evidence.

