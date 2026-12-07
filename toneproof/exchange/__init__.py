"""Read and write the v1 offline table and render its electrical outputs."""

from toneproof.acoustics import render_wav
from toneproof.audition import band_blockers, evaluation
from toneproof.calibration import drive, read_plan
from toneproof.measurement import (Invalid, identifier, integer, read_interval_pair,
                                  read_outputs)


FORMAT = "toneproof-table/v1"
TABLE_FIELDS = ("format", "session", "revision", "rate", "outputs", "channels")
LIMITED_FIELD = "approved_band"


class LimitedGate(ValueError):
    """A requested limited band cannot be issued because an in-band probe is
    out of tolerance or has an enabled terminal without reliable capture."""

    def __init__(self, message, report=None, blockers=None, band=None):
        super().__init__(message)
        self.report = report
        self.blockers = blockers or []
        self.band = band


def make_table(session, revision, plan, approved_band=None):
    table = {
        "format": FORMAT, "session": session["id"], "revision": revision,
        "rate": session["rate"], "outputs": session["outputs"], "channels": plan["channels"],
    }
    if approved_band is not None:
        table[LIMITED_FIELD] = [approved_band[0], approved_band[1]]
    return table


def read_table(raw):
    if not isinstance(raw, dict):
        raise Invalid("calibration table must be a JSON object")
    unknown = set(raw) - set(TABLE_FIELDS) - {LIMITED_FIELD}
    missing = [field for field in TABLE_FIELDS if field not in raw]
    if unknown or missing:
        raise Invalid("calibration table requires exactly the v1 fields plus optional approved_band")
    if raw["format"] != FORMAT:
        raise Invalid("unsupported calibration table format")
    rate = integer(raw["rate"], 8000, 48000, "sample rate")
    outputs = read_outputs(raw["outputs"])
    plan = read_plan({"channels": raw["channels"]}, outputs, rate)
    approved_band = None
    if LIMITED_FIELD in raw:
        band = raw[LIMITED_FIELD]
        if band is not None:
            approved_band = read_interval_pair(band, rate, "approved band")
    return make_table({"id": identifier(raw["session"]), "rate": rate, "outputs": outputs},
                      integer(raw["revision"], 1, 2**63 - 1, "revision"), plan, approved_band)


def enforce_approved_band(table, probes):
    """Reject offline probe requests outside a limited table's核准频段."""
    band = table.get(LIMITED_FIELD)
    if band is None:
        return
    lo, hi = band
    for probe in probes:
        hz = probe["hz"]
        if not (lo <= hz <= hi):
            raise Invalid(
                f"offline probe {hz} Hz exceeds the approved band {lo}-{hi} Hz "
                f"(超出核准频段 {lo}-{hi} Hz); 请改用完整频带表或补测后重新核准"
            )


def synthesize(table, probes):
    enforce_approved_band(table, probes)
    rate = table["rate"]
    channels = table["channels"]
    coefficients = [[drive(channel, probe["hz"], rate) for channel in channels] for probe in probes]
    return render_wav(rate, probes, coefficients, len(channels))


def build_limited_table(session, revision, plan, band):
    """Verify every probe inside the requested band and build its限频表.

    The coverage rule is probe-centric and cell-local: only terminals that the
    plan enables at an in-band probe must have reliable capture for that exact
    seat/output cell.  Probes outside the band (and terminals muted at a
    probe) do not block the limited issuance.
    """
    report = evaluation(session, plan)
    blockers = band_blockers(report, band)
    if blockers:
        raise LimitedGate(
            "requested band is not fully verified by reliable per-seat, per-output capture",
            report=report, blockers=blockers, band=list(band),
        )
    return make_table(session, revision, plan, band), report
