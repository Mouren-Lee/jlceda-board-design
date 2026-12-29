// 统一输出 PCB 的 DRC 分类计数、飞线总数和飞线明细。
// 支持 __CLI__.args 传参: { board / pcbUuid, targetLayers, applyRule }。
// 未显式指定 targetLayers 时，自动根据当前 PCB 真实启用铜层数 (SIGNAL && layerStatus===1) 匹配 2 层或 4+ 层 DRC 规则。
// 本脚本会 openDocument/activateDocument，仅在用户未编辑或独立 headless 会话中运行。
const PCB_UUID = 'PUT_PCB_DOC_UUID_HERE';
const DEFAULT_TARGET_LAYERS = null; // null = 自动按启用铜层数检测
const DEFAULT_APPLY_RULE = true;

const cliArgs = (typeof __CLI__ !== 'undefined' && __CLI__ && __CLI__.args) ? __CLI__.args : {};
const requestedBoard = cliArgs.board || cliArgs.pcbUuid || (PCB_UUID && PCB_UUID !== 'PUT_PCB_DOC_UUID_HERE' ? PCB_UUID : null);
const applyRule = typeof cliArgs.applyRule === 'boolean' ? cliArgs.applyRule : DEFAULT_APPLY_RULE;

let projectReady = false;
const readyDeadline = Date.now() + 45000;
while (!projectReady && Date.now() < readyDeadline) {
  try {
    projectReady = await eda.dmt_Project.waitForReady(undefined, 2000);
  } catch (e) {
    break;
  }
  if (!projectReady) await new Promise(r => setTimeout(r, 250));
}

const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
let resolvedPcbUuid = null;
if (requestedBoard) {
  const matched = pcbs.find(p => p.uuid === requestedBoard || p.name === requestedBoard);
  resolvedPcbUuid = matched ? matched.uuid : requestedBoard;
} else if (pcbs.length > 0) {
  resolvedPcbUuid = pcbs[0].uuid;
} else {
  const projectInfo = await eda.dmt_Project.getCurrentProjectInfo();
  const pcbRef = projectInfo && projectInfo.data && projectInfo.data[0] ? projectInfo.data[0].pcb : null;
  resolvedPcbUuid = pcbRef && typeof pcbRef === 'object' ? pcbRef.uuid : (typeof pcbRef === 'string' ? pcbRef : null);
}
if (!resolvedPcbUuid) {
  throw new Error('未能在当前工程中找到可用的 pcbUuid');
}

const tab = await eda.dmt_EditorControl.openDocument(resolvedPcbUuid);
if (tab && eda.dmt_EditorControl.waitForDocumentReady) {
  await eda.dmt_EditorControl.waitForDocumentReady(tab, 45000);
} else {
  await new Promise(r => setTimeout(r, 600));
}
await eda.dmt_EditorControl.activateDocument(tab);

const allLayers = (await eda.pcb_Layer.getAllLayers()) || [];
const detectedCopperLayers = allLayers.filter(
  l => l && l.type === 'SIGNAL' && Number(l.layerStatus) === 1
).length;
const targetLayers = Number(cliArgs.targetLayers || DEFAULT_TARGET_LAYERS || detectedCopperLayers || 4);

let ruleName = null;
if (applyRule) {
  const cfgs = (await eda.pcb_Drc.getAllRuleConfigurations()) || [];
  const cfg = targetLayers >= 4
    ? cfgs.find(c => c.name && /Multiple Layers/i.test(c.name))
    : cfgs.find(c => c.name && /2\s*Layers|Two\s*Layers|Single.*Double|Double/i.test(c.name));
  if (!cfg || !cfg.config) {
    throw new Error(`未找到 ${targetLayers} 层板 DRC 规则配置，中止以避免误用默认规则`);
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
  pcbUuid: resolvedPcbUuid,
  detectedCopperLayers,
  targetLayers,
  ruleName,
  ratTotal: rat ? rat.total : ratItems.length,
  ratNets,
  ratItems: ratItems.slice(0, 100),
  drcTotal: drc ? drc.totalCount : null,
  drcViolationsIsArray: !!(drc && Array.isArray(drc.violations)),
  drcGroups,
  drcGroupsRaw: drc ? drc.groups : null,
};
