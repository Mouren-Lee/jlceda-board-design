"""Read-only .eprj3 PCB record-stream parser.

This tool reads the ``pcb/*.epcb2`` record stream from a folder-based
``.eprj3`` project and emits a snapshot-compatible board model. It is an
offline diagnostic/advisory fallback, not an authoritative replacement for
``export_pcb_snapshot.py`` (which queries the EDA API) or native DRC.

Usage:
    python scripts/parse_eprj3_board.py <project-dir|project.eprj3> \
        [--pcb PCB1] [--output board_model.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from export_pcb_snapshot import resolve_project

SCHEMA = "jlceda-pcb-snapshot-v1"
MODEL_KIND = "eprj3-record-stream"
SUPPORTED_RECORDS = (
    "LAYER",
    "NET",
    "COMPONENT",
    "ATTR",
    "PAD",
    "PAD_NET",
    "LINE",
    "VIA",
    "POLY",
    "POUR",
)


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _angle(value: Any) -> float:
    return round(_number(value) % 360.0, 6) % 360.0


def _parse_record_line(line: str, line_number: int, source: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    left, separator, right = line.partition("||")
    if not separator:
        raise ValueError(f"{source}:{line_number}: missing || record separator")
    try:
        prefix = json.loads(left)
        payload_text = right[:-1] if right.endswith("|") else right
        payload = json.loads(payload_text) if payload_text.strip() else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"{source}:{line_number}: invalid record JSON: {exc}") from exc
    if not isinstance(prefix, dict) or not isinstance(payload, dict):
        raise ValueError(f"{source}:{line_number}: record prefix and payload must be objects")
    return prefix, payload


def read_records(source: Path) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    records = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            raise ValueError(f"{source}:{line_number}: empty line")
        records.append(_parse_record_line(line, line_number, source))
    return records


def split_documents(
    records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    documents: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for prefix, payload in records:
        if prefix.get("type") == "DOCHEAD":
            current = {
                "doc_type": payload.get("docType"),
                "uuid": payload.get("uuid"),
                "payload": payload,
                "records": [],
            }
            documents.append(current)
        elif current is not None:
            current["records"].append((prefix, payload))
    return documents


def _record_id_array(prefix: Dict[str, Any]) -> List[Any]:
    raw = prefix.get("id")
    if not isinstance(raw, str) or not raw.startswith("["):
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else []


def _layer_type(layer_type: Any) -> str:
    value = str(layer_type or "").upper()
    if value in ("TOP", "BOTTOM", "SIGNAL"):
        return "SIGNAL"
    if "SILK" in value:
        return "SILKSCREEN"
    if "MASK" in value:
        return "SOLDER_MASK"
    if "PASTE" in value:
        return "PASTE_MASK"
    if "ASSEMBLY" in value:
        return "ASSEMBLY"
    return "OTHER"


def _normalise_layers(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    layers = []
    for prefix, payload in board_records:
        if prefix.get("type") != "LAYER":
            continue
        ids = _record_id_array(prefix)
        layer_id = payload.get("layerId", ids[1] if len(ids) > 1 else None)
        if layer_id is None:
            continue
        try:
            layer_id = int(layer_id)
        except (TypeError, ValueError):
            continue
        layers.append(
            {
                "id": layer_id,
                "name": payload.get("layerName") or f"Layer {layer_id}",
                "type": _layer_type(payload.get("layerType")),
                "layerStatus": 1 if payload.get("use") else 0,
                "use": bool(payload.get("use")),
                "show": bool(payload.get("show")),
                "locked": bool(payload.get("locked")),
                "color": payload.get("activeColor"),
            }
        )
    layers.sort(key=lambda item: item["id"])
    return layers


def _normalise_nets(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    names = set()
    for prefix, _payload in board_records:
        if prefix.get("type") != "NET":
            continue
        ids = _record_id_array(prefix)
        if len(ids) >= 2 and ids[1]:
            names.add(str(ids[1]))
    return [{"net": name, "length": 0.0, "color": None} for name in sorted(names)]


def _footprint_documents(documents: Sequence[Dict[str, Any]]) -> Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]]:
    footprints: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    for document in documents:
        if document.get("doc_type") != "FOOTPRINT" or not document.get("uuid"):
            continue
        footprints[str(document["uuid"])] = [
            (prefix, payload)
            for prefix, payload in document["records"]
            if prefix.get("type") == "PAD"
        ]
    return footprints


def _transform_point(
    x: float,
    y: float,
    component: Dict[str, Any],
    mirror_y: bool,
) -> Tuple[float, float]:
    if mirror_y:
        y = -y
    angle = math.radians(_number(component.get("angle")))
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    return (
        _number(component.get("x")) + x * cos_a - y * sin_a,
        _number(component.get("y")) + x * sin_a + y * cos_a,
    )


def _polygon_vertices(path: Sequence[Any]) -> Optional[List[Tuple[float, float]]]:
    if not isinstance(path, (list, tuple)):
        return None
    values = []
    for token in path:
        if isinstance(token, (int, float)) and not isinstance(token, bool):
            values.append(float(token))
        elif isinstance(token, str) and token in ("L", ""):
            continue
        else:
            return None
    if len(values) < 6 or len(values) % 2:
        return None
    points = list(zip(values[0::2], values[1::2]))
    if len(points) >= 2 and points[0] == points[-1]:
        points = points[:-1]
    return points


def _transform_polygon_path(
    path: Sequence[Any],
    component: Dict[str, Any],
    mirror_y: bool,
) -> Optional[List[Any]]:
    points = _polygon_vertices(path)
    if not points:
        return None
    transformed = [
        _transform_point(x, y, component, mirror_y) for x, y in points
    ]
    if len(transformed) >= 2:
        transformed = [transformed[0], *reversed(transformed[1:])]
    closing = transformed[0]
    flattened: List[Any] = []
    for index, (x, y) in enumerate(transformed + [closing]):
        if index == 1:
            flattened.append("L")
        flattened.extend([round(x, 4), round(y, 4)])
    return flattened


def _pad_net_map(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> Dict[Tuple[str, str], str]:
    mapping: Dict[Tuple[str, str], str] = {}
    for prefix, payload in board_records:
        if prefix.get("type") != "PAD_NET":
            continue
        ids = _record_id_array(prefix)
        if len(ids) < 4 or "padNet" not in payload:
            continue
        mapping[(str(ids[1]), str(ids[3]))] = str(payload.get("padNet") or "")
    return mapping


def _component_attrs(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> Dict[str, Dict[str, Any]]:
    attrs: Dict[str, Dict[str, Any]] = defaultdict(dict)
    for prefix, payload in board_records:
        if prefix.get("type") != "ATTR" or not payload.get("parentId"):
            continue
        attrs[str(payload["parentId"])][str(payload.get("key") or "")] = payload.get("value")
    return attrs


def _device_name(attrs: Dict[str, Any]) -> str:
    raw = attrs.get("DeviceName")
    if isinstance(raw, str) and raw.startswith("{"):
        try:
            value = json.loads(raw)
            if isinstance(value, dict) and value.get("name"):
                return str(value["name"])
        except json.JSONDecodeError:
            pass
    return str(raw or "")


def _normalise_pad(
    component: Dict[str, Any],
    component_id: str,
    local_pad_id: str,
    pad: Dict[str, Any],
    net: str,
    component_layer: int,
) -> Optional[Dict[str, Any]]:
    default_pad = pad.get("defaultPad")
    if not isinstance(default_pad, dict):
        return None
    shape = str(default_pad.get("padType") or "RECT").upper()
    source_layer = int(_number(pad.get("layerId"), 1))
    layer = 12 if source_layer == 12 else component_layer
    mirror_y = component_layer == 2
    center_x = _number(pad.get("centerX"))
    center_y = _number(pad.get("centerY"))
    x, y = _transform_point(center_x, center_y, component, mirror_y)
    rotation = _angle(_number(component.get("angle")) + _number(pad.get("padAngle")))

    if shape == "POLYGON":
        transformed_path = _transform_polygon_path(
            default_pad.get("path") or [],
            component,
            mirror_y,
        )
        if transformed_path is None:
            return None
        pad_value: List[Any] = ["POLYGON", transformed_path]
    else:
        pad_value = [
            shape,
            round(_number(default_pad.get("width")), 4),
            round(_number(default_pad.get("height")), 4),
            0,
        ]

    result = {
        "id": f"{component_id}{local_pad_id}",
        "parent_id": None,
        "net": net,
        "layer": layer,
        "x": round(x, 4),
        "y": round(y, 4),
        "rot": rotation,
        "pad": pad_value,
        "pad_number": str(pad.get("num") or ""),
        "locked": bool(pad.get("locked")),
    }
    hole = pad.get("hole")
    if isinstance(hole, dict) and (
        _number(hole.get("width")) > 0 or _number(hole.get("height")) > 0
    ):
        result["hole"] = {
            "type": hole.get("holeType"),
            "width": _number(hole.get("width")),
            "height": _number(hole.get("height")),
        }
    if pad.get("plated") is not None:
        result["plated"] = bool(pad.get("plated"))
    return result


def _normalise_components_and_pads(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    footprints: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    attrs = _component_attrs(board_records)
    pad_nets = _pad_net_map(board_records)
    components: List[Dict[str, Any]] = []
    pads: List[Dict[str, Any]] = []
    for prefix, payload in board_records:
        if prefix.get("type") != "COMPONENT":
            continue
        component_id = str(prefix.get("id") or "")
        if not component_id:
            continue
        component_layer = int(_number(payload.get("layerId"), 1))
        component_attrs = attrs.get(component_id, {})
        designator = str(component_attrs.get("Designator") or component_id)
        footprint_id = str(component_attrs.get("Footprint") or "")
        device_name = _device_name(component_attrs) or _device_name(
            payload.get("attrs") if isinstance(payload.get("attrs"), dict) else {}
        )
        component = {
            "id": component_id,
            "designator": designator,
            "name": device_name,
            "layer": component_layer,
            "x": round(_number(payload.get("x")), 4),
            "y": round(_number(payload.get("y")), 4),
            "rotation": _angle(payload.get("angle")),
            "locked": bool(payload.get("locked")),
            "pad_ids": [],
        }
        for pad_prefix, pad_payload in footprints.get(footprint_id, []):
            local_pad_id = str(pad_prefix.get("id") or "")
            if not local_pad_id:
                continue
            net = pad_nets.get((component_id, local_pad_id), "")
            normalized = _normalise_pad(
                payload,
                component_id,
                local_pad_id,
                pad_payload,
                net,
                component_layer,
            )
            if normalized is None:
                continue
            pads.append(normalized)
            component["pad_ids"].append(normalized["id"])
        components.append(component)
    return components, pads


def _normalise_tracks(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    tracks = []
    for prefix, payload in board_records:
        if prefix.get("type") != "LINE":
            continue
        tracks.append(
            {
                "id": str(prefix.get("id") or ""),
                "net": str(payload.get("netName") or ""),
                "layer": int(_number(payload.get("layerId"), 1)),
                "x1": _number(payload.get("startX")),
                "y1": _number(payload.get("startY")),
                "x2": _number(payload.get("endX")),
                "y2": _number(payload.get("endY")),
                "width": _number(payload.get("width")),
                "locked": bool(payload.get("locked")),
            }
        )
    return tracks


def _normalise_vias(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    vias = []
    type_map = {"NORMAL": 0}
    for prefix, payload in board_records:
        if prefix.get("type") != "VIA":
            continue
        raw_type = str(payload.get("viaType") or "NORMAL").upper()
        vias.append(
            {
                "id": str(prefix.get("id") or ""),
                "net": str(payload.get("netName") or ""),
                "x": _number(payload.get("centerX")),
                "y": _number(payload.get("centerY")),
                "outer_dia": _number(payload.get("viaDiameter")),
                "drill_dia": _number(payload.get("holeDiameter")),
                "via_type": type_map.get(raw_type, 0),
                "via_type_name": raw_type,
                "locked": bool(payload.get("locked")),
            }
        )
    return vias


def _normalise_outline(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    outline = []
    for prefix, payload in board_records:
        if prefix.get("type") != "POLY":
            continue
        if int(_number(payload.get("layerId"), 0)) != 11:
            continue
        outline.append(
            {
                "id": str(prefix.get("id") or ""),
                "layer": 11,
                "polygon": {"polygon": payload.get("path") or []},
                "line_width": payload.get("width"),
                "locked": bool(payload.get("locked")),
            }
        )
    return outline


def _normalise_pours(
    board_records: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], int]:
    fill_counts: Dict[str, int] = defaultdict(int)
    poured_parent_ids: List[str] = []
    for prefix, payload in board_records:
        if prefix.get("type") != "POURED":
            continue
        ids = _record_id_array(prefix)
        parent_id = str(ids[1]) if len(ids) >= 2 and ids[1] else ""
        if parent_id:
            poured_parent_ids.append(parent_id)
            fills = payload.get("pourFill")
            fill_counts[parent_id] += len(fills) if isinstance(fills, list) else 1

    pours: List[Dict[str, Any]] = []
    pour_ids = set()
    for prefix, payload in board_records:
        if prefix.get("type") != "POUR":
            continue
        pour_id = str(prefix.get("id") or "")
        if pour_id:
            pour_ids.add(pour_id)
        poly = payload.get("path") or payload.get("polygon") or payload.get("complexPolygon")
        pours.append(
            {
                "id": pour_id,
                "name": str(payload.get("pourName") or payload.get("name") or ""),
                "net": str(payload.get("netName") or payload.get("net") or ""),
                "layer": int(_number(payload.get("layerId", payload.get("layer")), 0)),
                "polygon": poly,
                "line_width": payload.get("width", payload.get("lineWidth")),
                "fill_count": fill_counts.get(pour_id, 0),
            }
        )
    dangling = sum(1 for pid in poured_parent_ids if pid not in pour_ids)
    return pours, dangling


def _fill_net_lengths(nets: List[Dict[str, Any]], tracks: Sequence[Dict[str, Any]]) -> None:
    lengths: Dict[str, float] = defaultdict(float)
    for track in tracks:
        lengths[str(track.get("net") or "")] += math.hypot(
            _number(track.get("x2")) - _number(track.get("x1")),
            _number(track.get("y2")) - _number(track.get("y1")),
        )
    for net in nets:
        net["length"] = round(lengths.get(str(net.get("net") or ""), 0.0), 4)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pcb_documents(documents: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [document for document in documents if document.get("doc_type") == "PCB"]


def _select_pcb_files(pcb_dir: Path, selector: Optional[str]) -> List[Path]:
    candidates = sorted(pcb_dir.glob("*.epcb2"))
    if not candidates:
        raise ValueError(f"no .epcb2 PCB source found under {pcb_dir}")
    if selector:
        matches = [
            path
            for path in candidates
            if path.stem == selector or path.name == selector
        ]
        if not matches:
            matches = []
            for path in candidates:
                documents = _pcb_documents(split_documents(read_records(path)))
                if any(str(doc.get("uuid") or "") == selector for doc in documents):
                    matches.append(path)
        if len(matches) != 1:
            raise ValueError(
                f"cannot select unique PCB {selector!r}; candidates: "
                + ", ".join(path.stem for path in candidates)
            )
        return matches
    if len(candidates) > 1:
        raise ValueError(
            "multiple PCBs found; pass --pcb with one of: "
            + ", ".join(path.stem for path in candidates)
        )
    return candidates


def parse_eprj3_project(
    project: Path,
    pcb_selector: Optional[str] = None,
) -> Dict[str, Any]:
    index_path = resolve_project(project)
    if index_path.suffix.lower() != ".eprj3":
        raise ValueError(
            ".eprj2 geometry is not parseable from its opaque history_data; "
            "use export_pcb_snapshot.py with the EDA API"
        )
    project_root = index_path.parent
    pcb_files = _select_pcb_files(project_root / "pcb", pcb_selector)
    pcb_path = pcb_files[0]
    records = read_records(pcb_path)
    documents = split_documents(records)
    pcb_docs = _pcb_documents(documents)
    if not pcb_docs:
        raise ValueError(f"{pcb_path}: no DOCHEAD with docType=PCB")
    pcb_doc = pcb_docs[-1]
    board_records = pcb_doc["records"]
    footprints = _footprint_documents(documents)
    layers = _normalise_layers(board_records)
    nets = _normalise_nets(board_records)
    components, pads = _normalise_components_and_pads(board_records, footprints)
    tracks = _normalise_tracks(board_records)
    vias = _normalise_vias(board_records)
    outline = _normalise_outline(board_records)
    pours, dangling_poured = _normalise_pours(board_records)
    _fill_net_lengths(nets, tracks)
    poured_groups = sum(
        1 for prefix, _payload in board_records if prefix.get("type") == "POURED"
    )
    counts = {
        "components": len(components),
        "pads": len(pads),
        "tracks": len(tracks),
        "vias": len(vias),
        "nets": len(nets),
        "layers": len(layers),
        "outline": len(outline),
        "pours": len(pours),
    }
    return {
        "schema": SCHEMA,
        "board": {
            "uuid": str(pcb_doc.get("uuid") or ""),
            "name": pcb_path.stem,
        },
        "source": {
            "tool": "scripts/parse_eprj3_board.py",
            "project": str(index_path),
            "pcb_source": str(pcb_path),
            "pcb_sha256": _sha256_file(pcb_path),
            "record_count": len(records),
            "edit_version": pcb_doc.get("payload", {}).get("editVersion"),
            "update_time": pcb_doc.get("payload", {}).get("updateTime"),
            "authoritative": False,
        },
        "fidelity": {
            "authoritative": False,
            "geometry_exact": False,
            "model": MODEL_KIND,
            "supported_records": list(SUPPORTED_RECORDS),
            "not_modelled": [
                "silkscreen",
                "solder_mask",
                "paste",
                "footprint graphics",
            ],
            "poured_fill_groups": poured_groups,
            "dangling_poured_groups": dangling_poured,
            "note": (
                "离线记录流解析结果仅用于只读诊断和 advisory 审板，"
                "不得替代 EDA API 快照、原生 DRC 或正式投板放行。"
            ),
        },
        "pads": pads,
        "tracks": tracks,
        "vias": vias,
        "components": components,
        "layers": layers,
        "nets": nets,
        "outline": outline,
        "pours": pours,
        "counts": counts,
        "parsed_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only .eprj3 .epcb2 record-stream parser (advisory board model)."
    )
    parser.add_argument(
        "project",
        type=Path,
        help="Path to .eprj3 project directory or index file",
    )
    parser.add_argument(
        "--pcb",
        default=None,
        help="PCB title (file stem) or PCB UUID when multiple .epcb2 files exist",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output JSON path (default: stdout)",
    )
    args = parser.parse_args()
    try:
        model = parse_eprj3_project(args.project, pcb_selector=args.pcb)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(model, ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        sys.stdout.write(text)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        print(
            f"parsed {args.output} | components={model['counts']['components']} "
            f"pads={model['counts']['pads']} tracks={model['counts']['tracks']} "
            f"vias={model['counts']['vias']} nets={model['counts']['nets']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
