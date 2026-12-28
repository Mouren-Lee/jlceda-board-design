"""Case 3: AT32F407RCT7 minimum core board 4-layer and 20H case."""
import sys

from common import FIXTURES, load_fixture, run_geom, run_offline_drc, run_score


def main():
    fixture = FIXTURES / "at32f407rct7_minsys_snapshot.json"
    snapshot = load_fixture(fixture.name)
    assert snapshot["source"]["project"] == "AT32F407RCT7_MinSys"
    counts = snapshot["counts"]
    assert counts["components"] == 12
    assert counts["pads"] == 35
    assert counts["tracks"] == 14
    assert counts["vias"] == 4
    assert counts["nets"] == 13
    assert len(snapshot["pours"]) == 2
    layer_ids = {layer["id"] for layer in snapshot["layers"]}
    assert {1, 2, 15, 16}.issubset(layer_ids)

    geom_code, geom = run_geom(fixture)
    assert geom_code == 0
    assert geom["passed"] is True
    assert geom["summary"]["total_errors"] == 0
    assert geom["summary"]["pour_20h_violations"] == 0

    drc = run_offline_drc(fixture)
    assert drc["count"] == 0

    score_code, score = run_score(fixture)
    assert score_code == 0
    assert score["score"] == 94.17
    assert score["grade"] == "A"
    assert score["geometry"]["total_errors"] == 0
    assert score["metrics"]["routed_nets"] == 13
    assert score["metrics"]["unrouted_nets"] == 0

    print(
        "PASS case_at32f407rct7_minsys: "
        "components=12 pads=35 tracks=14 vias=4 nets=13 pours=2 "
        "geometry_errors=0 20h_errors=0 offline_drc=0 score=94.17/A"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
