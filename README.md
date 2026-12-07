# ToneProof

ToneProof is a small-theater calibration server for synthetic measurements. Import impulse responses for each seat and physical output. Adjust each output's added delay, polarity, and frequency bands. Compare the resulting seat signal against the listening reference, then release a table for an offline synthesizer.

Every seat × output cell also carries its own **reliable frequency band**: a cabinet that was only captured down to low frequencies records the missing highs as a gap, never as zero, and band information is never borrowed from another terminal. Release is blocked only when a terminal that is electrically enabled at a probe has that probe outside its own reliable band; a terminal muted at a probe is exempt and needs no supplementary capture. A frequency-limited table can be issued separately for one complete band, and every offline request beyond its approved band is explicitly rejected.

## Run locally

Use Python 3.12, with SQLite from the standard library. No package installation is needed. Start the service on loopback with a new database.

```bash
python3 -m toneproof.service --port 8080 --database demo.sqlite3
```

In another terminal, run the example against that empty database.

```bash
python3 examples/walkthrough.py
python3 -m toneproof.exchange output/table.json examples/probes.json output/electrical.wav
```

The example first auditions a draft with the right output wired out of phase, then reverses its polarity and releases the corrected plan. Listen to `output/draft-front.wav`, `output/corrected-front.wav` and `output/reference-front.wav` at the same player volume. They contain 250, 500 and 1000 Hz tones in that order. The first two are quieter in the draft because of cancellation. `electrical.wav` carries the three calibrated output signals before the room responses are applied.

The gapped fixture demonstrates the coverage rules: `examples/gapped.json` is the same room but the `front` seat's `left` output has a reliable band of only `[20, 500]` Hz (that cabinet was captured for low frequencies only). `examples/limited-band.json` is the request body `{"band": [250, 500]}` for a separate limited table. Extend the walkthrough with `python3 examples/walkthrough.py --gapped`, or follow the HTTP steps in [Reliable bands and limited tables](#reliable-bands-and-limited-tables).

## HTTP endpoints

Send UTF-8 JSON with a content length to measurement and revision creation endpoints. JSON objects have the exact fields shown in the fixture files. IDs are lowercase letters, digits and hyphens, starting with a letter. Use an empty database for the walkthrough or use a fresh session ID for a second measurement.

| Method and path | Result |
| --- | --- |
| GET `/health` | Readiness |
| POST `/sessions` | Import one immutable measurement. See `examples/session.json`. |
| GET `/sessions` | List measurement IDs |
| GET `/sessions/{id}` | Read the complete measurement |
| POST `/sessions/{id}/revisions` | Save a full plan as a new numbered revision. See `examples/corrected.json`. |
| GET `/sessions/{id}/revisions` | List drafts and publication status |
| GET `/sessions/{id}/revisions/{n}` | Read the saved plan and its publication status |
| GET `/sessions/{id}/revisions/{n}/report` | Per-seat, per-probe complex gains, absolute errors and pass results |
| GET `/sessions/{id}/revisions/{n}/seats/{seat}/actual.wav` | Mono listening preview |
| GET `/sessions/{id}/revisions/{n}/seats/{seat}/reference.wav` | Mono reference preview |
| POST `/sessions/{id}/revisions/{n}/release` | Publish that revision when every point passes **and** every enabled terminal at every probe is inside its own cell's reliable band. A repeated release is safe. A coverage gap returns 409 with `report.gaps`; a tolerance failure returns 409 `reference mismatch` with the report. A body containing `{"band": [lo, hi]}` issues the limited table in an envelope instead (see below). |
| GET `/sessions/{id}/revisions/{n}/table` | Download the stored, published `toneproof-table/v1` JSON |
| POST `/sessions/{id}/revisions/{n}/limited-table` | Issue a separate `toneproof-table/v1` with `approved_band: [lo, hi]` for the complete specified band. Body is `{"band": [lo, hi]}` or `{"approved_band": [lo, hi]}`; the interval is inclusive and must stay inside the session rate's Nyquist edge. Returns the table JSON (200). Repeating the same band is idempotent. A band whose in-band probes have a coverage gap or a tolerance failure returns 409 with `blockers` and the report; malformed bands return 400. Aliases `/limited`, `/limited-release`, `/release-limited` |
| GET `/sessions/{id}/revisions/{n}/limited-table?band=lo-hi` | Download a previously issued limited table for that band (409 if it has not been issued) |
| GET `/desk/sessions/{id}/coverage` | Cell-local reliable-band overview: one entry per seat × output with its `reliable` interval and per-probe `covered` flags, sourced only from that cell's capture |

