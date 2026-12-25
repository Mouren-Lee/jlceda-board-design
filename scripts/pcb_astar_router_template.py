#!/usr/bin/env python3
"""通用单层 A* 布线骨架（仅标准库）。

输入 JSON 约定：
{
  "board": {"width_mil": 1000, "height_mil": 2000},
  "net": "NET_NAME",
  "pads": [
    {"net": "NET_NAME", "layer": 1, "x": 100, "y": -200,
     "pad": ["RECT", 40, 20, 0]}
  ]
}

限制：
- 只处理指定网络的两个同层焊盘，不自动打过孔；
- 不包含电源平面、差分对、泪滴和 EDA DRC；
- 用于快速搭建项目专用布线器，不要直接当作投板工具。

需要多端整网、过孔换层或单焊盘接回已有网络时，改用
``scripts/pcb_multilayer_router.py``。
"""

import heapq
import json
import math
import sys

STEP = 5.0
CLEARANCE = 6.5
TRACE_W = 8.0

DIRS = [
    (1, 0), (1, 1), (0, 1), (-1, 1),
    (-1, 0), (-1, -1), (0, -1), (1, -1),
]


def pad_bbox(pad):
    xmin, ymin, xmax, ymax = pad["x"], pad["y"], pad["x"], pad["y"]
    shape = pad.get("pad", ["RECT", 20, 20, 0])
    w, h = float(shape[1]), float(shape[2])
    # 系统库圆形通孔可能返回 ["ELLIPSE", 1.7, 66.9]，1.7 是枚举码而非宽度
    if int(pad.get("layer", 1)) == 12 and (w < 10.0 or h < 10.0):
        w = h = max(w, h, 63.0)
    if abs((float(shape[3] if len(shape) > 3 else 0) % 180) - 90) < 1:
        w, h = h, w
    return xmin - w / 2, ymin - h / 2, xmax + w / 2, ymax + h / 2


