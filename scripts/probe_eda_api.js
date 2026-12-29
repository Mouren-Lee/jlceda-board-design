// 探查当前版本的 EDA API 字段与 DRC 规则配置。
// 升级 JLCEDA Pro 后、写脚本前先运行本探针。
// v4140Apis 检查 V4.1.140 引入的丝印颜色、光追材质、器件标准化和 STEP 转 OBJ 接口；
// v4148Apis / compat 记录 V4.1.148 的版本差异，便于跨版本脚本分支。
// 使用前替换 PCB_UUID；FOOTPRINT_UUID 留空则跳过封装几何探查。
const PCB_UUID = 'PUT_PCB_DOC_UUID_HERE';
const FOOTPRINT_UUID = '';
const LIBRARY_UUID = '0819f05c4eef4c71ace90d822a990e87'; // LCSC 系统库；按实际库替换

const first = arr => (arr && arr.length ? arr[0] : null);
const hasMethod = (obj, name) => !!obj && typeof obj[name] === 'function';
const out = {};

function getEditorVersion() {
  try {
    return String(
      eda.sys_Environment.getEditorCurrentVersion(true) ||
      eda.sys_Environment.getEditorCurrentVersion() || ''
    );
  } catch (error) {
    return '';
  }
}

function editorVersionAtLeast(target, current = getEditorVersion()) {
  const currentParts = current.split(/[^0-9]+/).filter(Boolean).slice(0, 3).map(Number);
  const targetParts = target.split('.').map(Number);
  if (currentParts.length < 3 || targetParts.length < 3) return false;
  for (let i = 0; i < 3; i++) {
    if (currentParts[i] !== targetParts[i]) return currentParts[i] > targetParts[i];
  }
  return true;
}

out.editorVersion = getEditorVersion();
out.compat = {
  importChanges: editorVersionAtLeast('4.1.148')
    ? 'uuid-only-auto'
    : 'force-second-arg',
  silkColorStatePublic: editorVersionAtLeast('4.1.148'),
};

const cfgs = await eda.pcb_Drc.getAllRuleConfigurations();
out.drcRules = (cfgs || []).map(c => ({
  name: c.name,
  configKeys: c.config ? Object.keys(c.config) : [],
  spacing: c.config && c.config.Spacing ? c.config.Spacing : null,
}));

// 探查当前客户端是否已开放官方原生泪滴 API（一旦非空，阶段 8 必须直接改调原生 API 并停用 add_teardrops.py）
const teardropApis = [];
for (const nsKey of Object.keys(eda || {})) {
  if (!/^(pcb|dmt|sys)_/i.test(nsKey)) continue;
  const ns = eda[nsKey];
  if (/teardrop/i.test(nsKey)) teardropApis.push(nsKey);
  if (!ns) continue;
  const proto = Object.getPrototypeOf(ns) || {};
  const names = new Set([...Object.keys(ns), ...Object.getOwnPropertyNames(proto)]);
  for (const fn of names) {
    if (/teardrop/i.test(fn) && typeof ns[fn] === 'function') {
      teardropApis.push(`${nsKey}.${fn}`);
    }
  }
}
out.nativeTeardropApis = teardropApis.sort();

if (PCB_UUID && !PCB_UUID.startsWith('PUT_')) {
  const tab = await eda.dmt_EditorControl.openDocument(PCB_UUID);
  await new Promise(r => setTimeout(r, 500));
  await eda.dmt_EditorControl.activateDocument(tab);

  const line = first(await eda.pcb_PrimitiveLine.getAll());
  const via = first(await eda.pcb_PrimitiveVia.getAll());
  const pad = first(await eda.pcb_PrimitivePad.getAll());
  const comp = first(await eda.pcb_PrimitiveComponent.getAll());
  const polyline = first(await eda.pcb_PrimitivePolyline.getAll());
  const attr = first(await eda.pcb_PrimitiveAttribute.getAll());
  const fill = first(await eda.pcb_PrimitiveFill.getAll());
  const poured = first(await eda.pcb_PrimitivePoured.getAll());

  out.lineKeys = line ? Object.keys(line) : null;
  out.lineSample = line ? JSON.stringify(line).slice(0, 800) : null;
  out.viaKeys = via ? Object.keys(via) : null;
  out.viaSample = via ? JSON.stringify(via).slice(0, 800) : null;
  out.padKeys = pad ? Object.keys(pad) : null;
  out.compKeys = comp ? Object.keys(comp) : null;
  out.polylineKeys = polyline ? Object.keys(polyline) : null;
  out.polylineSample = polyline ? JSON.stringify(polyline).slice(0, 800) : null;

  out.v4140Apis = {
    componentSetSilkColor: hasMethod(eda.pcb_PrimitiveComponent, 'setSilkColor'),
    componentSilkColorState: hasMethod(comp, 'getState_SilkColor'),
    attributeSilkColorState: hasMethod(attr, 'getState_SilkColor'),
    fillSilkColorState: hasMethod(fill, 'getState_SilkColor'),
    rayTracer: ['resumeRender', 'getMaterials', 'setMaterial']
      .filter(name => hasMethod(eda.pcb_RayTracerEngine, name)),
    deviceStandardization: ['getPendingDevices', 'applyDevices']
      .filter(name => hasMethod(eda.sys_DeviceStandardization, name)),
    stepToObj: hasMethod(eda.sys_FormatConversion, 'convertStepToObj'),
    pouredNetState: hasMethod(poured, 'getState_Net'),
  };
  out.v4148Apis = {
    pcb3DPreviewAppearanceOptions: editorVersionAtLeast('4.1.148'),
    silkColorStatePublic: editorVersionAtLeast('4.1.148'),
  };
}

if (FOOTPRINT_UUID) {
  try {
    const info = await eda.lib_Footprint.get(FOOTPRINT_UUID);
    const geo = await eda.lib_Footprint.getGeometry(FOOTPRINT_UUID, LIBRARY_UUID);
    out.footprint = {
      libraryUuid: info && info.libraryUuid ? info.libraryUuid : null,
      geo: geo ? {
        uuid: geo.uuid,
        bodyBBox: geo.bodyBBox,
        fullBBox: geo.fullBBox,
        pads: (geo.pads || []).map(p => ({
          n: p.padNumber,
          shape: p.shape,
          x: p.x,
          y: p.y,
          width: p.width,
          height: p.height,
          rotation: p.rotation,
          layerIds: p.layerIds,
          bbox: p.bbox,
        })),
      } : null,
    };
  } catch (error) {
    out.footprint = { error: String((error && error.message) || error) };
  }
}

return out;
