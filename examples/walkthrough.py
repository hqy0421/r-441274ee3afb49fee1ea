"""Exercise a running ToneProof HTTP service with the included measurements."""

import argparse
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path


FIXTURES = Path(__file__).resolve().parent
REVISIONS = "/sessions/blackbox/revisions"
GAPPED = "/sessions/gapped/revisions"
LOW_PROBES = [
    {"hz": 250, "cycles": 50, "level": 0.35},
    {"hz": 500, "cycles": 100, "level": 0.35},
]


def request(http, method, path, expected, fixture=None):
    body = (FIXTURES / fixture).read_bytes() if fixture else None
    http.request(method, path, body, {"Content-Type": "application/json"})
    response = http.getresponse()
    data = response.read()
    if response.status != expected:
        raise RuntimeError(f"{method} {path}: expected {expected}, got {response.status} {data[:250]!r}")
    return data


def post_json(http, path, payload, expected):
    http.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
    response = http.getresponse()
    data = response.read()
    if response.status != expected:
        raise RuntimeError(f"POST {path}: expected {expected}, got {response.status} {data[:250]!r}")
    return json.loads(data)


def run_gapped(http, out):
    """The low-frequency-only cabinet: coverage block, mute exemption story, limited table."""
    request(http, "POST", "/sessions", 201, "gapped.json")
    request(http, "POST", GAPPED, 201, "corrected.json")

    blocked = json.loads(request(http, "POST", GAPPED + "/1/release", 409))
    gaps = blocked["report"]["gaps"]
    assert len(gaps) == 1, gaps
    gap = gaps[0]
    assert (gap["seat"], gap["hz"], gap["output"], gap["reliable"]) == (
        "front", 1000, "left", [20, 500]), gap
    high_point = blocked["report"]["seats"][0]["points"][2]
    assert high_point["hz"] == 1000 and high_point["pass"] is True and high_point["covered"] is False
    print(f"Gapped session blocked on release: front/left at 1000 Hz is outside its own "
          f"reliable band {gap['reliable']} (numeric calibration still agrees; the missing high "
          f"band is a gap, not zero).")

    limited = post_json(http, GAPPED + "/1/limited-table", {"band": [250, 500]}, 200)
    assert limited["approved_band"] == [250, 500] and limited["session"] == "gapped"
    (out / "limited-250-500.json").write_text(
        json.dumps(limited, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    downloaded = json.loads(request(http, "GET", GAPPED + "/1/limited-table?band=250-500", 200))
    assert downloaded == limited
    (out / "low-probes.json").write_text(
        json.dumps(LOW_PROBES, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Issued and downloaded the separate limited table approved for 250-500 Hz: "
          f"{out / 'limited-250-500.json'}")

    refused = post_json(http, GAPPED + "/1/limited-table", {"band": [250, 1000]}, 409)
    blocker = refused["blockers"][0]
    assert (blocker["seat"], blocker["hz"]) == ("front", 1000)
    assert blocker["gaps"][0]["output"] == "left"
    print("A 250-1000 Hz limited table was explicitly refused with the front/left 1000 Hz "
          "coverage blocker (no clamping, no silent zero).")

    muted_plan = json.loads((FIXTURES / "corrected.json").read_text(encoding="utf-8"))
    muted_plan["channels"][0]["bands"] = [[250, 500]]  # mute front/left at 1000 Hz
    http.request("POST", GAPPED, json.dumps(muted_plan), {"Content-Type": "application/json"})
    response = http.getresponse()
    assert response.status == 201, response.read()[:250]
    muted_report = json.loads(request(http, "GET", GAPPED + "/2/report", 200))
    assert muted_report["gaps"] == []
    print("Revision 2 mutes front/left at 1000 Hz: the muted terminal is exempt and the "
          "coverage gate is empty (the remaining numeric mismatch is reported separately).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--out", type=Path, default=Path("output"))
    parser.add_argument("--gapped", action="store_true",
                        help="also run the reliable-band gap and limited-table scenario")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    with closing(HTTPConnection("127.0.0.1", args.port, timeout=15)) as http:
        request(http, "POST", "/sessions", 201, "session.json")
        request(http, "POST", REVISIONS, 201, "draft.json")
        bad = json.loads(request(http, "POST", REVISIONS + "/1/release", 409))
        request(http, "GET", REVISIONS + "/1/table", 409)
        print(f"Draft blocked. Front seat, 250 Hz error: {bad['report']['seats'][0]['points'][0]['error']:.3f}")
        request(http, "POST", REVISIONS, 201, "corrected.json")
        good = json.loads(request(http, "GET", REVISIONS + "/2/report", 200))
        request(http, "POST", REVISIONS + "/2/release", 200)
        assert good["pass"] and len(good["seats"]) == 2
        print("Published revision 2 after both seats passed all three probes.")
        paths = {
            "draft-front.wav": REVISIONS + "/1/seats/front/actual.wav",
            "corrected-front.wav": REVISIONS + "/2/seats/front/actual.wav",
            "reference-front.wav": REVISIONS + "/2/seats/front/reference.wav",
            "table.json": REVISIONS + "/2/table",
        }
        for filename, route in paths.items():
            (args.out / filename).write_bytes(request(http, "GET", route, 200))
        if args.gapped:
            run_gapped(http, args.out)


if __name__ == "__main__":
    main()
