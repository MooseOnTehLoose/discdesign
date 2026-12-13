# Silhouette Cameo 5: protocol and print & cut findings

Notes from getting discdesign's print & cut working on a Silhouette Cameo 5
(firmware `CAMEO 5 V1.04`) over Bluetooth LE, 2026-12-12. Each entry says
whether it was verified on the machine.

Sources:
- hardware tests with the Cameo 5;
- the open-source inkscape-silhouette and Robocut drivers.

## Connection (Bluetooth LE) — verified

| | |
|---|---|
| Advertised name | `CAMEO 5-xxxxxxx` (here `CAMEO 5-175121A`) |
| Pairing | none needed |
| Service | `e2088282-4fde-42f9-bb22-6ec3c7ed8f91` |
| Write (commands) | `6d92661d-f429-4d67-929b-28e7a9780912`, write-with-response, 20-byte chunks |
| Read (replies) | `8dcf199a-30e7-4bd4-beb6-beb57dca866c`, notify |
| Control | `61490654-b5b4-458c-a867-9e15bc1471e0`, notify (unsolicited events, ignored) |
| Handshake | subscribe to control then read; write `ESC EOT` to control; subscribe to read and write; wait 1 s |
| Range | fine in the same room (about −75 dBm); timed out from another room (about −95 dBm) |

## Command basics — verified

- GPGL: every command ends with ETX (`0x03`). Escape sequences (`ESC x`) take no ETX.
- 20 machine units per mm. Origin is top-left. Coordinates go **Y first**: `M{y},{x}`, `D{y},{x}`.
- `ESC ENQ` (`1b 05`) gives the status: `0` ready, `1` moving, `2` unloaded. `3` came back as **paused**.
- `ESC NAK` (`1b 15`) gives the tools as `holder1, holder2`: 0 empty, 1 ratchet, 2 AutoBlade, 3 deep-cut, 4 kraft, 5 rotary, 7 pen.
- `FG` returns the version, e.g. `CAMEO 5 V1.04`.
- Send in batches of up to about 1 KB, each ending on an ETX, and poll the status until ready between batches.

## Mat selection: `TG<n>` — verified for 1 and 12

| Code | Mat |
|---|---|
| 1 | 12×12 adhesive (the usual mat) |
| 12 | **Electrostatic (ES) 12×12** |

**The ES mat must be sent as `TG12`.** With `TG1`:
- the registration search had to start about 20 mm further right before it found the marks;
- the cuts then landed about 30 mm right of and 3 mm below the trim lines;
- the error changed from one load to the next.

With `TG12` the marks are found at the normal search position and the cuts land exactly on the trim lines, with no offsets.

ES mat handling:
- The plastic protective sheet is not square and only fits one way round. The wrong way round, the paper bowed up and the search timed out with no reply.
- Connect the ES mat to the front of the machine, and press the ES button after loading.

## Registration (print & cut) — verified

Marks are Silhouette's type 1:
- inset 10 mm from the page edge;
- a 5 mm filled square at the top-left;
- 20 mm L-shaped marks with a 0.5 mm stroke at the top-right and bottom-left.

```
TB99
TB52,2          mark type: Cameo/Portrait
TB51,400        mark length (20 mm)
TB53,10         mark stroke (0.5 mm)
TB55,1
TB123,<h>,<w>,<top>,<left>     automatic 3-point search; reply "    0" = found, "    1" = not found
```

- `h`, `w`: the distance between the marks.
- `top`, `left`: where the search starts, a little before the mark.
- After a successful search, coordinates are measured from the mark's corner.
- No reply within about 45 s means the search never finished (a bowed sheet did this). Allow 120 s.

**Home the head first (`H`).** After blade swaps, every search ran about 20 mm too far in, whatever
mat code was sent; a power cycle didn't fix it. Sending `H` at the start of the job (after the mat
setup) brought it back to within 5 mm.

**Start the side-to-side search at the paper edge.** The head sweeps side to side over the square;
from 5 mm before the mark it no longer crossed the whole square. discdesign now starts the
search 10 mm before the mark across (`left` = 0, the paper edge) and 5 mm before it down:
`TB123,<h>,<w>,100,0`. Found first time, and the cuts landed exactly on the trim lines.

## Blade: `TF<depth>,<holder>` — verified

