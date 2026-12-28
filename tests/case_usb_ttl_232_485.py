"""Case 1: USB-to-TTL/RS-485/RS-232 board regression snapshot."""
import sys

from common import FIXTURES, load_fixture, run_geom, run_offline_drc, run_score


def main():
    fixture = FIXTURES / "usb_ttl_232_485_snapshot.json"
    snapshot = load_fixture(fixture.name)
    assert snapshot["source"]["project"].endswith("USB_TTL_232_485.eprj2")
    counts = snapshot["counts"]
    assert counts["components"] == 58
    assert counts["pads"] == 189
    assert counts["tracks"] == 463
    assert counts["vias"] == 138
    assert counts["nets"] == 38

    geom_code, geom = run_geom(fixture)
    assert geom_code == 1, "the real USB snapshot has known angle findings"
    assert geom["summary"]["total_errors"] == 16
    assert geom["summary"]["right_angles_85_95"] == 13
    assert geom["summary"]["acute_angles_lt_85"] == 3
    assert geom["summary"]["non_oct"] == 0
    assert geom["summary"]["clearance_violations"] == 0

    drc = run_offline_drc(fixture)
    assert drc["count"] == 0

    score_code, score = run_score(fixture)
    assert score_code == 0
    assert score["score"] == 59.17
    assert score["grade"] == "C"
    assert score["metrics"]["routed_nets"] == 38
    assert score["metrics"]["unrouted_nets"] == 0

    print(
        "PASS case_usb_ttl_232_485: "
        "components=58 pads=189 tracks=463 vias=138 nets=38 "
        "geometry_errors=16 offline_drc=0 score=59.17/C"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
