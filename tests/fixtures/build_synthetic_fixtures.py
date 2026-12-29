"""Regenerate the deterministic AT32F407RCT7 synthetic snapshot."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def component(component_id, designator, name, layer, x, y, pad_ids):
    return {
        "id": component_id,
        "designator": designator,
        "name": name,
        "layer": layer,
        "x": x,
        "y": y,
        "rotation": 0,
        "locked": False,
        "pad_ids": pad_ids,
    }


def pad(pad_id, designator, net, layer, x, y, width=20, height=30, shape="RECT", rotation=0):
    return {
        "id": pad_id,
        "d": designator,
        "net": net,
        "layer": layer,
        "x": x,
        "y": y,
        "w": width,
        "h": height,
        "rot": rotation,
        "shape": shape,
        "pad_number": pad_id.split(".")[-1],
    }


def build_minsys(name, width, height, four_layer):
    pads = []
    components = []
    mcu_pads = []
    mcu_nets = ["+3V3", "GND", "OSC_IN", "OSC_OUT", "SWDIO", "SWCLK", "NRST", "BOOT0"]
    for index, net in enumerate(mcu_nets, start=1):
        pad_id = f"U1.{index}"
        mcu_pads.append(pad_id)
        pads.append(
            pad(
                pad_id,
                "U1",
                net,
                1,
                480 if index % 2 else 580,
                -880 - 80 * ((index - 1) // 2),
            )
        )
    components.append(component("comp-u1", "U1", "MCU", 1, 530, -1000, mcu_pads))

    for designator, x, y, net_a, net_b in (
        ("Y1", 300, -900, "OSC_IN", "OSC_OUT"),
        ("Y2", 800, -900, "PC14", "PC15"),
    ):
        pad_ids = [f"{designator}.1", f"{designator}.2"]
        pads.extend(
            [
                pad(pad_ids[0], designator, net_a, 1, x - 30, y, 18, 30),
                pad(pad_ids[1], designator, net_b, 1, x + 30, y, 18, 30),
            ]
        )
        components.append(
            component(f"comp-{designator.lower()}", designator, "Crystal", 1, x, y, pad_ids)
        )

    for designator, x, y, net_a, net_b in (
        ("C1", 300, -780, "OSC_IN", "GND"),
        ("C2", 300, -1020, "OSC_OUT", "GND"),
        ("C3", 800, -780, "PC14", "GND"),
        ("C4", 800, -1020, "PC15", "GND"),
        ("C5", 650, -900, "+3V3", "GND"),
        ("C6", 650, -1100, "+3V3", "GND"),
    ):
        pad_ids = [f"{designator}.1", f"{designator}.2"]
        pads.extend(
            [
                pad(pad_ids[0], designator, net_a, 1, x - 20, y, 20, 30),
                pad(pad_ids[1], designator, net_b, 1, x + 20, y, 20, 30),
            ]
        )
        components.append(
            component(f"comp-{designator.lower()}", designator, "Capacitor", 1, x, y, pad_ids)
        )

    ldo_pads = ["U2.1", "U2.2", "U2.3"]
    pads.extend(
        [
            pad(ldo_pads[0], "U2", "+5V", 1, 500, -300),
            pad(ldo_pads[1], "U2", "+3V3", 1, 530, -300),
            pad(ldo_pads[2], "U2", "GND", 1, 560, -300),
        ]
    )
    components.append(component("comp-u2", "U2", "LDO", 1, 530, -300, ldo_pads))

    for designator, x, y, netlist in (
        ("J1", 200, -1500, ["+3V3", "SWDIO", "SWCLK", "GND"]),
        ("J2", 900, -1700, ["+5V", "GND", "PA0", "PA1"]),
    ):
        pad_ids = []
        for index, net in enumerate(netlist, start=1):
            pad_id = f"{designator}.{index}"
            pad_ids.append(pad_id)
            pads.append(pad(pad_id, designator, net, 1, x + 80 * (index - 1), y, 18, 30))
        components.append(
            component(f"comp-{designator.lower()}", designator, "Header", 1, x + 120, y, pad_ids)
        )

    tracks = [
        {"id": "t1", "net": "+3V3", "layer": 1, "x1": 150, "y1": -1900, "x2": 250, "y2": -1800, "width": 20},
        {"id": "t2", "net": "+3V3", "layer": 1, "x1": 250, "y1": -1800, "x2": 350, "y2": -1800, "width": 20},
        {"id": "t3", "net": "GND", "layer": 2, "x1": 150, "y1": -1950, "x2": 350, "y2": -1950, "width": 20},
        {"id": "t4", "net": "SWDIO", "layer": 1, "x1": 150, "y1": -1700, "x2": 350, "y2": -1700, "width": 10},
        {"id": "t5", "net": "SWCLK", "layer": 1, "x1": 150, "y1": -1650, "x2": 350, "y2": -1650, "width": 10},
    ]
    routed_nets = {track["net"] for track in tracks}
    all_nets = sorted({item["net"] for item in pads} | routed_nets)
    for index, net in enumerate(net for net in all_nets if net not in routed_nets):
        y = -1600 - 30 * index
        tracks.append(
            {
                "id": f"rt-{index}",
                "net": net,
                "layer": 2,
                "x1": 450,
                "y1": y,
                "x2": 650,
                "y2": y,
                "width": 10,
            }
        )

    vias = [
        {
            "id": f"v{index}",
            "net": "GND",
            "x": x,
            "y": y,
            "outer_dia": 24,
            "drill_dia": 12,
        }
        for index, (x, y) in enumerate(
            [(50, -50), (width - 50, -50), (50, -height + 50), (width - 50, -height + 50)],
            start=1,
        )
    ]

    layers = [
        {"id": 1, "name": "Top Layer", "type": "SIGNAL", "layerStatus": 1},
        {"id": 2, "name": "Bottom Layer", "type": "SIGNAL", "layerStatus": 1},
    ]
    pours = []
    if four_layer:
        layers.extend(
            [
                {"id": 15, "name": "Inner1", "type": "SIGNAL", "layerStatus": 1},
                {"id": 16, "name": "Inner2", "type": "SIGNAL", "layerStatus": 1},
            ]
        )
        pours = [
            {
                "id": "p1",
                "layer": 15,
                "name": "GND",
                "net": "GND",
                "polygon": ["R", 40, -40, width - 80, height - 80, 0, 0],
            },
            {
                "id": "p2",
                "layer": 16,
                "name": "+3V3",
                "net": "+3V3",
                "polygon": ["R", 40, -40, width - 80, height - 80, 0, 0],
            },
        ]

    payload = {
        "schema": "jlceda-pcb-snapshot-v1",
        "source": {"project": name},
        "board": {"uuid": "synthetic", "name": name},
        "components": components,
        "pads": pads,
        "tracks": tracks,
        "vias": vias,
        "layers": layers,
        "nets": [{"net": net, "length": 0} for net in all_nets],
        "outline": [{"id": "outline", "layer": 11, "polygon": ["R", 0, 0, width, height, 0, 0]}],
        "pours": pours,
    }
    payload["counts"] = {
        "tracks": len(tracks),
        "vias": len(vias),
        "pads": len(pads),
        "components": len(components),
        "layers": len(layers),
        "nets": len(all_nets),
        "outline": 1,
    }
    return payload


def main():
    fixtures = {
        "at32f407rct7_minsys_snapshot.json": build_minsys(
            "AT32F407RCT7_MinSys", 1378, 2362, True
        ),
    }
    for filename, payload in fixtures.items():
        path = HERE / filename
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