- The AutoBlade depth is set with `TF<depth>,1`. The Cameo adjusts the blade just before it starts cutting, after the mark search: the head goes to the side and taps the blade.
- Force: `FX<force>,<holder>`. Speed: `!<speed>,<holder>`.

## Mat unload — verified

| Command | Effect on the Cameo 5 |
|---|---|
| `AH0,0,0` | **Unloads the mat**, as the arrow button does. The status goes to 2 (unloaded). |
| `ESC 0x07` | **Pause** (status 3) |
| `ESC 0x08` | **Resume** |
| `ESC 0x09` | not tested; probably cancel |
| `FO0`, `H` (Robocut's end of job), `F` | no effect |

discdesign now starts every job with the mat setup and `H`, and ends it with `M<below>,0`, `SO0`, `AH0,0,0`.

## Materials

Tests on **0.22 mm glossy photo paper, ES mat**:

| Force | Depth | Speed | Result |
|---|---|---|---|
| 10 | 1 | 4 | not through |
| 25 | 4 | 3 | through, but too deep (run as TG1, so positions were wrong) |
| 27 | 3 | 5 | not through, even after a second pass |
| 20 | 4 | 5 | not through |
| 20 | 5 | 5 | not through |
| 20 | 6 | 5 | not through |
| 20 | 8 | 5 | not through, and **no mark on the protective sheet** |
| 25 | 5 | 5 | not through (pass over the depth-8 sheet) |
| 33 | 5 | 5 | not through |
| 33 | 8 | 5 | not through |
| 33 | 8 | 5 | new AutoBlade: not through (same worn sheet) |
| 25 | 10 | 5 | new AutoBlade: not through (same worn sheet) |
| 33 | 10 | 5 | new AutoBlade, **fresh sheet: cut fully through**, marks on the protective sheet |
| 25 | 8 | 5 | new AutoBlade, fresh sheet: **cut through**, lighter (corner notch / 1.2 mm step from slip) |
| 25 | 8 | 2 | with the corner lead-in: **clean, card free, no slip** |
| 25 | 8 | 5 | with the corner lead-in (and fold scoring first): **clean**. Now the preset |

**Conclusion so far:** the set depth is far more than the paper's thickness needs, but the blade
doesn't reach it. A worn blade, the soft protective sheet and possibly the ES mat setting all take
off depth. The tested working setting is a new AutoBlade at force 33, depth 10, one pass. It marks
the protective sheet, so a lighter setting may also work and is worth finding. A manual 60° blade
set to 4 was tried, but those runs failed at the mark search (the homing problem above), so it is
untested.

## Closed cuts: corner lead-in and lead-out — verified

Each trim rectangle used to start and end at its top-left corner, which left a tiny uncut notch
there (seen on two sheets). Starting mid-edge instead moved the problem: the end of the top edge
came out 1.2 mm lower than its start. So the mat slips a little in the feed direction during the
loop (speed 5, ES mat).

Now each closed cut comes in along the top edge from 5 mm outside the top-left corner, goes round,
and leaves 5 mm past the corner up the left side (`CUT_LEAD`). Any slip becomes a small cross
in the waste. At **speed 2** with this path the card came free with straight edges and no visible
slip, and at **speed 5** it was clean too: the lead-in is what fixes it.

**Top edge cut twice.** On the two-album sheets (Mood Provider 1 and 2, glossy, ES mat, glossy
preset), the top edge of the cards kept coming out not quite through, while every other edge was
fine. A second stroke along the top edge was tried and **dropped**: it didn't always follow the
first one exactly, which left two cuts on the top edge. The top edge, if it holds, is finished by
hand with a knife.

**10 mm L marks work.** With `TB51,200` and 10 mm arms the Cameo found the marks first time. The
shorter marks let two tray cards sit centred, one above the other.

## Fold lines

- Holder 2 is empty on this machine, so the embossing tool is untested.
- **Light blade score on glossy photo paper (ES mat): AutoBlade depth 1, force 15, speed 3 — perfect**
  fold lines on the tray card spines. Part of the glossy preset.

## Open questions

- The lightest setting that still cuts glossy photo paper on the ES mat with a new blade (25 / 8 works).
- The manual 60° blade on the ES mat.
- Embossing / creasing with a tool in holder 2.
- What `ESC 0x09` does. Pause and resume could become GUI buttons.
- Whether the adhesive mat (TG1) needs any offset. The first test on it showed none.