The browser workbench also exposes `GET /desk/sessions/{id}/overview` matrix rows and `GET /desk/sessions/{id}/impulse?seat=…&output=…` rows with each cell's `reliable` band and per-transfer `covered` flags. The desk report at `/desk/sessions/{id}/revisions/{n}/report` carries per-point `coverage` rows (`output`, `reliable`, `enabled`, `covered`, `blocking`) and top-level/per-seat `gaps`.

Invalid input returns 400, unknown identities 404, and an existing session ID, out-of-tolerance release, or unreleased download 409. Failed release includes the comparison report. A rejected revision never alters a previous release. Stop the server with Ctrl-C.

## Signal and table contracts

- Each measurement has one sample rate (8000–48000 Hz), an ordered list of physical output IDs, an ordered list of probes, and one signed impulse response per seat and output. A tap is a gain at a sample offset. The target for each probe in each seat has its own amplitude, arrival sample and absolute error tolerance.
- A plan lists every output exactly once. Delay is a non-negative integer count of added samples, polarity is +1 or −1, and frequency intervals include both endpoints. An empty interval list mutes an output. Output order comes from the session, independent of the order of settings submitted.
- For a probe frequency, each electrical gain is the polarity times the phase rotation of its added delay, or zero outside its bands. The room transfer is the sum of each tap's gain times the phase rotation of its arrival. The listener receives the complex sum of electrical gain times room transfer over all outputs. The error is the magnitude of the difference between that complex value and the reference. A probe starts at sine phase zero and spans an integral number of samples.
- The PCM preview renders separate steady-state probe segments, without attack, decay, or tail. Actual and reference use the same probe level, fixed PCM scale and signed 16-bit saturation at the container bounds. This is a playback representation of predicted seat response. Approval uses the complex gains before PCM saturation.
- The offline consumer recognizes `toneproof-table/v1`, the source session ID and revision, sample rate, output order and complete channel settings. It renders the original sequence of test probes into interleaved PCM16 WAV, with one channel per named electrical output and the corresponding calibration applied. The table does not require a server connection or embed room measurements.

## Reliable bands and limited tables

### Per-seat, per-output reliable band

Each response row in a measurement may carry its own `reliable` field:

```json
{ "output": "left", "reliable": [20, 500], "taps": [ { "at": 8, "gain": 0.65 } ] }
```

- The interval is an inclusive `[lower, upper]` pair of integer Hz inside `[20, (rate - 1) // 2]`. A wrapped single-pair form `[[20, 500]]` is also accepted. If the field is omitted, the cell defaults to the full legal range `[20, (rate - 1) // 2]` (legacy sessions).
- The band is **cell-local metadata**: it belongs to that exact seat × output response and is validated and stored with that response. The evaluation never copies a band from another output, another seat, or a session-wide default as data; the only fallback is the explicit full-range default for files that predate the field.
- A probe whose frequency is outside the cell's band is a **gap**, not a zero measurement: the captured taps and the complex arithmetic are unchanged, and the gap is reported in `report.gaps` and in each seat's `gaps` list as `{seat, hz, output, reliable}`. The numeric tolerance verdict (`point.pass`) is computed exactly as before; coverage is a separate verdict (`point.covered`).

### Blocking and the muted-terminal exemption

For every probe and every response cell the evaluation computes:

- `enabled`: the revision's electrical drive for that output at the probe is non-zero, i.e. the probe Hz lies inside one of that channel's plan bands (empty bands mute the channel);
- `covered`: the probe Hz lies inside the cell's own reliable band (endpoints inclusive);
- `blocking`: `enabled && !covered`.

The full release gate blocks with HTTP 409 when `report.gaps` is non-empty — i.e. **only** when an enabled terminal at a probe falls in that cell's missing range. A terminal muted at that probe (`enabled = false`) produces no blocking row, creates no gap, and needs no supplementary measurement ("探针上静音的端子不用补测"). A coverage block and a tolerance failure are distinct: the 409 body's `error` is `measurement coverage gap: …` for gaps and `reference mismatch` for ordinary calibration failures, and the included `report` lets the UI render either list.

