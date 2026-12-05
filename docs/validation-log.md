# KiBSim – validation and test log

Every manual test of the simulators on real or test boards: what was tried, what was expected,
what came out, and what was done about it. New tests are added at the end of their section.
Automated tests against analytic results are summarised at the end; their details live in `tests/`.

Related: [simulation-roadmap.md](simulation-roadmap.md) (decisions and plans),
`examples/power_integrity/pcb_kipida_tests/VALIDATION.md` (the DC validation board, generated).

**Status:** ✅ passes / matches · 🔧 bug found and fixed · ⏳ open (to re-test or decide) · ℹ️ finding, no defect

## How to add an entry

```markdown
### <ID>: <short title>  <status>
- **Date / board:** YYYY-MM-DD, `<board>` (folder)
- **Setup:** what was changed or run (power tree, settings, mesh / grid)
- **Expected:** formula, measurement or engineering expectation
- **Result:** numbers from KiBSim
- **Conclusion / action:** why, what was fixed or decided (link to the change or roadmap item)
```
IDs: `DC-nn` (DC Drop), `IMP-nn` (Trace Impedance), `TH-nn` (Electro-thermal), `PDN-nn` (AC PDN).

## Index

| ID | Date | Board | Test | Status |
|---|---|---|---|---|
| DC-01 | 2026-11-10 | can_linear_motor_driver | +5V not joining L1's pad | 🔧 |
| DC-02 | 2026-11-11 | chlorinator | 300 s run; zone holes meshed as copper | 🔧 |
| DC-03 | 2026-11-15 | kipida_test_4l | Validation structures A–K (tracks, planes, vias, pads, heater, regulators) | ✅ (after 4 fixes) |
| DC-04 | 2026-11-15/16 | kipida_test_4l | Return path R1–R3 | ✅ |
| DC-05 | 2026-11-29 | kipida_test_4l | kicad-python 0.9.2 vs 0.8.0 | ✅ |
| DC-06 | 2026-12-04 | (display) | Rails without drop shown red / Auto over µV | 🔧 |
| IMP-01 | 2026-12-04 | powermeter | Stackup εr from the KiCad API | 🔧 |
| IMP-02 | 2026-12-04 | powermeter | USB pair coupling at 3.5 h | 🔧 |
| IMP-03 | 2026-12-04 | powermeter | USB "no reference" pieces at the vias | ⏳ |
| IMP-04 | 2026-12-04 | powermeter | All 90 nets: run time | ℹ️ |
| TH-01 | 2026-12-05 | powermeter | First electro-thermal run | ℹ️ |
| TH-02 | 2026-12-05 | test_simple_ic_heatsink | MOSFET switch at 20 A: 676 °C at the connector | 🔧 (baseline) |
| TH-03 | 2026-12-05 | test_simple_ic_heatsink | After the baseline: 2 mm +24V track at 20 A | ✅ |
| TH-04 | 2026-12-05 | test_simple_ic_heatsink | Coupling convergence | 🔧 |
| TH-05 | 2026-12-05 | test_simple_ic_heatsink | +24V track 2 mm → 5 mm | ✅ |
| TH-06 | 2026-12-05 | test_simple_ic_heatsink | With / without an In1.Cu plane | ⏳ |
| TH-07 | 2026-12-05 | test_simple_ic_heatsink | Internal plane floating vs connected to GND | ⏳ |
| TH-08 | 2026-12-05 | test_simple_ic_heatsink | Second 5 mm +24V track on B.Cu | ✅ |

---

## DC Drop

### DC-01: +5V not joining the pad of L1  🔧
- **Date / board:** 2026-11-10, `can_linear_motor_driver` (cb/pcb)
- **Setup:** saved power tree, mesh 0.1 mm.
- **Expected:** +5V one connected net at 5 V (no load on it).
- **Result:** +5V 0.000–5.000 V: a 312-node copper island around L1 with no voltage source (0 V).
- **Conclusion / action:** pad rotations were ignored (kipy returns an `Angle` object; the conversion
  failed silently to 0°): L1's rotated pad covered only 61 % of its real copper, and the +5V track
  joined it in the missing part. 190 of 297 F.Cu pads were affected. Fixed: exact pad shapes from KiCad
  (`get_pad_shapes_as_polygons`). Found along the way: via barrels used a made-up 0.6 mm width (copper
  ~2× too large, via resistance ~half), through-hole barrels a fixed 1000 S, and the island warning fired
  falsely on every rail – all fixed. After: +5V one net; VCC 8.82 → 8.69 mV; GND 1.01 → 1.13 mV.