def pt_seg_dist(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def seg_rect_dist(x1, y1, x2, y2, xmin, ymin, xmax, ymax):
    if (xmin <= x1 <= xmax and ymin <= y1 <= ymax) or (
        xmin <= x2 <= xmax and ymin <= y2 <= ymax
    ):
        return 0.0
    edges = [
        (xmin, ymin, xmax, ymin),
        (xmax, ymin, xmax, ymax),
        (xmax, ymax, xmin, ymax),
        (xmin, ymax, xmin, ymin),
    ]
    return min(pt_seg_dist(x1, y1, *e) for e in edges)


def grid_point_inside_pad(pad):
    xmin, ymin, xmax, ymax = pad_bbox(pad)
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    gx, gy = round(cx / STEP), round(-cy / STEP)
    best = None
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            nx, ny = gx + dx, gy + dy
            x, y = nx * STEP, -ny * STEP
            if xmin <= x <= xmax and ymin <= y <= ymax:
                d = math.hypot(x - cx, y - cy)
                if best is None or d < best[0]:
                    best = (d, nx, ny)
    if best is None:
        raise RuntimeError("焊盘内找不到网格点")
    return best[1], best[2]


def simplify(points):
    if len(points) <= 2:
        return points
    out = [points[0]]
    for p in points[1:]:
        if len(out) >= 2:
            ax, ay = out[-1][0] - out[-2][0], out[-1][1] - out[-2][1]
            bx, by = p[0] - out[-1][0], p[1] - out[-1][1]
            if abs(ax * by - ay * bx) < 1e-6 and (ax * bx + ay * by) > 0:
                out[-1] = p
                continue
        out.append(p)
    return out


def route_net(data):
    board = data["board"]
    width, height = float(board["width_mil"]), float(board["height_mil"])
    net = data["net"]
    pads = data["pads"]
    net_pads = [p for p in pads if p.get("net") == net]
    if len(net_pads) < 2:
        raise ValueError("目标网络至少需要两个焊盘")
    start_pad, target_pad = net_pads[0], net_pads[1]
    layer = start_pad.get("layer", 1)
    if target_pad.get("layer", 1) != layer:
        raise ValueError("模板仅支持两个同层焊盘；跨层请增加 via 状态")

    gw = int(width / STEP) + 1
    gh = int(height / STEP) + 1
    blocked = bytearray(gw * gh)

    def idx(gx, gy):
        return gy * gw + gx

    for gy in range(gh):
        y = -gy * STEP
        for gx in range(gw):
            x = gx * STEP
            if x < 20 or x > width - 20 or y > -20 or y < -height + 20:
                blocked[idx(gx, gy)] = 1

    inflate = TRACE_W / 2 + CLEARANCE
    for pad in pads:
        if pad.get("net") == net or pad.get("layer", layer) != layer:
            continue
        xmin, ymin, xmax, ymax = pad_bbox(pad)
        gx0 = max(0, int(math.floor((xmin - inflate) / STEP)))
        gx1 = min(gw - 1, int(math.ceil((xmax + inflate) / STEP)))
        gy0 = max(0, int(math.floor(-(ymax + inflate) / STEP)))
        gy1 = min(gh - 1, int(math.ceil(-(ymin - inflate) / STEP)))
        for gy in range(gy0, gy1 + 1):
            y = -gy * STEP
            for gx in range(gx0, gx1 + 1):
                x = gx * STEP
                if seg_rect_dist(x, y, x, y, xmin, ymin, xmax, ymax) <= inflate:
                    blocked[idx(gx, gy)] = 1

    sx, sy = grid_point_inside_pad(start_pad)
    tx, ty = grid_point_inside_pad(target_pad)
    blocked[idx(sx, sy)] = 0
    blocked[idx(tx, ty)] = 0

    pq = []
    dist = {}
    parent = {}
    st0 = (sx, sy, -1)
    dist[st0] = 0
    heapq.heappush(pq, (0, 0, st0))
    found = None

    while pq:
        _, cost, state = heapq.heappop(pq)
        if cost > dist.get(state, 1e18):
            continue
        gx, gy, prev_dir = state
        if (gx, gy) == (tx, ty):
            found = state
            break
        for ndir, (dx, dy) in enumerate(DIRS):
            if prev_dir != -1:
                diff = abs(((ndir - prev_dir + 4) % 8) - 4)
                if diff > 1:
                    continue
            nx, ny = gx + dx, gy + dy
            if not (0 <= nx < gw and 0 <= ny < gh):
                continue
            if blocked[idx(nx, ny)]:
                continue
            if dx and dy and (
                blocked[idx(gx + dx, gy)] or blocked[idx(gx, gy + dy)]
            ):
                continue
            step_cost = 10 if dx == 0 or dy == 0 else 14
            if prev_dir != -1 and ndir != prev_dir:
                step_cost += 2
            ncost = cost + step_cost
            nstate = (nx, ny, ndir)
            if ncost < dist.get(nstate, 1e18):
                dist[nstate] = ncost
                parent[nstate] = state
                heuristic = max(abs(nx - tx), abs(ny - ty)) * 10
                heapq.heappush(pq, (ncost + heuristic, ncost, nstate))

    if found is None:
        raise RuntimeError("A* 未找到路径")

    path = []
    cur = found
    while cur is not None:
        path.append(cur)
        cur = parent.get(cur)
    path.reverse()
    points = [(gx * STEP, -gy * STEP) for gx, gy, _ in path]
    points = simplify(points)
    segments = [
        {
            "net": net,
            "layer": layer,
            "sx": a[0],
            "sy": a[1],
            "ex": b[0],
            "ey": b[1],
            "w": TRACE_W,
        }
        for a, b in zip(points, points[1:])
    ]
    return {"tracks": segments}


def main():
    if len(sys.argv) != 3:
        print("usage: pcb_astar_router_template.py input.json output.json", file=sys.stderr)
        raise SystemExit(2)
    with open(sys.argv[1], encoding="utf-8") as f:
        data = json.load(f)
    result = route_net(data)
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"tracks={len(result['tracks'])}")


if __name__ == "__main__":
    main()
