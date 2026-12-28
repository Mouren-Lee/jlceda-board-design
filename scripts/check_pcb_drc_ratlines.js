// 统一输出 PCB 的 DRC 分类计数、飞线总数和飞线明细。
// PCB_UUID 可直接填写；保留占位符时会从当前工程自动解析。TARGET_LAYERS 可设为任意偶数层（2/4/6/8...）。
// 本脚本会 openDocument/activateDocument，仅在用户未编辑或独立会话中运行。
const PCB_UUID = 'PUT_PCB_DOC_UUID_HERE';
const TARGET_LAYERS = 4;
const APPLY_RULE = true;

let projectInfo = null;
for (let i = 0; i < 20; i++) {
  projectInfo = await eda.dmt_Project.getCurrentProjectInfo();
  if (projectInfo && projectInfo.data && projectInfo.data.length > 0) break;
  await new Promise(r => setTimeout(r, 500));
}
const pcbRef = projectInfo && projectInfo.data && projectInfo.data[0]
  ? projectInfo.data[0].pcb
  : null;
const fallbackUuid = PCB_UUID && PCB_UUID !== 'PUT_PCB_DOC_UUID_HERE' ? PCB_UUID : null;
const resolvedPcbUuid = pcbRef && typeof pcbRef === 'object'
  ? pcbRef.uuid
  : (typeof pcbRef === 'string' ? pcbRef : null) || fallbackUuid;
if (!resolvedPcbUuid) {
  throw new Error('未能在当前工程中找到可用的 pcbUuid');
}

const tab = await eda.dmt_EditorControl.openDocument(resolvedPcbUuid);
await new Promise(r => setTimeout(r, 600));
await eda.dmt_EditorControl.activateDocument(tab);

let ruleName = null;
if (APPLY_RULE) {
  const cfgs = (await eda.pcb_Drc.getAllRuleConfigurations()) || [];
  const cfg = TARGET_LAYERS >= 4
    ? cfgs.find(c => c.name && /Multiple Layers/i.test(c.name))
    : cfgs.find(c => c.name && /2\s*Layers|Two\s*Layers|Single.*Double|Double/i.test(c.name));
  if (!cfg || !cfg.config) {
    throw new Error(`未找到 ${TARGET_LAYERS} 层板 DRC 规则配置，中止以避免误用默认规则`);
  }
  ruleName = cfg.name;
  await eda.pcb_Drc.overwriteCurrentRuleConfiguration(cfg.config);
}

const rat = await eda.pcb_Document.getRatlines({ limit: 500 });
const ratItems = rat && rat.items ? rat.items : [];
const ratNets = {};
for (const item of ratItems) {
  const net = item.net || 'unknown';
  ratNets[net] = (ratNets[net] || 0) + 1;
}

const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
const drcGroups = {};
const violations = drc && Array.isArray(drc.violations) ? drc.violations : [];
for (const v of violations) {
  const key = `${v.ruleName || 'unknown'}/${v.errorType || 'unknown'}`;
  drcGroups[key] = (drcGroups[key] || 0) + 1;
}

return {
  ruleName,
  ratTotal: rat ? rat.total : ratItems.length,
  ratNets,
  ratItems: ratItems.slice(0, 100),
  drcTotal: drc ? drc.totalCount : null,
  drcViolationsIsArray: !!(drc && Array.isArray(drc.violations)),
  drcGroups,
  drcGroupsRaw: drc ? drc.groups : null,
};
