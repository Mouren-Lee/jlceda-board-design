"""Case 2: STM32F103C8T6 minimum core board regression snapshot."""
import sys

from common import FIXTURES, load_fixture, run_geom, run_offline_drc, run_score


def main():
    fixture = FIXTURES / "stm32f103c8t6_minsys_snapshot.json"
    snapshot = load_fixture(fixture.name)
    assert snapshot["source"]["project"].endswith("STM32F103C8T6_MinSys.eprj2")
    counts = snapshot["counts"]
    assert counts["components"] == 53
    assert counts["pads"] == 217
    assert counts["tracks"] == 361
    assert counts["vias"] == 61
    assert counts["nets"] == 62
    layer_ids = {layer["id"] for layer in snapshot["layers"]}
    assert {1, 2, 15, 16}.issubset(layer_ids)

    geom_code, geom = run_geom(fixture)
    assert geom_code == 1
    assert geom["passed"] is False
    assert geom["summary"]["total_errors"] == 1
    assert geom["summary"]["hole_to_hole_violations"] == 1
    assert geom["summary"]["clearance_violations"] == 0
    assert geom["summary"]["pour_20h_violations"] == 0

    drc = run_offline_drc(fixture)
    assert drc["count"] == 0

    score_code, score = run_score(fixture)
    assert score_code == 0
    assert score["score"] == 74.27
    assert score["grade"] == "B"
    assert score["geometry"]["total_errors"] == 5
    assert score["metrics"]["routed_nets"] == 50
    assert score["metrics"]["unrouted_nets"] == 12

    print(
        "PASS case_stm32f103c8t6_minsys: "
        "components=53 pads=217 tracks=361 vias=61 nets=62 "
        "geometry_6mil=1(h2h=1) offline_drc=0 score=74.27/B "
        "geometry_6p5mil=5"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
