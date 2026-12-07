"""Reliable per-seat/per-output bands, coverage-gated release and limited tables."""

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_workflow import fixture, samples
import test_workflow

from toneproof.audition import evaluation
from toneproof.calibration import read_plan
from toneproof.exchange import make_table, read_table, synthesize
from toneproof.measurement import Invalid, read_session


GROOT = "/sessions/gapped/revisions"
ROOT = "/sessions/blackbox/revisions"
RATE = 8000
OUTPUTS = ["left", "right", "fill"]
LOW_PROBES = [
    {"hz": 250, "cycles": 50, "level": 0.35},
    {"hz": 500, "cycles": 100, "level": 0.35},
]


def gapped_measurement():
    """The shipped gapped example: front/left was captured reliably only to 500 Hz."""
    return fixture("gapped")


def corrected_plan():
    return fixture("corrected")


class ReliableBandTest(unittest.TestCase):
    setUp = test_workflow.WorkflowTest.setUp
    start_server = test_workflow.WorkflowTest.start_server
    request = test_workflow.WorkflowTest.request

    def seed_gapped(self):
        self.request("POST", "/sessions", 201, gapped_measurement())
        self.request("POST", GROOT, 201, corrected_plan())

    def test_band_is_recorded_per_cell_and_never_borrowed(self):
        self.request("POST", "/sessions", 201, fixture("session"))
        self.request("POST", "/sessions", 201, gapped_measurement())
        stored = self.request("GET", "/sessions/gapped", 200)
        front_left = next(r for s in stored["seats"] if s["id"] == "front"
                          for r in s["responses"] if r["output"] == "left")
        side_left = next(r for s in stored["seats"] if s["id"] == "side"
                         for r in s["responses"] if r["output"] == "left")
        self.assertEqual(front_left["reliable"], [20, 500])
        self.assertEqual(side_left["reliable"], [20, 3999])
        blackbox = self.request("GET", "/sessions/blackbox", 200)
        self.assertEqual(
            next(r for s in blackbox["seats"] if s["id"] == "front"
                 for r in s["responses"] if r["output"] == "left")["reliable"],
            [20, 3999],
        )

        self.request("POST", GROOT, 201, corrected_plan())
        report = self.request("GET", GROOT + "/1/report", 200)
        front = report["seats"][0]
        self.assertEqual(front["id"], "front")
        point = next(p for p in front["points"] if p["hz"] == 1000)
        coverage = {row["output"]: row for row in point["coverage"]}
        self.assertTrue(coverage["left"]["enabled"])
        self.assertFalse(coverage["left"]["covered"])
        self.assertTrue(coverage["left"]["blocking"])
        self.assertEqual(coverage["left"]["reliable"], [20, 500])
        self.assertFalse(coverage["right"]["enabled"])  # right band stops at 500
        self.assertFalse(coverage["right"]["blocking"])
        self.assertTrue(coverage["fill"]["covered"])
        self.assertEqual(report["gaps"], [
            {"seat": "front", "hz": 1000, "output": "left", "reliable": [20, 500]},
        ])
        side_point = next(p for s in report["seats"] if s["id"] == "side"
                         for p in s["points"] if p["hz"] == 1000)
        self.assertTrue(all(not row["blocking"] for row in side_point["coverage"]))

    def test_release_blocks_on_enabled_gap_but_muted_terminal_is_exempt(self):
        self.seed_gapped()
        blocked = self.request("POST", GROOT + "/1/release", 409)
        self.assertIn("coverage gap", blocked["error"])
        self.assertEqual(len(blocked["report"]["gaps"]), 1)
        high = blocked["report"]["seats"][0]["points"][2]
        self.assertEqual(high["hz"], 1000)
        self.assertTrue(high["pass"])       # complex calibration itself still agrees
        self.assertFalse(high["covered"])   # but the capture cannot support it

        # New revision mutes the front/left terminal at 1000 Hz (band ends at 500).
        muted = copy.deepcopy(corrected_plan())
        muted["channels"][0]["bands"] = [[250, 500]]
        self.request("POST", GROOT, 201, muted)
        report = self.request("GET", GROOT + "/2/report", 200)
        self.assertEqual(report["gaps"], [])
        high = next(p for p in report["seats"][0]["points"] if p["hz"] == 1000)
        left = next(row for row in high["coverage"] if row["output"] == "left")
        self.assertFalse(left["enabled"])
        self.assertFalse(left["blocking"])

        # The muted terminal is not a coverage blocker; the numeric mismatch that
        # remains (fill alone cannot reproduce the 1000 Hz target) is a normal fail.
        blocked_again = self.request("POST", GROOT + "/2/release", 409)
        self.assertEqual(blocked_again["error"], "reference mismatch")
        self.assertEqual(blocked_again["report"]["gaps"], [])
        self.request("GET", GROOT + "/2/table", 409)

    def test_limited_table_for_clean_band_and_offline_rejection(self):
        self.seed_gapped()
        issued = self.request("POST", GROOT + "/1/limited-table", 200, {"band": [250, 500]})
        self.assertEqual(issued["format"], "toneproof-table/v1")
        self.assertEqual(issued["approved_band"], [250, 500])
        self.assertEqual(issued["channels"], corrected_plan()["channels"])
        self.assertEqual(issued["session"], "gapped")
        self.assertEqual(issued["revision"], 1)

        stored = self.request("GET", GROOT + "/1/limited-table?band=250-500", 200)
        self.assertEqual(stored, issued)
        repeat = self.request("POST", GROOT + "/1/limited-table", 200, {"band": [250, 500]})
        self.assertEqual(repeat, issued)

        # The wider band that includes the missing 1000 Hz capture is refused.
        refused = self.request("POST", GROOT + "/1/limited-table", 409, {"band": [250, 1000]})
        self.assertEqual(refused["band"], [250, 1000])
        blocker = refused["blockers"][0]
        self.assertEqual((blocker["seat"], blocker["hz"]), ("front", 1000))
        self.assertEqual(blocker["gaps"][0]["output"], "left")
        self.assertTrue(refused["report"]["gaps"])
        self.request("GET", GROOT + "/1/limited-table?band=250-1000", 409)

        # Malformed band requests are 400.
        for body in ({"band": [500, 250]}, {"band": [20, 99999]}, {"band": "x"},
                     {}, {"band": [250, 500], "approved_band": [250, 500]}, [250]):
            self.request("POST", GROOT + "/1/limited-table", 400, body)

        # The issued table renders inside its approved band ...
        table = read_table(issued)
        probes = read_probes_safe(LOW_PROBES, RATE)
        params, frames = samples(synthesize(table, probes))
        self.assertEqual(params, (RATE, 3, 3200, 2))
        self.assertNotEqual(frames[:3], [0, 0, 0])
        # ... and refuses any offline probe beyond the核准频段.
        with self.assertRaises(Invalid) as caught:
            synthesize(table, read_probes_safe(fixture("probes"), RATE))
        self.assertIn("approved band", str(caught.exception))
        self.assertIn("核准频段", str(caught.exception))

        # The desk offline endpoints enforce the same contract over HTTP.
        self.request("POST", "/desk/offline/render", 400,
                     {"table": issued, "probes": fixture("probes"), "output": None})
        self.request("POST", "/desk/offline/workbook", 400,
                     {"table": issued, "probes": fixture("probes")})
        rendered = self.request("POST", "/desk/offline/render", 200,
                                 {"table": issued, "probes": LOW_PROBES, "output": "right"})
        self.assertEqual(samples(rendered)[0][:2], (RATE, 1))

        # The release endpoint also accepts a band body as the limited issuance.
        envelope = self.request("POST", GROOT + "/1/release", 200, {"band": [250, 500]})
        self.assertTrue(envelope["released"])
        self.assertEqual(envelope["limited_band"], [250, 500])
        self.assertEqual(envelope["table"]["approved_band"], [250, 500])

    def test_limited_table_cli_rejects_out_of_band_probes(self):
        self.seed_gapped()
        issued = self.request("POST", GROOT + "/1/limited-table", 200, {"band": [250, 500]})
        directory = Path(tempfile.mkdtemp(prefix="toneproof-band-cli-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        table_path = directory / "limited.json"
        table_path.write_text(json.dumps(issued), encoding="utf-8")
        low_path = directory / "low-probes.json"
        low_path.write_text(json.dumps(LOW_PROBES), encoding="utf-8")
        out_path = directory / "electrical.wav"
        root = Path(__file__).resolve().parents[1]
        env = {**os.environ, "PYTHONPATH": str(root)}

        bad = subprocess.run(
            [sys.executable, "-B", "-m", "toneproof.exchange",
             str(table_path), str(root / "examples" / "probes.json"), str(out_path)],
            cwd=root, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(bad.returncode, 1)
        self.assertIn("approved band", bad.stderr)
        self.assertFalse(out_path.exists())

        good = subprocess.run(
            [sys.executable, "-B", "-m", "toneproof.exchange",
             str(table_path), str(low_path), str(out_path)],
            cwd=root, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(good.returncode, 0, good.stderr)
        params, _frames = samples(out_path.read_bytes())
        self.assertEqual(params, (RATE, 3, 3200, 2))

    def test_limited_table_persists_across_server_restart(self):
        self.seed_gapped()
        issued = self.request("POST", GROOT + "/1/limited-table", 200, {"band": [250, 500]})
        self.server = self.start_server(self.database)
        again = self.request("GET", GROOT + "/1/limited-table?band=250-500", 200)
        self.assertEqual(again, issued)
        self.request("GET", GROOT + "/1/limited-table?band=500-1000", 409)

    def test_desk_coverage_endpoint_is_cell_local(self):
        self.request("POST", "/sessions", 201, gapped_measurement())
        coverage = self.request("GET", "/desk/sessions/gapped/coverage", 200)
        self.assertEqual(len(coverage["cells"]), 6)
        cell = next(c for c in coverage["cells"] if c["seat"] == "front" and c["output"] == "left")
        self.assertEqual(cell["reliable"], [20, 500])
        self.assertEqual([p["covered"] for p in cell["probes"]], [True, True, False])
        other = next(c for c in coverage["cells"] if c["seat"] == "side" and c["output"] == "left")
        self.assertTrue(all(p["covered"] for p in other["probes"]))

        overview = self.request("GET", "/desk/sessions/gapped/overview", 200)
        matrix_cell = next(r for r in overview["matrix"]
                           if r["seat"] == "front" and r["output"] == "left")
        self.assertEqual(matrix_cell["reliable"], [20, 500])
        impulse = self.request("GET", "/desk/sessions/gapped/impulse?seat=front&output=left", 200)
        self.assertEqual(impulse["reliable"], [20, 500])
        self.assertEqual([row["covered"] for row in impulse["transfer"]], [True, True, False])

    def test_reliable_validation_and_legacy_default(self):
        session = fixture("session")
        self.assertEqual(read_session(copy.deepcopy(session))["id"], "blackbox")

        wrapped = copy.deepcopy(session)
        wrapped["seats"][0]["responses"][0]["reliable"] = [[20, 500]]
        parsed = read_session(wrapped)
        self.assertEqual(parsed["seats"][0]["responses"][0]["reliable"], [20, 500])

        bad_order = copy.deepcopy(session)
        bad_order["seats"][0]["responses"][0]["reliable"] = [500, 250]
        with self.assertRaises(Invalid):
            read_session(bad_order)

        bad_edge = copy.deepcopy(session)
        bad_edge["seats"][0]["responses"][0]["reliable"] = [20, 99999]
        with self.assertRaises(Invalid):
            read_session(bad_edge)

        legacy = copy.deepcopy(session)
        del legacy["seats"][0]["responses"][0]["reliable"]
        parsed_legacy = read_session(legacy)
        self.assertEqual(parsed_legacy["seats"][0]["responses"][0]["reliable"], [20, 3999])
        plan = read_plan(corrected_plan(), OUTPUTS, RATE)
        report = evaluation(parsed_legacy, plan)
        self.assertTrue(report["pass"])
        self.assertEqual(report["gaps"], [])

        table = make_table({"id": "blackbox", "rate": RATE, "outputs": OUTPUTS}, 1, plan, [250, 500])
        round_trip = read_table(copy.deepcopy(table))
        self.assertEqual(round_trip["approved_band"], [250, 500])
        with self.assertRaises(Invalid):
            read_table(dict(copy.deepcopy(table), approved_band=[1000, 250]))
        unrestricted = make_table({"id": "blackbox", "rate": RATE, "outputs": OUTPUTS}, 1, plan)
        self.assertNotIn("approved_band", read_table(copy.deepcopy(unrestricted)))

    def test_full_blackbox_release_still_publishes_with_full_bands(self):
        self.request("POST", "/sessions", 201, fixture("session"))
        self.request("POST", ROOT, 201, corrected_plan())
        self.request("POST", ROOT + "/1/release", 200)
        table = self.request("GET", ROOT + "/1/table", 200)
        self.assertNotIn("approved_band", table)
        synthesized = synthesize(read_table(table), read_probes_safe(fixture("probes"), RATE))
        self.assertEqual(samples(synthesized)[0], (RATE, 3, 4800, 2))


def read_probes_safe(raw, rate):
    from toneproof.measurement import read_probes
    return read_probes(copy.deepcopy(raw), rate)


if __name__ == "__main__":
    unittest.main()
