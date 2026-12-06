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
| TH-09 | 2026-12-05 | test_simple_ic_heatsink (renamed parts) | First run with the series element: full 20 A loop | ✅ (mechanism) / ℹ️ |
| TH-10 | 2026-12-05 | test_mosfet (8 copies) | The 8 layout variants in one run | ✅ |
| TH-11 | 2026-12-06 | test_mosfet (8 copies) | Copper 35 → 70 µm on all layers | ✅ |
| TH-12 | 2026-12-06 | test_heatsink_base | Heatsink pressed on the bottom (paste); mask openings fix | ✅ |
| TH-13 | 2026-12-06 | test_heatsink (4 copies) | Heatsink sensitivity: θSA × contact (θCS) | ✅ |
| TH-14 | 2026-12-06 | chlorinator | Full power tree from datasheets: 12 V → 20 A cell output | ℹ️ / ⏳ |
| TH-15 | 2026-12-06 | chlorinator | Operating point 15 V in, 12 V × 20 A out (240 W) | ℹ️ / ⏳ |

> **Board note (2026-12-05):** `test_simple_ic_heatsink` (TH-02…TH-09, name kept above as it was when
> tested) is now `examples/heat_distribution/test_mosfet/base/test_mosfet_base`. The comparison set
> `examples/heat_distribution/test_mosfet/test_mosfet.kicad_pro` has it 8 times with layout variants 01–08
> (see its README); new thermal entries refer to those copies (01 = the TH-09 board with a 2 mm GND track).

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

### TH-09: First run with the series element – the full 20 A loop  ✅ / ℹ️
- **Date / board:** 2026-12-05, `test_simple_ic_heatsink`, parts renamed: **J1 = input** (was J2),
  **J2 = output** (was J1), **Q1 = MOSFET** (was Q43). Board at this time: one 5 mm +24V track on F.Cu;
  GND from J1.1 to Q1's source pins as a single 2 mm × ~12.9 mm track on F.Cu (no F.Cu GND pour any
  more; GND zones on B.Cu and In2.Cu reached only through J1's through-hole pin and one via).