The printable handover sheet (`/desk/sessions/{id}/revisions/{n}/handover.html`, and the release ZIP's `handover.html`) lists every cell's reliable band in the section "每席每端子可靠频带（不得借用其他端子采集）" and renders a "缺测与补测" table of blocking gaps, or the explicit note that muted terminals need no re-measurement. The intake sheet includes a "可靠频带 Hz" column.

### Separately issued limited tables

A limited table is a normal `toneproof-table/v1` document plus one extra field:

```json
{ "format": "toneproof-table/v1", "session": "gapped", "revision": 1,
  "rate": 8000, "outputs": ["left", "right", "fill"],
  "channels": [ …the revision's channels… ],
  "approved_band": [250, 500] }
```

It is issued with `POST /sessions/{id}/revisions/{n}/limited-table` and `{"band": [lo, hi]}`. The server runs the full evaluation and `band_blockers(report, band)`: only probes **inside** the requested band are considered, and issuance is refused with 409 `{error, band, blockers, report}` if any in-band probe is numerically out of tolerance or has a blocking coverage gap. Probes outside the requested band and terminals muted at an in-band probe are irrelevant. Issued tables are persisted per `(session, revision, band)` in `limited_tables`, so repeated POSTs and GET `?band=lo-hi` downloads return the same artifact; the full release table (`/table`, no `approved_band`) is untouched.

Offline enforcement is shared by every consumer:

- `toneproof.exchange.synthesize(table, probes)` calls `enforce_approved_band` before rendering and raises `Invalid` (CLI exits 1) when any probe is outside `approved_band`, with a message containing both `approved band` and `超出核准频段`. No clamping, no silence substitution.
- The desk endpoints `POST /desk/offline/render` and `POST /desk/offline/workbook` run the same check after parsing probes and return HTTP 400. The browser "离线表校对" page shows the 核准频段 badge, fills the sample textarea only with in-band candidates, and blocks out-of-band lines before posting.
- A table without `approved_band` (the ordinary released table) is unrestricted, exactly as before.

Try the gapped scenario end to end against a running server:

```bash
python3 -m toneproof.service --port 8080 --database gapped.sqlite3 &
python3 examples/walkthrough.py --gapped --port 8080 --out output-gapped
# The walkthrough writes output-gapped/limited-250-500.json and output-gapped/low-probes.json
# (250/500 Hz only); rendering inside the approved band succeeds:
python3 -m toneproof.exchange output-gapped/limited-250-500.json output-gapped/low-probes.json output-gapped/low.wav
# The full probe list (including 1000 Hz) is rejected with exit code 1:
python3 -m toneproof.exchange output-gapped/limited-250-500.json examples/probes.json /tmp/should-not-exist.wav
```

## Public tests

```bash
python3 -B -m unittest discover -s tests -v
```

The suite sends real HTTP requests to a loopback server with a temporary SQLite database. It covers failed intake and edits, wrong polarity, wrong delay, band selection, publication, persistence, and sample-level agreement with the audible reference and offline outputs. `tests/test_bands.py` adds the per-cell reliable-band contract: cell-local storage with no cross-terminal borrowing, the enabled-gap release block, the muted-terminal exemption (including the distinct numeric-mismatch 409), limited-table issuance refusal/idempotency/persistence, `approved_band` enforcement through `synthesize`, the desk render/workbook HTTP paths and the CLI subprocess, the `/desk/.../coverage` overview, and intake/table validation with the legacy full-range default.

## Browser workbench

Open the same service URL in a browser. Start with the synthetic room or import new measurements. Inspect the original impulse data, create a revision using the output editor, and check the seat tolerance matrix. The separate actual and reference audio tracks use exactly the service's fixed PCM scale. The paired player can switch between those two tracks at the same time position.

- On the 采集检查 page, every matrix button shows its own cell's reliable band and flags missing probes in amber; the dedicated "每席每输出可靠频带" table lists all six cells with per-probe ✓/✗ coverage, and the impulse detail adds a 可靠频带 metric and a per-probe 频带覆盖 column.
- On the 达标报告 page, the "可靠频带覆盖与缺测阻断" card lists every blocking gap from the live report (or confirms full coverage and the muted-terminal exemption); matrix cells with coverage gaps get an amber `缺测` marker alongside their numeric verdict, and selecting such a probe shows each terminal's enabled/covered/blocking row. The "另发完整频段限频表" card issues a limited table for chosen inclusive Hz bounds, shows the blocker list on 409, and provides the band-query download link on success. The release banner distinguishes coverage-gap rejection from ordinary tolerance rejection.

- A release archive stores the published table bytes, the comparison report and listening notes from the specified revision. The offline desk verifies the files against the archive manifest and lets you audition the independent electrical output; it does not insert new measurement records.
- A fieldwork sheet assigns measured seat and output identities to layout coordinates and cable labels, estimates a visit order, and prints a separate check slip for each seat. Work order notes and paths do not change the measurements or calibration references.
- Listening notes are scoped to the revision. Completing a note records its reviewer. Notes and printable reports do not change the existing release criteria.
