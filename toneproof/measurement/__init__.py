"""Validate complete synthetic impulse-response measurements."""

import re


class Invalid(ValueError):
    """An input violates the domain contract."""


def record(value, fields, label):
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise Invalid(f"{label} requires exactly these fields: {fields}")


def items(value, limit, label):
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise Invalid(f"{label} requires 1 to {limit} entries")
    return value


def integer(value, lo, hi, label):
    if type(value) is not int or not lo <= value <= hi:
        raise Invalid(f"{label} must be an integer in [{lo}, {hi}]")
    return value


def number(value, lo, hi, label):
    if type(value) not in (int, float) or not lo <= value <= hi:
        raise Invalid(f"{label} must be a finite number in [{lo}, {hi}]")
    return float(value)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", value):
        raise Invalid("IDs require 1–32 lowercase letters, digits or hyphens, starting with a letter")
    return value


def keyed(values, key, label):
    result = {value[key]: value for value in values}
    if len(result) != len(values):
        raise Invalid(f"duplicate {label}")
    return result


def read_outputs(raw):
    outputs = [identifier(o) for o in items(raw, 12, "outputs")]
    if len(set(outputs)) != len(outputs):
        raise Invalid("duplicate physical output")
    return outputs


def read_probes(raw, rate):
    probes = []
    frames = 0
    for probe in items(raw, 16, "probes"):
        record(probe, "hz cycles level", "probe")
        hz = integer(probe["hz"], 20, (rate - 1) // 2, "probe frequency")
        cycles = integer(probe["cycles"], 1, 300, "probe cycles")
        if cycles * rate % hz:
            raise Invalid("probe cycles must span an integral number of samples")
        frames += cycles * rate // hz
        probes.append({"hz": hz, "cycles": cycles, "level": number(probe["level"], 0.001, 0.5, "probe level")})
    keyed(probes, "hz", "probe frequency")
    if frames > 10 * rate:
        raise Invalid("probe sequence may last at most ten seconds")
    return probes


def read_interval_pair(raw, rate, label):
    """Validate one inclusive [lower, upper] frequency band."""
    if not isinstance(raw, list) or len(raw) != 2 or type(raw[0]) is not int or type(raw[1]) is not int:
        raise Invalid(f"{label} must be an inclusive [lower, upper] frequency pair")
    lo = integer(raw[0], 20, (rate - 1) // 2, f"{label} lower edge")
    hi = integer(raw[1], lo, (rate - 1) // 2, f"{label} upper edge")
    return [lo, hi]


def read_reliable(raw, rate):
    """Reliable capture band recorded for one seat-output cell.

    The canonical spelling is one inclusive pair ``[lo, hi]``.  A single
    wrapped interval list ``[[lo, hi]]`` is accepted for callers that spell
    bands as interval lists.  The band belongs to this exact seat/output
    response and is never inherited from another terminal.
    """
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], list):
        return read_interval_pair(raw[0], rate, "reliable band")
    return read_interval_pair(raw, rate, "reliable band")


def reliable_default(rate):
    return [20, (rate - 1) // 2]


def read_band_request(raw, rate):
    """Accept a limited-table request as {"band": [lo, hi]}, an approved-band
    alias, or a bare [lo, hi] pair."""
    if isinstance(raw, list):
        return read_interval_pair(raw, rate, "specified frequency band")
    if isinstance(raw, dict):
        keys = set(raw)
        if keys - {"band", "approved_band"} or not (("band" in raw) ^ ("approved_band" in raw)):
            raise Invalid("limited table request needs exactly one band: [lower, upper]")
        key = "band" if "band" in raw else "approved_band"
        return read_interval_pair(raw[key], rate, "specified frequency band")
    raise Invalid("limited table request needs a [lower, upper] frequency band")


def read_band_text(text, rate):
    """Parse a query-string band such as ``250-500``, ``250,500`` or ``[250 500]``."""
    if not isinstance(text, str):
        raise Invalid("limited table download needs ?band=lower-upper")
    numbers = re.findall(r"\d+", text)
    if len(numbers) != 2:
        raise Invalid("band query must contain a lower and upper frequency")
    return read_interval_pair([int(numbers[0]), int(numbers[1])], rate, "approved band")


def read_session(raw):
    record(raw, "id rate outputs probes seats", "measurement")
    sid = identifier(raw["id"])
    rate = integer(raw["rate"], 8000, 48000, "sample rate")
    outputs = read_outputs(raw["outputs"])
    probes = read_probes(raw["probes"], rate)
    seats = []
    for seat in items(raw["seats"], 16, "seats"):
        record(seat, "id responses reference", "seat")
        seats.append({
            "id": identifier(seat["id"]),
            "responses": read_responses(seat["responses"], outputs, rate),
            "reference": read_reference(seat["reference"], [p["hz"] for p in probes], rate),
        })
    keyed(seats, "id", "seat ID")
    return {"id": sid, "rate": rate, "outputs": outputs, "probes": probes, "seats": seats}


def read_responses(raw, outputs, rate):
    responses = []
    for row in items(raw, len(outputs), "seat responses"):
        if not isinstance(row, dict) or set(row) - {"output", "taps", "reliable"}:
            raise Invalid("response requires output and taps; reliable is an optional [lo, hi] band")
        if "output" not in row or "taps" not in row:
            raise Invalid("response requires exactly output and taps")
        taps = []
        for tap in items(row["taps"], 24, "impulse response"):
            record(tap, "at gain", "tap")
            taps.append({
                "at": integer(tap["at"], 0, rate // 2, "arrival sample"),
                "gain": number(tap["gain"], -4, 4, "arrival gain"),
            })
        keyed(taps, "at", "arrival sample")
        reliable = (read_reliable(row["reliable"], rate) if "reliable" in row
                    else reliable_default(rate))
        responses.append({"output": identifier(row["output"]),
                          "taps": sorted(taps, key=lambda t: t["at"]),
                          "reliable": reliable})
    rows = keyed(responses, "output", "response output")
    if rows.keys() != set(outputs):
        raise Invalid("a seat needs one response per declared output")
    return [rows[output] for output in outputs]


def read_reference(raw, frequencies, rate):
    references = []
    for row in items(raw, len(frequencies), "seat reference"):
        record(row, "hz at gain tolerance", "reference point")
        references.append({
            "hz": integer(row["hz"], 20, (rate - 1) // 2, "reference frequency"),
            "at": integer(row["at"], 0, rate, "reference arrival sample"),
            "gain": number(row["gain"], 0, 4, "reference gain"),
            "tolerance": number(row["tolerance"], 0, 4, "complex error tolerance"),
        })
    rows = keyed(references, "hz", "reference frequency")
    if rows.keys() != set(frequencies):
        raise Invalid("a seat needs one reference per probe frequency")
    return [rows[hz] for hz in frequencies]