### DC-02: 300 s run, zone holes meshed as solid copper  🔧
- **Date / board:** 2026-11-11, `chlorinator` (isv/pcb)
- **Setup:** saved power tree, mesh 0.1 mm; run took ~300 s.
- **Expected:** seconds; planes with their clearance holes.
- **Result:** 93 % of the time in the inside-copper test; GND got 3,416,912 mesh points instead of the
  true 3,110,994 (~10 % too many): **holes in zones (clearances, thermal reliefs) were meshed as copper**,
  so planes were too conductive and their drop underestimated (on every board).
- **Conclusion / action:** vectorised inside test (`shapely.contains_xy`): +12V 31.6 s → 0.15 s, GND
  (4 layers) ~300 s → 1.7 s, holes correct; rails without a source skipped before meshing; whole-array
  edge building (bit-identical meshes).

### DC-03: Validation board, structures A–K  ✅
- **Date / board:** 2026-11-15, `kipida_test_4l` (examples/power_integrity/pcb_kipida_tests)
- **Setup:** structures with hand-calculable drops between Kelvin sense pads; mesh 0.1 and 0.025 mm.
  Full table and formulas: `VALIDATION.md` next to the board.
- **Expected / result (0.025 mm):** tracks A1–A3 −0.4 … −0.1 %; neck B1 +0.6 %; inner layer C1 −0.2 %;
  bottom F1 −0.2 %; dead-end plane F2 −0.2 %; bus G1 −1.0 %; plane D1 0.0 %; heater H1 −0.1 %;
  regulator chain I1 −0.1 %; through-hole pad K1 +0.7 %; vias E1–E3 converge with the mesh (no closed form).
- **Bugs found and fixed during this validation:**
  - tracks widened by 0.05 mm per side and every covered grid row counted as a full step (A1 was
    −20 … −29 %) → face-weighted (finite-volume) conductances;
  - B.Cu pads not found (layers searched 0–31; B.Cu is 34) → F1;
  - load current injected into the plane under the pad → F2;
  - each via joined at a single grid point: E1 rose from +25 % to +37 % as the mesh was refined → barrel
    tied over the whole drill circle, length mid-plane to mid-plane.

### DC-04: Return path R1–R3  ✅
- **Date / board:** 2026-11-15/16, `kipida_test_4l`
- **Setup:** supply and return nets simulated together (return net, return pins, regulator GND pin).
- **Expected / result (0.025 mm):** R1 out-and-back 96.00 mV → 95.81 mV (−0.2 %); R2 shared return,
  two loads −1.1 % / −0.7 %; R3 regulator on a shared return: ground offset 12.62 → 12.60 mV (−0.2 %)
  (27.26 mV if the GND-pin current I_out − I_in were ignored).
- **Note:** the user pointed out that most structures have both sides on the same net (no ground) →
  only R1–R3 use the return path; validation boards to be split by category (roadmap §5).

### DC-05: kicad-python 0.9.2 vs 0.8.0  ✅
- **Date / board:** 2026-11-29, `kipida_test_4l`
- **Result:** identical results on all structures → dependency raised to `kicad-python>=0.9.2`.

### DC-06: Colour scale – rails without drop shown red; Auto over microvolts  🔧
- **Date / board:** 2026-12-04, display of DC results (user screenshots)
- **Result:** a rail with no drop showed red (1 µV scale + 32-bit rounding); with Auto, rails reading
  5.0000 V were partly coloured or red (differences of µV spread over the whole scale).
- **Action:** flat rails always blue (scale placed beyond the value); Auto and return nets: spans below
  the readout resolution (0.1 mV) count as no drop.

---

## Trace Impedance

### IMP-01: Stackup εr missing from the KiCad API  🔧
- **Date / board:** 2026-12-04, `powermeter` (cb/pcb)
- **Result:** the API returned the stackup layers without dielectric data (no εr, no sub-layers) and all
  layers "not enabled": the check first found no stackup at all; with the fallback εr 4.4 instead of the
  board's 4.5.
- **Action:** dielectric data read from the saved `.kicad_pcb` (copper layers matched in order); the
  "enabled" flag ignored. Simulations now refuse to run on an unsaved board.