- **Setup (in memory, the project's config not changed):** +24V source J1 pin 2 (return pin 1, GND);
  load J2 pin 1, 20 A, returning on `Net-(J2-Pin_2)` (drain) through pin 2; series element Q1 from the
  drain (pin 5) to GND (pins 1–3), R_DS(on) 1.4 mΩ at 25 °C, +0.5 %/K; thermal table Q1 θJB 2.2 K/W,
  Tj max 150 °C, power computed; J1, J2 0.5 W each; grid 0.5 mm, coupling on.
- **Result:** the current now flows round the whole loop: copper +24V 1.59 W, **drain net 0.42 W,
  GND 2.17 W** (were 0 W); Q1 **1.24 W computed** (20 A, R_DS(on) 3.11 mΩ at 269 °C, drop 62 mV);
  J2 sees 23.73 V (supply −79 mV, return +192 mV); completeness check: nothing missing.
  Hottest **298.7 °C** at (56.5, 43.5) mm on F.Cu – the middle of the 2 mm GND track; Q1 junction
  269 °C, **over Tj max by 119 °C**; 6 coupling rounds.
- **Conclusion:** the series element works as intended (GND and drain carry the current, Q1's loss is
  computed and follows its temperature). The temperature itself is a design finding: the 2 mm GND return
  carries the 20 A alone (~3.1 mΩ, 1.24 W cold, 2.2 W hot), as the 2 mm +24V track did in TH-03. Note: the
  linear R_DS(on) temperature coefficient is extrapolated far beyond 150 °C here – values above Tj max
  are only meaningful as "far too hot".

### TH-10: test_mosfet – the 8 layout variants in one run  ✅
- **Date / board:** 2026-12-05, `examples/heat_distribution/test_mosfet` (8 separate 60 × 20 mm boards,
  variants 01–08, see its README). My run through the API with the project's saved config.
- **Setup:** config as generated: per copy 20 A, Q{n}01 series element 1.2 mΩ +0.5 %/K, power computed,
  θJB 2.2 K/W; J{n}01/J{n}02 0.1 W; grid 0.5 mm, coupling on. 71 s, 7 coupling rounds, converged.
- **Result (Q junction / Q power / GND copper loss):**

  | Copy | Change | Q Tj | Q power | GND copper |
  |---|---|---|---|---|
  | 01 | baseline, GND 2 mm | 317.7 °C | 1.18 W | 2.40 W |
  | 02 | GND 5 mm | 227.4 °C | 0.97 W | 0.77 W |
  | 03 | + GND plane F.Cu | 152.7 °C | 0.79 W | 0.36 W |
  | 04 | + GND plane B.Cu | 141.4 °C | 0.76 W | 0.31 W |
  | 05 | + In1/In2 GND planes | 128.2 °C | 0.73 W | 0.28 W |
  | 06 | + second +24V track (B.Cu) | 104.1 °C | 0.67 W | 0.26 W |
  | 07 | + LOAD_N on B.Cu, vias | 91.0 °C | 0.64 W | 0.14 W |
  | 08 | as 07, polygons | 90.9 °C | 0.64 W | 0.14 W |

  Hottest point 357.3 °C on copy 01's 2 mm GND track. The separate outlines keep the copies independent
  (heat does not cross the 10 mm gaps).
- **Conclusion:** every step lowers the temperatures, in the expected order; the largest steps are the GND
  track width (01→02) and the first GND plane (02→03). 08 equals 07, as expected for polygons of the tracks'
  own outline. Copy 01 is hotter than in the user's TH-09-style run (246 °C) because the temperature
  coefficient (+0.5 %/K) and the computed Q power are used here. Also checked: the new front silkscreen and
  solder-mask overlays on this result (2D maps and 3D view).

### TH-11: test_mosfet – copper 35 → 70 µm on all layers  ✅
- **Date / board:** 2026-12-06, `examples/heat_distribution/test_mosfet`, stackup changed by the user to
  70 µm on F.Cu, In1.Cu, In2.Cu and B.Cu (read from the saved board file); otherwise as TH-10.
- **Observed (user, in KiCad):** Q801 about 20 °C cooler than at 35 µm.
- **Simulated (my run, same config as TH-10):** 50 s, 6 coupling rounds, converged.

  | Copy | Q Tj 35 µm | Q Tj 70 µm | Δ | copper loss 35 → 70 µm |
  |---|---|---|---|---|
  | 01 | 317.7 °C | 195.7 °C | −122 | 4.48 → 1.75 W |
  | 02 | 227.4 °C | 152.3 °C | −75 | 2.66 → 1.14 W |
  | 03 | 152.7 °C | 98.9 °C | −54 | 2.02 → 0.90 W |
  | 04 | 141.4 °C | 94.8 °C | −47 | 1.93 → 0.88 W |
  | 05 | 128.2 °C | 89.5 °C | −39 | 1.86 → 0.86 W |
  | 06 | 104.1 °C | 78.2 °C | −26 | 1.10 → 0.54 W |
  | 07 | 91.0 °C | 72.0 °C | −19 | 0.86 → 0.42 W |
  | 08 | 90.9 °C | 71.9 °C | −19.0 | 0.86 → 0.42 W |

  Hottest point 357.3 → 194.9 °C.
- **Hand check (copy 08):** heat 1.70 W → 1.21 W (copper losses halve with half the resistance; Q 0.64 →
  0.59 W as its R_DS(on) follows the lower temperature; connectors 0.2 W). Both faces to the air
  ≈ 0.03 W/K (convection 8 + 4 W/m²K, radiation ≈ 6.7 W/m²K per face, 2 × 12 cm²): mean rise ≈ 56 → 40 K,
  i.e. ≈ 16 K less; the rest (3–4 K) is the better spreading under Q in twice the copper. Expected Tj
  ≈ 25 + 40 + ~5 + 1.3 ≈ 71 °C, simulated 71.9 °C.
- **Conclusion:** the ~20 °C at Q801 is correct. Thicker copper helps most where copper losses dominate
  (copy 01: −122 °C), least where the heat is mostly the MOSFET's own (07/08).

### TH-12: test_heatsink_base – heatsink pressed on the bottom, mask openings fix  ✅
- **Date / board:** 2026-12-06, `examples/heat_distribution/test_heatsink` (the circuit of test_mosfet
  copy 02: GND track 5 mm, no planes, 35 µm, 4 layers) with HS1, a 100 × 100 mm finned aluminium block
  footprint on B.Cu without pads (only a Dwgs.User rectangle and a 3D model), glued with paste.
- **Setup (my run, config written for this test):** 20 A, Q1 series element 1.2 mΩ +0.5 %/K, power
  computed, θJB 2.2; J1/J2 0.1 W; HS1 role heatsink, θSA 1.5 K/W (typical, no datasheet value yet),
  θCS empty → paste 50 µm at 1 W/m·K; mask 10 µm (stackup) at 0.25 W/m·K; grid 0.5 mm, coupling on.
- **Mask openings (fix):** before, openings came from pads with copper on the outer layer: Q1's
  copper-only drain pad counted as open and its separate mask-only pad was missed (top 95.9 mm²,
  correct 94.3 mm²). Now pads with the mask layer, margins, mask graphics and untented vias, shared
  with the display: top 19 openings (94.3 mm²), bottom the XT60 through-hole pads (71.3 mm²).
- **Result:**

  | | without HS1 | with HS1 |
  |---|---|---|
  | Q1 junction | 227.3 °C | 59.9 °C |
  | Q1 power | 0.97 W | 0.56 W |
  | Copper losses | 2.65 W | 1.75 W |
  | Hottest point (F.Cu, under Q1) | 226.5 °C | 59.3 °C |
  | J1 / J2 (board under pads) | 155.7 / 170.3 °C | 32.0 / 32.9 °C |

  HS1: 28.5 °C, removes 2.35 W of the 2.51 W; contact 1200 mm² (the whole bottom), 94 % under mask,
  θCS 0.042 K/W, board to heatsink 0.072 K/W. Without HS1 the result equals TH-10 copy 02 (227.4 °C).
- **Hand checks:** heatsink 25 + 2.35 × 1.5 = 28.5 °C ✓; board to heatsink: paste 0.050 mm / 1 W/mK
  = 5.0e-5 K·m²/W plus mask 0.010 / 0.25 = 4.0e-5 → 9.0e-5 / 12 cm² = 0.075 K/W where covered, 0.042
  where open (6 %) → 0.072 K/W ✓; heat balance 1.75 + 0.56 + 0.2 = 2.51 W in = out ✓. The rest of the
  rise (≈ 31 K to Q1) is the 1.44 mm of laminate under the hot copper, spreading only in 35 µm copper.
- **Warnings (correct):** the contact area touches exposed copper of +24V, GND, LOAD_N (shorts through
  the block) and covers the XT60 through-hole pads (leads stick out: no flat contact). The model assumes
  full contact; the real contact face should be drawn as HS1's courtyard.
- **Conclusion:** model and mask fix behave as intended. The design needs an insulating interface or a
  contact face clear of the connectors before these numbers apply.

### TH-13: test_heatsink – heatsink sensitivity (θSA × contact)  ✅
- **Date / board:** 2026-12-06, `examples/heat_distribution/test_heatsink/test_heatsink.kicad_pro`
  (4 copies: 01 no heatsink, 02 heatsink only, 03 + GND planes on all 4 layers, 04 as 03 + 16 vias in
  Q1's drain pad onto LOAD_N copper on B.Cu); each heatsink's courtyard is its contact face, with holes
  1 mm around the connectors' through-hole pads.
- **Question (user):** the heatsink's effect looks too large – realistic?
- **Setup:** the project's saved settings (by the user): ambient 35 °C, default paste 200 µm at 1 W/mK,
  grid 0.2 mm; 20 A, Q series element 1.2 mΩ +0.5 %/K, θJB 2.2. Swept on all heatsinks: θSA 1.5 / 3 / 5
  K/W × θCS paste (0.20 K/W) / 1 / 3 K/W. About 80 s per run, all converged in 6 rounds.
- **Result (Q junction; copy 01 without heatsink: 239.2 °C in every run):**

  | θSA | θCS | 02 | 03 | 04 | heatsink (02) |
  |---|---|---|---|---|---|
  | 1.5 | paste | 79.3 | 58.9 | 48.9 | 38.6 |
  | 1.5 | 1 | 84.6 | 61.0 | 52.6 | 38.6 |
  | 1.5 | 3 | 96.0 | 65.6 | 58.3 | 38.6 |
  | 3 | paste | 83.1 | 62.0 | 52.0 | 42.1 |
  | 3 | 1 | 88.4 | 64.0 | 55.6 | 42.1 |
  | 3 | 3 | 99.7 | 68.5 | 61.2 | 42.1 |
  | 5 | paste | 88.0 | 65.9 | 55.9 | 46.7 |
  | 5 | 3 | 104.5 | 72.3 | 64.9 | 46.5 |

- **Hand checks:** heatsink = ambient + removed × θSA (35 + 2.41 × 1.5 = 38.6 °C; 35 + 2.38 × 3 = 42.1 °C);
  contact 984 mm² (1200 minus the holes; no short / through-hole warnings); board to heatsink 0.244 K/W
  = 200 µm paste + 10 µm mask over 984 mm².
- **Conclusion:** the benefit is robust (copy 02 at 79–105 °C vs 239 °C). The contact quality matters more
  than θSA (θCS 0.2 → 3 K/W: +15–17 °C; θSA 1.5 → 5: +9 °C), amplified by the copper's and Q's resistance
  rising with temperature. Planes (−20–30 °C) and the vias under Q1 (−7–10 °C) matter as much and make
  the result less sensitive to the contact. The large effect comes mostly from how poor the board is
  without a heatsink. Next: a measurement at a safe current (thermocouples on Q1, board, heatsink) to pin
  the real contact and θSA.

### TH-14: chlorinator – full power tree from datasheets, 20 A cell output  ℹ️ / ⏳
- **Date / board:** 2026-12-06, `isv/pcb/pcb_chlorinator/pcb/chlorinator.kicad_pro` (config
  `chlorinator.kibsim.json`, written from the board read over IPC; the project itself untouched).
- **Setup:** J7 12 V → F1 → +12V → U4 (TPS62932) +3V3 (U1 0.25 A, U3 12 mA) and U5 (LT3741 sync buck,
  Q2∥Q6 / Q3∥Q7, L2) → L_OUT → R12 2.5 mΩ → VCI → Q42 (PMOS) → OUT_P → J5 cell 20 A → OUT_N → Q43 series
  element (3 mΩ at 25 °C, +0.5 %/K) → GND. 20 A = LT3741 full scale (I = V_CTRL1 / (30·R_S), CTRL1 1.5 V);
  VCI 6.0 V (FB divider limit 6.07 V). Supply-side series parts (F1, R12, Q42) are modelled as LINEAR
  "regulators" whose output rail's nominal voltage is lower by I·R, so the loss lands on the part
  ((V_in − V_out)·I) – the workaround until the supply-side series element (roadmap §3.4 item 1).
  Converter losses entered per part (Q2/Q6 1.4 W, Q3/Q7 0.25 W, D6 0.1 W, L2 1.0 W, U5 0.45 W), η 0.96.
  θJB from datasheets (SP30N06GNK 4.5, BSC011N03LSI 1.3, QN3109M6N 2.2, DFLS240L 5, TPS62932 19.3 K/W;
  LT3741 10 K/W and the unnamed PMOS 1.5 K/W estimated). Ambient 40 °C, still air, grid 0.25 mm.
- **Expected:** a working full-loop run with no completeness findings; ~12–13 W on the board.
- **Result:** converged in 4 rounds (79 s); components 12.6 W, copper 0.62 W; T max 118.5 °C (F.Cu, at
  Q42/Q43). Q42 Tj 120.6, Q43 Tj 118.9 (R 4.41 mΩ at 119 °C, 1.76 W), Q6 110.1, Q2 107.4, R12 107.9,
  L2 101.6, U5 98.8 °C; **J5 110.4 °C (> 105 °C)**; U1 83.3 °C (85 °C module limit). J5 sees 5.78 V
  (−99 mV: Q43 drop 88 mV dominates). No completeness findings.
- **Conclusion / action:** the series element + LINEAR-hop workaround completes the whole current path on
  a real board. At 20 A / 40 °C the board runs hot overall (~80–120 °C): the output connector and the
  ESP32 are at their limits. Open: the PMOS part number (Q41/Q42 "ND004PG" has no datasheet), Q43's
  R_DS(on) at V_GS 3.3 V (gate driven straight from the ESP32), the real cell current/voltage – then a
  measurement.

### TH-15: chlorinator – 15 V in, 12 V × 20 A out  ℹ️ / ⏳
- **Date / board:** 2026-12-06, chlorinator (as TH-14).
- **Question (user):** is 20 A / 6 V the worst case? → For the output side (R12, H-bridge, J5, OUT copper)
  only the current counts (I²R), so 20 A is the worst case at any voltage; for the converter and input
  side the output power counts, and 6 V was only the old FB divider's limit. New point requested: the
  voltage-limit divider changed for 12 V, input 15 V.
- **Setup:** VIN 15 V; VCI 12 V (LT3741 allows up to VIN − 2 = 13 V), 20 A; D = 0.8. Recomputed: Q2/Q6
  2.0 W (conduction 1.28 + switching 0.63 + Coss 0.07), Q3/Q7 0.2 W, U5 0.55 W (gate drive from 15 V),
  Q42 5 mΩ hot (V_GS now −12 V) → OUT_P 11.90 V / 2.0 W; η U5 0.97 (placed losses give 0.975; ~1.3 W left
  for input-capacitor ripple, 8 A rms, and gate resistors), U4 0.84; input 16.76 A → +12V net 14.92 V, F1
  1.34 W, J7 0.56 W.
- **Result:** converged in 4 rounds (80 s); components 14.6 W, copper 0.77 W; T max 122.0 °C. Q6 Tj 125.3,
  Q43 124.0 (4.49 mΩ, 1.79 W), Q42 123.7, Q2 122.3, R12 114.0, L2 108.9, U5 106.6 °C; **J5 115.4 °C** and
  **U1 89.2 °C** above their limits (105 / 85 °C); J7 102.6 °C, close. J5 sees 11.80 V (−102 mV).
- **Conclusion / action:** the input current (16.8 A) matches the schematic's "up to 17 A" note. At this
  point the input side is at its limits as well: a 20 A ATO fuse at 84 % load (blade fuses are usually
  derated to ~75–80 %), and the 3557-2 holder rated 20 A; SMBJ15A on VIN has its 15 V standoff exactly at
  the input voltage (leakage rises; worse with a supply above 15 V). Open items as TH-14.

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
