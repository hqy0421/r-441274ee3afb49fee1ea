"""Compare and render the actual response and reference for each seat."""

from toneproof.acoustics import phasor, render_wav, transfer
from toneproof.calibration import drive
from toneproof.measurement import reliable_default


def evaluation(session, plan, seat_id=None):
    rate = session["rate"]
    channels = plan["channels"]
    drives = {p["hz"]: [drive(c, p["hz"], rate) for c in channels] for p in session["probes"]}
    seats = []
    gaps = []
    for seat in session["seats"]:
        if seat_id is not None and seat["id"] != seat_id:
            continue
        points = score_seat(seat, drives, rate)
        seat_gaps = [
            {"seat": seat["id"], "hz": point["hz"], "output": row["output"],
             "reliable": row["reliable"]}
            for point in points for row in point["coverage"] if row["blocking"]
        ]
        gaps.extend(seat_gaps)
        seats.append({"id": seat["id"], "points": points,
                       "pass": all(p["pass"] and p["covered"] for p in points),
                       "gaps": seat_gaps})
    return {"seats": seats, "pass": all(s["pass"] for s in seats), "gaps": gaps}


def score_seat(seat, drives, rate):
    points = []
    reliable = {
        response["output"]: response.get("reliable") or reliable_default(rate)
        for response in seat["responses"]
    }
    for target in seat["reference"]:
        hz = target["hz"]
        contributions = {}
        coverage = []
        for response, coefficient in zip(seat["responses"], drives[hz], strict=True):
            output = response["output"]
            contributions[output] = coefficient * transfer(response["taps"], hz, rate)
            band = reliable[output]
            enabled = abs(coefficient) > 0.0
            covered = band[0] <= hz <= band[1]
            coverage.append({
                "output": output,
                "reliable": list(band),
                "enabled": enabled,
                "covered": covered,
                "blocking": enabled and not covered,
            })
        actual = sum(contributions.values(), 0j)
        reference = target["gain"] * phasor(hz, target["at"], rate)
        error = abs(actual - reference)
        points.append({
            "hz": hz, "actual": pair(actual), "reference": pair(reference),
            "contributions": {output: pair(c) for output, c in contributions.items()},
            "error": error, "tolerance": target["tolerance"],
            "pass": error <= target["tolerance"] + 1e-12,
            "coverage": coverage,
            "covered": not any(row["blocking"] for row in coverage),
            "gap_outputs": [row["output"] for row in coverage if row["blocking"]],
        })
    return points


def band_blockers(report, band):
    """In-band probes that cannot support a limited table.

    A probe blocks issuance when its numeric comparison is out of tolerance
    or when an enabled terminal at that probe lacks reliable capture.  Probes
    outside the requested band and terminals muted at a probe are irrelevant.
    """
    lo, hi = band
    blockers = []
    for seat in report["seats"]:
        for point in seat["points"]:
            if not (lo <= point["hz"] <= hi):
                continue
            missing = [row for row in point["coverage"] if row["blocking"]]
            if not point["pass"] or missing:
                blockers.append({
                    "seat": seat["id"], "hz": point["hz"],
                    "tolerance_pass": point["pass"], "coverage_complete": point["covered"],
                    "gaps": [{"output": row["output"], "reliable": row["reliable"]}
                             for row in missing],
                })
    return blockers


def pair(value):
    return [value.real, value.imag]


def preview(session, plan, seat_id, signal):
    seat, = evaluation(session, plan, seat_id)["seats"]
    coefficients = [[complex(*row[signal])] for row in seat["points"]]
    return render_wav(session["rate"], session["probes"], coefficients, 1)