### IMP-02: USB pair coupling at 3.5 h  🔧
- **Date / board:** 2026-12-04, `powermeter`, nets USB+/USB− on F.Cu over In1 GND (h = 0.1 mm)
- **Result:** the pair runs 0.35 mm apart (3.5 h) and was reported uncoupled with the first limit (3 h);
  solving it coupled gives Zdiff 97.0 Ω vs 2·Z0 101.5 Ω (−4 %).
- **Action:** pair coupling limit 10 h (< 1 % beyond); coplanar ground limit stays 3 h.

### IMP-03: "No reference" pieces at the USB vias  ⏳
- **Date / board:** 2026-12-04, `powermeter` (user screenshot: the plane covers the tracks except at the vias)
- **Result:** USB+ 0.65 mm and USB− 1.48 mm "no reference"; nearly all pieces within 0.6 mm of their own
  via: the via's antipad in In1 GND plus the coverage margin (w/2 + h = 0.175 mm).
- **Conclusion:** technically correct but misleading (via transition, ~4 ps). Proposal waiting for a
  decision: "via/pad transition" status, no warning (roadmap §2).

### IMP-04: All 90 nets  ℹ️
- **Date / board:** 2026-12-04, `powermeter`
- **Result:** 293 distinct cross-sections; 88 s, 55 s after solving them in parallel threads. Checking
  a pair takes ~2 s.

---

## Electro-thermal

### TH-01: First electro-thermal run  ℹ️
- **Date / board:** 2026-12-05, `powermeter`
- **Result:** hottest 96.5 °C on F.Cu; heat in 4.37 W = heat to the air 4.37 W; 2 coupling iterations;
  run 35 s → 7 s (PyPardiso, warm start).
- **Findings:** the +3V3 regulator is defined from capacitor C32 to capacitor C33 in the power tree, so
  its 0.65 W loss landed on a capacitor (regulator losses now go to the input footprint, but here that is
  still C32); U2 carries 3.3 W from its 1 A load entry (to check against reality).

### TH-02: MOSFET switch at 20 A – 676 °C at the connector  🔧
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink` (examples/heat_distribution): input XT60 J2,
  output XT60 J1, low-side MOSFET Q43 (TDSON-8)
- **Setup:** power tree +24V from J2 to J1.1, load 20 A without return pins.
- **Expected (empirical):** the MOSFET gets hot and spreads its heat through the copper.
- **Result:** 676 °C at J1; J1 480 W; +24V copper 2.25 W; GND 0 W; Q43 0 W.
- **Conclusion / action:** (1) "loads dissipate V × I" put 24 V × 20 A into the connector; (2) the MOSFET's
  I²·R_DS(on) is modelled nowhere; (3) the return path (drain net → Q43 → GND) is not simulated. →
  Baseline: loads no longer heat by default (per load), power per component, Tj max check, CSV.
  Still missing: the switch/series element (roadmap §3.4).

### TH-03: After the baseline – 2 mm +24V track at 20 A  ✅
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink`
- **Result:** J1 no longer heats (480 W listed as passed on); hottest 249.7 °C mid-track (no power on Q43),
  ~290 °C with an illustrative 1.2 W on Q43.
- **Expected:** single 2 mm × 25.7 mm track, 35 µm: 6.2 mΩ → 2.5 W at 20 °C, 3.9 W hot. IPC-2221 gives
  ~400 °C rise for such an isolated track; the GND pours spread part of the heat. → physically right:
  the track is undersized for 20 A.

### TH-04: Coupling convergence  🔧
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink`
- **Result:** T max per iteration 155.8, 213.3, 235.8, 244.4, 247.7, 248.9, 249.4, 249.6 °C – not
  converged after 8 (each round closes ~60 % of the gap).
- **Action:** geometric extrapolation after two plain rounds (series restarted after each extrapolation);
  criterion: new temperatures match those the resistance was taken at (0.1 °C). Now 6 rounds, 249.7 °C.

### TH-05: +24V track 2 mm → 5 mm  ✅
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink` (user test)
- **Result:** hottest 82.6 °C (was 249.7 °C); +24V copper loss 1.11 W (was 3.9 W); 4 coupling rounds.
- **Expected:** 2.5 mΩ → 1 W at 20 °C; much less self-heating (+23 % resistance at 83 °C instead of
  +90 % at 250 °C). IPC-2221: ~88 °C rise for an isolated 5 mm track at 20 A; simulation 57.6 °C rise
  with the pours and planes spreading heat → consistent.

