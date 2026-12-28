"""Render a standalone HTML review report from a snapshot and review JSON."""

from __future__ import annotations

import html
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

import check_pcb_geom

SEVERITY_COLORS = {
    "P0": "#d9363e",
    "P1": "#d97706",
    "P2": "#2563eb",
}
STATUS_LABELS = {
    "blocked": "阻塞",
    "review_required": "需复核",
    "local_gates_passed": "本地门禁通过",
}
RULE_STATUS_LABELS = {
    "pass": "通过",
    "fail": "失败",
    "unverified": "未验证",
    "not_applicable": "不适用",
}
FALLBACK_COLORS = [
    "#dc2626",
    "#2563eb",
    "#16a34a",
    "#9333ea",
    "#ea580c",
    "#0891b2",
    "#4f46e5",
    "#65a30d",
]


def _escape(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _num(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _layer_lookup(snapshot: Dict[str, Any]) -> Dict[int, Dict[str, str]]:
    lookup = {}
    for index, layer in enumerate(snapshot.get("layers", [])):
        if not isinstance(layer, dict):
            continue
        layer_id = int(_number(layer.get("id"), 0))
        lookup[layer_id] = {
            "name": str(layer.get("name") or f"Layer {layer_id}"),
            "color": str(layer.get("color") or FALLBACK_COLORS[index % len(FALLBACK_COLORS)]),
        }
    return lookup


def _board_bounds(snapshot: Dict[str, Any]) -> Tuple[float, float, float, float]:
    board_bbox = check_pcb_geom.select_board_bbox(snapshot.get("outline") or [])
    if board_bbox is None:
        xs: List[float] = []
        ys: List[float] = []
        for pad in snapshot.get("pads", []):
            if isinstance(pad, dict) and "x" in pad and "y" in pad:
                xs.append(_number(pad.get("x")))
                ys.append(_number(pad.get("y")))
        for track in snapshot.get("tracks", []):
            if not isinstance(track, dict):
                continue
            for key in ("x1", "x2"):
                if key in track:
                    xs.append(_number(track.get(key)))
            for key in ("y1", "y2"):
                if key in track:
                    ys.append(_number(track.get(key)))
        for via in snapshot.get("vias", []):
            if isinstance(via, dict) and "x" in via and "y" in via:
                xs.append(_number(via.get("x")))
                ys.append(_number(via.get("y")))
        if xs and ys:
            board_bbox = (min(xs), min(ys), max(xs), max(ys))
        else:
            board_bbox = (0.0, -100.0, 100.0, 0.0)
    return board_bbox


def _svg_viewbox(board_bbox: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    min_x, min_y, max_x, max_y = board_bbox
    width = max(max_x - min_x, 1.0)
    height = max(max_y - min_y, 1.0)
    padding = max(max(width, height) * 0.05, 20.0)
    svg_min_x = min_x - padding
    svg_min_y = -max_y - padding
    return svg_min_x, svg_min_y, width + 2.0 * padding, height + 2.0 * padding


def _layer_color(layer_id: int, layers: Dict[int, Dict[str, str]]) -> str:
    if layer_id in layers:
        return layers[layer_id]["color"]
    return FALLBACK_COLORS[layer_id % len(FALLBACK_COLORS)]


def _layer_name(layer_id: int, layers: Dict[int, Dict[str, str]]) -> str:
    return layers.get(layer_id, {}).get("name", f"Layer {layer_id}")


def _layer_draw_order(layer_id: int) -> int:
    if layer_id == 1:
        return 1000
    if layer_id == 12:
        return 1100
    if layer_id == 2:
        return 900
    if layer_id >= 15:
        return layer_id
    return 500 + layer_id


def _normalized_pad_map(snapshot: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    result = {}
    for raw_pad in snapshot.get("pads", []):
        if not isinstance(raw_pad, dict):
            continue
        try:
            normalized = check_pcb_geom.normalize_pad(raw_pad)
        except (KeyError, TypeError, ValueError):
            continue
        result[str(normalized.get("id") or "")] = normalized
    return result


def _component_pad_bbox(
    component: Dict[str, Any],
    normalized_pads: Dict[str, Dict[str, Any]],
) -> Optional[Tuple[float, float, float, float]]:
    pad_ids = [str(pad_id) for pad_id in component.get("pad_ids", []) if pad_id is not None]
    pads = [normalized_pads[pad_id] for pad_id in pad_ids if pad_id in normalized_pads]
    if not pads:
        return None
    return (
        min(float(pad["x"]) - float(pad["aabb_hw"]) for pad in pads),
        min(float(pad["y"]) - float(pad["aabb_hh"]) for pad in pads),
        max(float(pad["x"]) + float(pad["aabb_hw"]) for pad in pads),
        max(float(pad["y"]) + float(pad["aabb_hh"]) for pad in pads),
    )


def _render_pours(
    snapshot: Dict[str, Any],
    layers: Dict[int, Dict[str, str]],
) -> Dict[int, List[str]]:
    elements: Dict[int, List[str]] = defaultdict(list)
    for index, pour in enumerate(snapshot.get("pours", []) or []):
        if not isinstance(pour, dict):
            continue
        layer_id = int(_number(pour.get("layer"), 0))
        bbox = check_pcb_geom.pour_bbox(pour)
        if bbox is None:
            continue
        color = _layer_color(layer_id, layers)
        min_x, min_y, max_x, max_y = bbox
        title = f"pour {pour.get('name') or pour.get('net') or ''} net={pour.get('net') or ''} L{layer_id} (bbox)"
        elements[layer_id].append(
            f'<rect class="pour" x="{_num(min_x)}" y="{_num(-max_y)}" '
            f'width="{_num(max_x - min_x)}" height="{_num(max_y - min_y)}" '
            f'fill="{_escape(color)}" fill-opacity="0.10" stroke="{_escape(color)}" '
            f'stroke-opacity="0.55" stroke-dasharray="8 5" vector-effect="non-scaling-stroke">'
            f"<title>{_escape(title)}</title></rect>"
        )
    return elements


def _render_pads(
    snapshot: Dict[str, Any],
    layers: Dict[int, Dict[str, str]],
) -> Dict[int, List[str]]:
    elements: Dict[int, List[str]] = defaultdict(list)
    for raw_pad in snapshot.get("pads", []):
        if not isinstance(raw_pad, dict):
            continue
        try:
            pad = check_pcb_geom.normalize_pad(raw_pad)
        except (KeyError, TypeError, ValueError):
            continue
        layer_id = int(pad["layer"])
        center_x = float(pad["x"])
        center_y = -float(pad["y"])
        color = _layer_color(layer_id, layers)
        title = f"pad {pad.get('id', '')} net={pad.get('net', '')} L{layer_id} {pad.get('shape', '')}"
        if pad["shape"] == "CIRCLE":
            shape = (
                f'<circle class="pad" cx="{_num(center_x)}" cy="{_num(center_y)}" '
                f'r="{_num(float(pad["radius"]))}" fill="{_escape(color)}" fill-opacity="0.55" '
                f'stroke="{_escape(color)}" stroke-opacity="0.9" vector-effect="non-scaling-stroke">'
                f"<title>{_escape(title)}</title></circle>"
            )
        else:
            w = float(pad["w"])
            h = float(pad["h"])
            rotation = -float(pad.get("rot", 0.0))
            shape = (
                f'<rect class="pad" x="{_num(center_x - w / 2.0)}" y="{_num(center_y - h / 2.0)}" '
                f'width="{_num(w)}" height="{_num(h)}" rx="{_num(min(w, h) * 0.12)}" '
                f'fill="{_escape(color)}" fill-opacity="0.55" stroke="{_escape(color)}" '
                f'stroke-opacity="0.9" vector-effect="non-scaling-stroke" '
                f'transform="rotate({_num(rotation)} {_num(center_x)} {_num(center_y)})">'
                f"<title>{_escape(title)}</title></rect>"
            )
        elements[layer_id].append(shape)
    return elements


def _render_tracks(
    snapshot: Dict[str, Any],
    layers: Dict[int, Dict[str, str]],
) -> Dict[int, List[str]]:
    elements: Dict[int, List[str]] = defaultdict(list)
    for track in snapshot.get("tracks", []):
        if not isinstance(track, dict):
            continue
        if not all(key in track for key in ("x1", "y1", "x2", "y2")):
            continue
        layer_id = int(_number(track.get("layer"), 1))
        color = _layer_color(layer_id, layers)
        width = max(_number(track.get("width"), 8.0), 0.5)
        title = f"track {track.get('id', '')} net={track.get('net', '')} L{layer_id} width={_num(width)} mil"
        elements[layer_id].append(
            f'<line class="track" x1="{_num(_number(track.get("x1")))}" '
            f'y1="{_num(-_number(track.get("y1")))}" x2="{_num(_number(track.get("x2")))}" '
            f'y2="{_num(-_number(track.get("y2")))}" stroke="{_escape(color)}" '
            f'stroke-width="{_num(width)}" stroke-linecap="round" stroke-opacity="0.82">'
            f"<title>{_escape(title)}</title></line>"
        )
    return elements


def _render_components(
    snapshot: Dict[str, Any],
    layers: Dict[int, Dict[str, str]],
    normalized_pads: Dict[str, Dict[str, Any]],
    font_size: float,
) -> Dict[int, List[str]]:
    elements: Dict[int, List[str]] = defaultdict(list)
    for component in snapshot.get("components", []):
        if not isinstance(component, dict):
            continue
        layer_id = int(_number(component.get("layer"), 1))
        color = _layer_color(layer_id, layers)
        designator = str(
            component.get("designator") or component.get("name") or component.get("id") or ""
        )
        bbox = _component_pad_bbox(component, normalized_pads)
        if bbox is not None:
            min_x, min_y, max_x, max_y = bbox
            center_x = (min_x + max_x) * 0.5
            center_y = (min_y + max_y) * 0.5
            box = (
                f'<rect class="component-box" x="{_num(min_x)}" y="{_num(-max_y)}" '
                f'width="{_num(max_x - min_x)}" height="{_num(max_y - min_y)}" '
                f'fill="none" stroke="{_escape(color)}" stroke-opacity="0.55" '
                f'stroke-width="1.2" stroke-dasharray="5 4" vector-effect="non-scaling-stroke">'
                f"<title>{_escape(designator)} L{layer_id}</title></rect>"
            )
        else:
            center_x = _number(component.get("x"))
            center_y = _number(component.get("y"))
            box = (
                f'<rect class="component-box" x="{_num(center_x - font_size)}" '
                f'y="{_num(-center_y - font_size)}" width="{_num(font_size * 2)}" '
                f'height="{_num(font_size * 2)}" fill="none" stroke="{_escape(color)}" '
                f'stroke-width="1.2" vector-effect="non-scaling-stroke">'
                f"<title>{_escape(designator)} L{layer_id}</title></rect>"
            )
        label = (
            f'<text class="component-label" x="{_num(center_x)}" '
            f'y="{_num(-center_y)}" font-size="{_num(font_size)}" '
            f'text-anchor="middle" dominant-baseline="middle" fill="{_escape(color)}">'
            f"{_escape(designator)}</text>"
        )
        elements[layer_id].append(
            f'<g class="component"><title>{_escape(designator)} L{layer_id}</title>{box}{label}</g>'
        )
    return elements


def _render_vias(snapshot: Dict[str, Any]) -> str:
    elements = []
    for via in snapshot.get("vias", []):
        if not isinstance(via, dict) or "x" not in via or "y" not in via:
            continue
        center_x = _number(via.get("x"))
        center_y = -_number(via.get("y"))
        outer = max(_number(via.get("outer_dia", via.get("diameter", 24.0))), 1.0)
        drill = max(_number(via.get("drill_dia", via.get("hole", outer * 0.5))), 0.5)
        title = (
            f"via {via.get('id', '')} net={via.get('net', '')} "
            f"outer={_num(outer)} drill={_num(drill)} mil"
        )
        elements.append(
            f'<g class="via"><title>{_escape(title)}</title>'
            f'<circle cx="{_num(center_x)}" cy="{_num(center_y)}" r="{_num(outer / 2.0)}" '
            f'fill="#d1d5db" fill-opacity="0.85" stroke="#4b5563" stroke-width="1.2" '
            f'vector-effect="non-scaling-stroke"/>'
            f'<circle cx="{_num(center_x)}" cy="{_num(center_y)}" r="{_num(drill / 2.0)}" '
            f'fill="#111827"/></g>'
        )
    return "".join(elements)


def _render_findings(report: Dict[str, Any], marker_radius: float) -> str:
    elements = []
    for finding in report.get("findings", []):
        severity = str(finding.get("severity") or "P2")
        color = SEVERITY_COLORS.get(severity, "#64748b")
        title = (
            f"{finding.get('id', '')} {severity} {finding.get('rule_id', '')} "
            f"{finding.get('title', '')}"
        )
        for location in finding.get("locations", []):
            if not isinstance(location, (list, tuple)) or len(location) < 2:
                continue
            location_x = _number(location[0])
            location_y = -_number(location[1])
            elements.append(
                f'<circle class="finding-marker severity-{_escape(severity)}" '
                f'cx="{_num(location_x)}" cy="{_num(location_y)}" r="{_num(marker_radius)}" '
                f'fill="{color}" fill-opacity="0.85" stroke="#ffffff" stroke-width="1.5" '
                f'vector-effect="non-scaling-stroke"><title>{_escape(title)}</title></circle>'
            )
    return "".join(elements)


def _render_svg(snapshot: Dict[str, Any], report: Dict[str, Any]) -> Tuple[str, List[int]]:
    layers = _layer_lookup(snapshot)
    board_bbox = _board_bounds(snapshot)
    view_x, view_y, view_w, view_h = _svg_viewbox(board_bbox)
    normalized_pads = _normalized_pad_map(snapshot)
    font_size = max(6.0, view_w * 0.012)
    marker_radius = max(5.0, min(view_w, view_h) * 0.009)

    layer_elements: Dict[int, List[str]] = defaultdict(list)
    for source in (
        _render_pours(snapshot, layers),
        _render_pads(snapshot, layers),
        _render_tracks(snapshot, layers),
        _render_components(snapshot, layers, normalized_pads, font_size),
    ):
        for layer_id, elements in source.items():
            layer_elements[layer_id].extend(elements)

    layer_groups = []
    active_layer_ids = sorted(layer_elements)
    for layer_id in sorted(layer_elements, key=_layer_draw_order):
        layer_groups.append(
            f'<g class="layer-group" data-layer="{layer_id}">'
            + "".join(layer_elements[layer_id])
            + "</g>"
        )

    min_x, min_y, max_x, max_y = board_bbox
    outline = (
        f'<rect class="board-outline" x="{_num(min_x)}" y="{_num(-max_y)}" '
        f'width="{_num(max_x - min_x)}" height="{_num(max_y - min_y)}" '
        f'fill="#f8fafc" stroke="#7c3aed" stroke-width="2" '
        f'stroke-dasharray="10 5" vector-effect="non-scaling-stroke">'
        f"<title>board outline bbox</title></rect>"
    )
    svg = (
        f'<svg id="board-svg" viewBox="{_num(view_x)} {_num(view_y)} {_num(view_w)} {_num(view_h)}" '
        f'preserveAspectRatio="xMidYMid meet" role="img" aria-label="PCB review view">'
        f'<rect x="{_num(view_x)}" y="{_num(view_y)}" width="{_num(view_w)}" height="{_num(view_h)}" '
        f'fill="#ffffff"/>'
        f"{outline}"
        + "".join(layer_groups)
        + f'<g class="vias">{_render_vias(snapshot)}</g>'
        + f'<g class="findings">{_render_findings(report, marker_radius)}</g>'
        + "</svg>"
    )
    return svg, active_layer_ids


def _badge(status: str, labels: Dict[str, str]) -> str:
    css = "".join(char if char.isalnum() or char in "-_" else "-" for char in status)
    return f'<span class="badge badge-{css}">{_escape(labels.get(status, status))}</span>'


def _render_layer_controls(
    layer_ids: Sequence[int],
    layers: Dict[int, Dict[str, str]],
) -> str:
    if not layer_ids:
        return '<span class="muted">未发现可显示图层</span>'
    controls = []
    for layer_id in layer_ids:
        name = _layer_name(layer_id, layers)
        color = _layer_color(layer_id, layers)
        controls.append(
            f'<label class="layer-toggle" title="{_escape(name)}">'
            f'<input type="checkbox" data-layer="{layer_id}" checked>'
            f'<span class="swatch" style="background:{_escape(color)}"></span>'
            f'<span>L{layer_id} {_escape(name)}</span></label>'
        )
    return "".join(controls)


def _render_findings_html(report: Dict[str, Any]) -> str:
    findings = report.get("findings", [])
    if not findings:
        return '<p class="muted">未发现需要列出的规则违例或提示项。</p>'
    rows = []
    for finding in findings:
        severity = str(finding.get("severity") or "P2")
        locations = finding.get("locations", [])
        locate_button = ""
        if locations:
            first_location = locations[0]
            if isinstance(first_location, (list, tuple)) and len(first_location) >= 2:
                locate_button = (
                    f'<button class="locate-button" data-locate-x="{_num(_number(first_location[0]))}" '
                    f'data-locate-y="{_num(_number(first_location[1]))}">定位</button>'
                )
        detail_rows = "".join(
            f"<li>{_escape(detail)}</li>" for detail in finding.get("details", [])[:12]
        )
        details_html = f'<ul class="detail-list">{detail_rows}</ul>' if detail_rows else ""
        observed = finding.get("observed")
        threshold = finding.get("threshold")
        comparison = f"{observed} {finding.get('operator', '')} {threshold}"
        rows.append(
            f'<article class="finding-card severity-border-{_escape(severity)}">'
            f'<div class="finding-head"><span class="badge badge-{_escape(severity)}">{_escape(severity)}</span>'
            f'<strong>{_escape(finding.get("id"))} · {_escape(finding.get("title"))}</strong>{locate_button}</div>'
            f'<div class="finding-meta"><code>{_escape(finding.get("rule_id"))}</code> '
            f'<span>{_escape(comparison)} {_escape(finding.get("unit"))}</span>'
            f'<span class="muted">{_escape(finding.get("enforcement"))}</span></div>'
            f"{details_html}</article>"
        )
    return "".join(rows)


def _render_rule_results(report: Dict[str, Any]) -> str:
    rows = []
    for result in report.get("rule_results", []):
        status = str(result.get("status") or "unverified")
        observed = result.get("observed")
        threshold = result.get("threshold")
        comparison = (
            f"{observed} {result.get('operator', '')} {threshold}"
            if result.get("operator")
            else ""
        )
        rows.append(
            f'<tr><td><code>{_escape(result.get("id"))}</code><br>'
            f'<span>{_escape(result.get("title"))}</span></td>'
            f'<td>{_badge(status, RULE_STATUS_LABELS)}</td>'
            f'<td class="muted">{_escape(comparison)} {_escape(result.get("unit"))}</td>'
            f'<td class="muted">{_escape(result.get("source"))}</td></tr>'
        )
    return (
        '<details class="rules-details"><summary>规则判定明细（'
        + str(len(rows))
        + '）</summary><div class="table-wrap"><table>'
        '<thead><tr><th>规则</th><th>结果</th><th>观测 / 阈值</th><th>来源</th></tr></thead>'
        "<tbody>"
        + "".join(rows)
        + "</tbody></table></div></details>"
    )


def _render_coverage(report: Dict[str, Any]) -> str:
    coverage = report.get("coverage", {})
    pour_20h_status = coverage.get("pour_20h_status") or (
        "verified" if coverage.get("pour_20h_verified") else "not_observable"
    )
    pour_20h_labels = {
        "verified": "已验证",
        "not_observable": "不可观测（snapshot 未包含内层铺铜）",
    }
    native_drc_status = coverage.get("native_drc", {}).get("status", "not_run")
    gerber_status = coverage.get("gerber", {}).get("status", "not_run")
    native_drc_labels = {
        "ran": "已运行",
        "not_run": "未运行",
    }
    gerber_labels = {
        "ran": "已运行（一致性与 G36）",
        "not_run": "未运行",
    }
    items = [
        f"snapshot 格式：{coverage.get('snapshot_schema') or '未知'}",
        f"铺铜几何：{'已包含' if coverage.get('pours_included') else '未包含'}",
        f"20H 检查：{pour_20h_labels.get(pour_20h_status, pour_20h_status)}",
        f"EDA 原生 DRC：{native_drc_labels.get(native_drc_status, native_drc_status)}",
        f"Gerber / BOM / CPL：{gerber_labels.get(gerber_status, gerber_status)}",
    ]
    limitations = "".join(
        f"<li>{_escape(item)}</li>" for item in coverage.get("limitations", [])
    )
    return (
        "<ul class=\"coverage-list\">"
        + "".join(f"<li>{_escape(item)}</li>" for item in items)
        + "</ul><ul class=\"limitation-list\">"
        + limitations
        + "</ul>"
    )


def render_html_report(
    snapshot: Dict[str, Any],
    report: Dict[str, Any],
    title: Optional[str] = None,
) -> str:
    """Build a self-contained HTML report with no external dependencies."""
    display_title = title or report.get("title") or "PCB Snapshot Review"
    layers = _layer_lookup(snapshot)
    svg, layer_ids = _render_svg(snapshot, report)
    board_bbox = _board_bounds(snapshot)
    view_x, view_y, view_w, view_h = _svg_viewbox(board_bbox)
    layer_controls = _render_layer_controls(layer_ids, layers)
    summary = report.get("summary", {})
    gates = report.get("gates", {})
    geometry_summary = gates.get("geometry", {}).get("summary", {})
    planning = gates.get("geometry", {}).get("planning_margin", {})
    offline_drc = gates.get("offline_drc", {})
    native_drc = gates.get("native_drc", {})
    gerber = gates.get("gerber", {})
    layout_score = gates.get("layout_score", {})
    delivery_status = str(report.get("delivery_status") or "review_required")
    if native_drc.get("status") == "ran":
        native_metric_display = (
            f"{native_drc.get('total_count', 0)} / {native_drc.get('ratline_count', 0)}"
        )
        native_gate_display = (
            f"drcTotal={native_drc.get('total_count', 0)}，"
            f"飞线={native_drc.get('ratline_count', 0)}，"
            f"规则配置={native_drc.get('rule_configuration') or '未记录'}"
        )
    else:
        native_metric_display = "—"
        native_gate_display = "未运行"
    if gerber.get("status") == "ran":
        consistency_passed = bool((gerber.get("consistency") or {}).get("passed"))
        g36_passed = bool((gerber.get("g36") or {}).get("passed"))
        gerber_gate_display = (
            f"一致性={'通过' if consistency_passed else '失败'}，"
            f"G36={'通过' if g36_passed else '失败'}"
        )
    else:
        gerber_gate_display = "未运行"

    status_badge = _badge(delivery_status, STATUS_LABELS)
    source = report.get("snapshot", {}).get("source") or {}
    rules_info = report.get("rules", {})
    generated_at = report.get("generated_at")
    project_name = source.get("project") if isinstance(source, dict) else None
    board_name = (report.get("snapshot", {}).get("board") or {}).get("name")

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_escape(display_title)}</title>
<style>
:root {{ color-scheme: light; --bg:#f1f5f9; --panel:#ffffff; --ink:#0f172a; --muted:#64748b; --line:#cbd5e1; --p0:#d9363e; --p1:#d97706; --p2:#2563eb; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; }}
header {{ background:#0f172a; color:#f8fafc; padding:20px 24px; }}
header h1 {{ margin:0 0 6px; font-size:22px; }}
header .sub {{ color:#cbd5e1; font-size:13px; }}
.badge {{ display:inline-block; border-radius:999px; padding:2px 9px; font-size:12px; font-weight:700; color:#fff; white-space:nowrap; }}
.badge-blocked,.badge-P0 {{ background:var(--p0); }}
.badge-review_required,.badge-P1 {{ background:var(--p1); }}
.badge-local_gates_passed,.badge-pass {{ background:#15803d; }}
.badge-P2 {{ background:var(--p2); }}
.badge-fail {{ background:var(--p0); }}
.badge-unverified {{ background:#7c3aed; }}
.badge-not_applicable {{ background:#64748b; }}
.layout {{ display:grid; grid-template-columns:minmax(0,1.8fr) minmax(360px,1fr); gap:16px; padding:16px; max-width:1800px; margin:0 auto; }}
.panel {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; box-shadow:0 2px 8px #0f172a10; }}
.viewer {{ overflow:hidden; align-self:start; position:sticky; top:12px; }}
.toolbar {{ display:flex; flex-wrap:wrap; gap:10px; padding:12px; border-bottom:1px solid var(--line); }}
.layers {{ display:flex; flex-wrap:wrap; gap:8px 12px; flex:1 1 480px; }}
.layer-toggle {{ display:inline-flex; align-items:center; gap:5px; cursor:pointer; white-space:nowrap; }}
.swatch {{ width:10px; height:10px; border-radius:2px; display:inline-block; border:1px solid #0f172a33; }}
.controls {{ display:flex; gap:6px; align-items:flex-start; }}
button {{ border:1px solid var(--line); background:#fff; border-radius:6px; padding:5px 10px; cursor:pointer; color:var(--ink); }}
button:hover {{ background:#f8fafc; }}
.canvas {{ height:min(78vh, 900px); min-height:460px; background:#fff; }}
#board-svg {{ width:100%; height:100%; display:block; touch-action:none; cursor:grab; }}
#board-svg:active {{ cursor:grabbing; }}
.board-outline {{ pointer-events:none; }}
.component-label {{ font-weight:600; paint-order:stroke; stroke:#ffffff; stroke-width:2; stroke-opacity:.75; pointer-events:none; }}
.finding-marker {{ cursor:pointer; }}
.viewer-note {{ padding:10px 12px; color:var(--muted); border-top:1px solid var(--line); font-size:12px; }}
.sidebar {{ display:flex; flex-direction:column; gap:16px; min-width:0; }}
.card {{ padding:16px; }}
.card h2 {{ margin:0 0 12px; font-size:16px; }}
.cards {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }}
.metric {{ border:1px solid var(--line); border-radius:8px; padding:10px; background:#f8fafc; }}
.metric .label {{ color:var(--muted); font-size:12px; }}
.metric .value {{ font-size:20px; font-weight:700; margin-top:2px; }}
.finding-card {{ border:1px solid var(--line); border-left:4px solid var(--muted); border-radius:8px; padding:10px; margin-bottom:10px; background:#fff; }}
.severity-border-P0 {{ border-left-color:var(--p0); }}
.severity-border-P1 {{ border-left-color:var(--p1); }}
.severity-border-P2 {{ border-left-color:var(--p2); }}
.finding-head {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
.finding-head button {{ margin-left:auto; }}
.finding-meta {{ color:var(--muted); display:flex; gap:8px; flex-wrap:wrap; margin-top:4px; font-size:12px; }}
.detail-list {{ margin:8px 0 0; padding-left:20px; color:#334155; }}
.detail-list li {{ margin:2px 0; overflow-wrap:anywhere; }}
.coverage-list,.limitation-list {{ margin:0; padding-left:20px; }}
.limitation-list {{ color:var(--muted); margin-top:8px; }}
.muted {{ color:var(--muted); }}
.table-wrap {{ overflow:auto; }}
table {{ border-collapse:collapse; width:100%; font-size:12px; }}
th,td {{ border-top:1px solid var(--line); padding:7px 6px; text-align:left; vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; }}
.rules-details summary {{ cursor:pointer; font-weight:700; }}
@media (max-width:1050px) {{ .layout {{ grid-template-columns:1fr; }} .viewer {{ position:static; }} }}
@media (max-width:620px) {{ .cards {{ grid-template-columns:1fr; }} header {{ padding:16px; }} .layout {{ padding:8px; }} }}
</style>
</head>
<body>
<header>
  <h1>{_escape(display_title)} {status_badge}</h1>
  <div class="sub">
    生成时间：{_escape(generated_at)} · 工程：{_escape(project_name or '未知')} · PCB：{_escape(board_name or '未知')} ·
    规则版本：{_escape(rules_info.get('version'))} · 坐标单位：mil
  </div>
</header>
<main class="layout">
  <section class="panel viewer">
    <div class="toolbar">
      <div class="layers">{layer_controls}</div>
      <div class="controls">
        <button id="zoom-in" title="放大">＋</button>
        <button id="zoom-out" title="缩小">－</button>
        <button id="reset-view" title="重置视图">重置</button>
      </div>
    </div>
    <div class="canvas">{svg}</div>
    <div class="viewer-note">滚轮缩放、按住拖动平移；点击右侧“定位”可跳到对应问题位置。铺铜多边形以 bbox 近似显示，图上仅作审阅定位，不替代 EDA 画布和原生 DRC。</div>
  </section>
  <aside class="sidebar">
    <section class="panel card">
      <h2>交付总览</h2>
      <div class="cards">
        <div class="metric"><div class="label">delivery_status</div><div class="value" style="font-size:15px">{_escape(delivery_status)}</div></div>
        <div class="metric"><div class="label">P0 / P1 / P2</div><div class="value">{summary.get('p0', 0)} / {summary.get('p1', 0)} / {summary.get('p2', 0)}</div></div>
        <div class="metric"><div class="label">硬门禁失败 / 未验证</div><div class="value">{summary.get('hard_rules_failed', 0)} / {summary.get('hard_rules_unverified', 0)}</div></div>
        <div class="metric"><div class="label">hard_gate_status</div><div class="value" style="font-size:15px">{_escape(summary.get('hard_gate_status', '—'))}</div></div>
        <div class="metric"><div class="label">几何错误（6.0 mil）</div><div class="value">{geometry_summary.get('total_errors', 0)}</div></div>
        <div class="metric"><div class="label">离线 DRC</div><div class="value">{offline_drc.get('count', 0)}</div></div>
        <div class="metric"><div class="label">原生 DRC / 飞线</div><div class="value">{_escape(native_metric_display)}</div></div>
        <div class="metric"><div class="label">布局评分</div><div class="value">{layout_score.get('score', '—')} {_escape(layout_score.get('grade', ''))}</div></div>
      </div>
    </section>
    <section class="panel card">
      <h2>覆盖范围与边界</h2>
      {_render_coverage(report)}
    </section>
    <section class="panel card">
      <h2>问题清单</h2>
      {_render_findings_html(report)}
    </section>
    <section class="panel card">
      <h2>门禁快照</h2>
      <ul class="coverage-list">
        <li>几何 6.0 mil：total_errors={geometry_summary.get('total_errors', 0)}，非八方向={geometry_summary.get('non_oct', 0)}，直角={geometry_summary.get('right_angles_85_95', 0)}，锐角={geometry_summary.get('acute_angles_lt_85', 0)}</li>
        <li>规划余量 {planning.get('clearance_mil', '—')} mil：total_errors={planning.get('total_errors', '—')}</li>
        <li>离线 DRC：count={offline_drc.get('count', 0)}，clusters={offline_drc.get('cluster_count', '—')}</li>
        <li>原生 DRC：{_escape(native_gate_display)}</li>
        <li>Gerber：{_escape(gerber_gate_display)}</li>
        <li>布局评分：{layout_score.get('score', '—')} / {_escape(layout_score.get('grade', '—'))}</li>
      </ul>
    </section>
    <section class="panel card">
      {_render_rule_results(report)}
    </section>
  </aside>
</main>
<script>
(function () {{
  const svg = document.getElementById('board-svg');
  if (!svg) return;
  const initial = {{ x: {view_x:.6f}, y: {view_y:.6f}, w: {view_w:.6f}, h: {view_h:.6f} }};
  let view = {{ ...initial }};
  function applyView() {{
    svg.setAttribute('viewBox', view.x + ' ' + view.y + ' ' + view.w + ' ' + view.h);
  }}
  function clampZoom(nextW) {{
    return Math.max(initial.w * 0.02, Math.min(initial.w * 20, nextW));
  }}
  function zoomAt(centerX, centerY, factor) {{
    const nextW = clampZoom(view.w * factor);
    const ratio = nextW / view.w;
    const nextH = view.h * ratio;
    view.x = centerX - (centerX - view.x) * ratio;
    view.y = centerY - (centerY - view.y) * ratio;
    view.w = nextW;
    view.h = nextH;
    applyView();
  }}
  svg.addEventListener('wheel', function (event) {{
    event.preventDefault();
    const rect = svg.getBoundingClientRect();
    const centerX = view.x + (event.clientX - rect.left) * view.w / rect.width;
    const centerY = view.y + (event.clientY - rect.top) * view.h / rect.height;
    zoomAt(centerX, centerY, event.deltaY > 0 ? 1.15 : 0.87);
  }}, {{ passive: false }});
  let drag = null;
  svg.addEventListener('pointerdown', function (event) {{
    if (event.button !== 0) return;
    drag = {{ startX: event.clientX, startY: event.clientY, view: {{ ...view }} }};
    svg.setPointerCapture(event.pointerId);
  }});
  svg.addEventListener('pointermove', function (event) {{
    if (!drag) return;
    const rect = svg.getBoundingClientRect();
    view = {{
      x: drag.view.x - (event.clientX - drag.startX) * drag.view.w / rect.width,
      y: drag.view.y - (event.clientY - drag.startY) * drag.view.h / rect.height,
      w: drag.view.w,
      h: drag.view.h
    }};
    applyView();
  }});
  function stopDrag() {{ drag = null; }}
  svg.addEventListener('pointerup', stopDrag);
  svg.addEventListener('pointercancel', stopDrag);
  document.getElementById('zoom-in').addEventListener('click', function () {{
    zoomAt(view.x + view.w / 2, view.y + view.h / 2, 0.8);
  }});
  document.getElementById('zoom-out').addEventListener('click', function () {{
    zoomAt(view.x + view.w / 2, view.y + view.h / 2, 1.25);
  }});
  document.getElementById('reset-view').addEventListener('click', function () {{
    view = {{ ...initial }};
    applyView();
  }});
  document.querySelectorAll('input[data-layer]').forEach(function (checkbox) {{
    checkbox.addEventListener('change', function () {{
      const layer = checkbox.getAttribute('data-layer');
      svg.querySelectorAll('[data-layer="' + layer + '"]').forEach(function (group) {{
        group.style.display = checkbox.checked ? '' : 'none';
      }});
    }});
  }});
  document.querySelectorAll('.locate-button').forEach(function (button) {{
    button.addEventListener('click', function () {{
      const locationX = parseFloat(button.dataset.locateX);
      const locationY = -parseFloat(button.dataset.locateY);
      const targetWidth = Math.max(initial.w * 0.25, 1);
      const targetHeight = targetWidth * initial.h / initial.w;
      view = {{
        x: locationX - targetWidth / 2,
        y: locationY - targetHeight / 2,
        w: targetWidth,
        h: targetHeight
      }};
      applyView();
      svg.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
    }});
  }});
}})();
</script>
</body>
</html>
"""