### TH-06: With / without an In1.Cu plane  ⏳
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink` (user test)
- **Result (user):** no visible difference between having an In1.Cu plane and not.
- **Check:** the same board simulated with a full In1 plane added in memory: 249.7 → **167.8 °C**
  (copper loss 3.92 → 3.36 W). The model responds; the plane most likely did not reach the simulation
  (zone not filled – KiCad has copper only after a fill – or KiBSim not restarted after an update).
- **To do:** re-test with the zone filled and saved; KiBSim reads it back to confirm.

### TH-07: Internal plane floating vs connected to GND  ⏳
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink`; a zone without net on In2.Cu (on purpose)
- **Expected:** the thermal model sees only the filled copper, not the net: the difference comes from
  the fill geometry (floating: clearance gaps around every pad/via; GND: joined to the GND pads/vias,
  barrels into the plane). For the +24V track's heat: almost no difference (no copper path from a +24V
  track to a GND plane either way). For the MOSFET (GND source pins), once it has its power: a
  connected plane with vias near Q43 matters.
- **Caution:** thermal grid 0.5 mm vs clearance gaps 0.2–0.5 mm: gaps can be bridged. Use a thermal grid
  below the zone clearance (0.1–0.2 mm) for this comparison. (A narrow-gap warning for the thermal grid,
  as DC Drop has, is offered.)
- **Result:** pending (both versions to be saved and compared).

### TH-08: Second 5 mm +24V track on B.Cu  ✅
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink` (user test)
- **Setup:** the 5 mm × 25.7 mm +24V track of TH-05 on F.Cu plus an identical one on B.Cu, both between
  the XT60 through-hole pins (J2 → J1); same power tree (20 A), thermal grid 0.5 mm, coupling on.
- **Expected:** two tracks in parallel: half the resistance (~1.2 mΩ), so about half the loss
  (~0.5 W at 20 °C instead of ~1 W), and the heat generated on both faces of the board.
- **Result (user):** hottest ~47.5 °C. **Result (KiBSim, read back from the saved board):** hottest
  **47.6 °C** on F.Cu at (61.5, 36.0) mm, mid-track; +24V copper loss **0.49 W** (TH-05: 1.11 W);
  coupling 45.6, 47.4, 47.6, 47.6 °C (4 rounds).
- **Conclusion:** consistent: the rise above ambient falls from 57.6 °C (TH-05) to 22.6 °C – a bit
  more than half, because the loss halves and its self-heating feedback shrinks with it.

---

## Automated validation against analytic results (unit tests)

| Simulator | Case | Agreement | Test file |
|---|---|---|---|
| DC | Track resistance at any grid size / position (face-weighted mesh) | exact (formula) | `tests/test_track_resistance.py` |
| DC | Via and through-hole barrel resistance | formula | `tests/test_via_resistance.py`, `tests/test_pads_vias.py` |
| DC | Return path (supply − return, regulator GND pin) | formula | `tests/test_return_path.py` |
| Impedance | Centred stripline (Cohn, exact) | within 0.6 % | `tests/test_impedance.py` |
| Impedance | Coupled stripline Zdiff / Zcomm (Cohn, exact) | within 0.8 % | `tests/test_impedance.py` |
| Impedance | Microstrip (Hammerstad–Jensen) | within 1.2 % | `tests/test_impedance.py` |
| Impedance | Real copper thickness: default grid vs very fine | within 0.2 % | `tests/test_impedance.py` |
| Thermal | Uniform heating, convection only | exact | `tests/test_thermal.py` |
| Thermal | Uniform heating with radiation (mask ε 0.9) | within 0.05 K | `tests/test_thermal.py` |
| Thermal | Heated copper strip, ends held (parabola) | within 3 % | `tests/test_thermal.py` |
| Thermal | Drop through the dielectric / between faces | within 1 % | `tests/test_thermal.py` |
| Thermal | Via barrel | within 0.5 % | `tests/test_thermal.py` |
| Thermal | Junction (θJB, θJC), heatsink, fixed temperature, energy balance | exact | `tests/test_thermal.py` |
| Coupling | Copper loss = V²/R; resistance × (1 + α ΔT) | within 1 % / exact | `tests/test_thermal.py` |
