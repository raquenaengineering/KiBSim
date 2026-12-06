# KiBSim – simulation roadmap and development notes

Critical notes for further development, collected from the development conversation
([conversation-log.md](conversation-log.md)). Every manual test on real or test boards is recorded in
[validation-log.md](validation-log.md). They record what exists, what was found on
real boards, the decisions taken, the options discussed and their trade-offs.

*State as of 2026-12-05.*

---

## 1. Current state

| Simulation | Status | Validation |
|---|---|---|
| **DC Drop** (power integrity) | Implemented: 2.5D resistive mesh, power trees with linear/switching regulators, return nets (two-terminal), load voltages, coarse-grid warning | Test board `kipida_test_4l`: all 18 structures within ~1 % or converging; through-hole pad K1 +0.7 %; return path R1–R3 −0.2 … −1.1 % |
| **Trace Impedance** (signal integrity) | Implemented as a *check of the routed board* (phase 2): references, slots, coplanar ground, differential pairs found on the board; 2D quasi-static field solver | Stripline / coupled stripline (exact, Cohn) within 0.6–0.8 %; Hammerstad–Jensen microstrip within 1.2 %; real-thickness convergence 0.1–0.2 % |
| **Electro-thermal** | Implemented: board thermal model (2.5D FV), convection + radiation (mask / finish emissivity), JEDEC two-resistor component model, heatsink footprints, fixed-temperature pads, DC coupling (ρ(T)) | Analytic: uniform heating (exact), radiation (0.05 K), heated strip (3 %), through dielectric (1 %), via barrel (0.5 %) |
| **AC Power Integrity (PDN)** | Planned (deliberately last) | – |

Agreed development order (2026-11-29): DC Drop → Electro-thermal → Trace Impedance → AC PDN.
EMI/EMC and reliability are out of scope for now.

---

## 2. Open items waiting for a decision

1. *(done 2026-12-05: thermal baseline, see §3.3)*
2. **Impedance: via / pad transitions** – the reference-plane check flags the last ~0.6 mm
   before every via as *no reference* (the via's antipad in the plane + the coverage margin;
   found on the powermeter USB pair, all pieces within 0.6 mm of their via). Proposal:
   ignore track inside the net's own pads/vias; classify gaps within the antipad of the net's
   own via/pad as **"via/pad transition"** (own colour, no warning); keep *no reference* for
   real slots, splits, plane edges.
3. **Impedance: which nets may be references** – today any other net's zone fill counts
   (GND, power, even `Net-(J1-SHIELD)`). Options: (a) a list of allowed reference nets
   (GND by default), keeping the slot detection; (b) a forced reference layer per net.
   (a) is the more common need.
4. **Series elements on the supply side** (issue noted 2026-12-06, not implemented). Today a series
   element works only on the return side (low-side switch, shunt, fuse in the return path, chains
   included). A part in the supply path (high-side switch, fuse or reverse-polarity MOSFET in +24V,
   high-side shunt) splits the rail into an upstream and a downstream net. Proposal: build it on the
   regulator / child-rail mechanism, as a "regulator" with output = input − I·R(T). Solve the upstream
   net first, with the element's input pins as a load of the downstream current. Then solve the
   downstream net, fed at the element's output pins at V(input pins) − I·R. The "+ Series" dialog
   recognises from the nets which side the element is on. Tests against hand calculations; a high-side
   variant in one test set.
   *Workaround meanwhile:* declare the downstream net as its own rail with a source on the element's
   output pins. On the upstream rail, add a load on its input pins with the downstream current, and
   enter the element's I²R in the Thermal table by hand. The downstream voltage then misses the
   upstream and element drops, and the element's power doesn't follow its temperature.

---

## 3. Electro-thermal

### 3.1 Findings on the test board `examples/heat_distribution/test_simple_ic_heatsink`

*(Since renamed: `examples/heat_distribution/test_mosfet/base/`; the 8-variant comparison project is
`examples/heat_distribution/test_mosfet/test_mosfet.kicad_pro`.)*

Circuit: XT60 input J2 (+24V/GND) → output connector J1 (pin 1 +24V, pin 2 drain) →
low-side MOSFET Q43 (TPQN3109M6N, TDSON-8, drain = exposed pad 5, source pins 1–3 to GND).
Expectation from empirical tests: **the MOSFET gets hot and spreads its heat through the copper.**

Saved power tree: +24V source J2.2 (return J2.1), load J1.1 20 A without return pins.
Result (2026-12-05): **T max 676 °C at J1**; J1 480 W; +24V copper 2.25 W; GND 0 W; Q43 0 W.

Why:
1. *Loads dissipate V × I* (on by default) puts 24 V × 20 A = **480 W into the connector J1**.
   A load in the power tree says where current goes, not that it burns the power.
2. **The MOSFET's loss (I²·R_DS(on)) is modelled nowhere**: Q43 is not in the power tree and has
   no power entered. At 20 A a few mΩ already give watts (3 mΩ → 1.2 W; R_DS(on) rises to
   ~1.5–1.8× hot).
3. **Half the current path is not simulated**: J1.2 → drain net → Q43 → GND → J2.1. The load's
   return is on the drain net, not GND, so GND carries no current and the drain net is not
   simulated. The copper heating around the MOSFET (drain and source/GND copper at 20 A) is
   missing – and on this board the +24V copper alone dissipates 2.25 W, so it is not negligible.

Workaround today: switch off *Loads dissipate V × I* (or give J1 0 W in the Thermal table);
give Q43 a power of I²·R_DS(on) (hot value) and θJB = the datasheet's θJC to the drain pad
(soldered); optionally ~0.2 W per XT60 for contact resistance (~0.5 mΩ/pin at 20 A).
The drain/GND copper heating still needs §3.4 item 1 or §3.5.

Also seen on the powermeter board: the +3V3 regulator is defined from capacitor C32 to capacitor
C33 in the power tree, so its 0.65 W loss lands on a capacitor. Regulator losses go to the
regulator's *input* footprint; the power tree should name the regulator IC.

### 3.2 What other board thermal tools do (general knowledge, not verified per version)

Tools: CFD (Simcenter Flotherm, Ansys Icepak, Cadence Celsius); electro-thermal co-simulation
in power-integrity tools (Cadence Sigrity PowerDC, Ansys SIwave + Icepak); reliability
(Ansys Sherlock). Common ground:

1. **Constant power per component, entered by the user** (table W per reference, often imported
   from a spreadsheet/BOM). The tool does not derive it from the circuit; connectors get 0 W or
   their contact loss.
2. **Package thermal models**: power into the pads; **JEDEC two-resistor** (θJC, θJB) – what KiBSim
   uses; vendor **DELPHI** multi-node or detailed 3D models; libraries of defaults per package.
3. **Board**: real copper per layer (detailed tools, like KiBSim) or layers averaged by copper %.
4. **Copper Joule heating** (co-simulation tools): from the DC IR-drop solution, fed back as ρ(T);
   component powers stay user-defined. KiBSim already works like this.
5. **Cooling**: CFD solves the air; the others use h coefficients + radiation (as KiBSim).
6. **Results**: temperature maps, junction temperatures, **pass/fail against each part's Tj max**
   (derating).
7. **Transient** (most tools): power profiles over time, thermal capacitance.
Temperature-dependent power (tables) exists in some CFD tools as an advanced option.

Rule kept from the design discussion: use **θJB and θJC**, never θJA – θJA was measured on a JEDEC
test board, so it already contains a board and would count it twice.

### 3.3 Baseline (match the usual tools) – **implemented 2026-12-05**

- **Power per component as the primary input** (Thermal table, `Thermal_P` field) – exists.
- **"Loads dissipate V × I" off by default**, enabled per load (for parts that really consume what
  they draw, e.g. an IC). A connector then never heats by accident.
- Regulator losses stay computed (convenience beyond the usual tools).
- **Tj max per component** (table / `Thermal_TjMax` field) and a **pass/fail list** in the results.
- **CSV import/export** of the component power table.

Implementation notes: setting `loads_dissipate_default` (False) replaces the old key
`loads_dissipate`, which is deliberately not read (it was saved as `true` by default, e.g. in the
test board's config); per component `load_power` (yes/no/default); `tj_max` per component and
field `Thermal_TjMax`; the check uses the junction temperature, else the board temperature under
the pads; components with only a Tj max (no power) are still checked; the log lists the loads not
counted as heat. CSV: `kibsim/thermal/component_csv.py` (separator detected, decimal comma,
friendly headers).

Result on the test board after the baseline (Q43 with an illustrative 1.2 W, θJB 1.5 K/W):
J1 no longer heats (its 480 W is listed as passed on). The board still reaches **~250–290 °C**,
and that is real: the +24V connection is a single **2 mm × 25.7 mm track (35 µm) carrying 20 A**
(6.2 mΩ → 2.5 W at 20 °C, 3.9–4.2 W hot with the coupling). IPC-2221's formula gives ~400 °C rise for
such an isolated track; the GND pours spread part of the heat. The track is undersized for 20 A –
or the 20 A in the power tree is not the tested current. The drain-net track (2 mm × 8.3 mm) also
carries the 20 A but is not simulated until §3.4 item 1.

### 3.3b Window split (decided 2026-12-05)

- The **Electro-thermal window shows only the temperatures** of the whole board (Temperature tab,
  summary, Tj max list, components). The power tree is still solved underneath (it sets the copper
  heat), but no rail drop tabs and no DC text.
- The **DC Drop window has the advanced option** "copper at its simulated temperature": the coupled
  heat/DC run, always shown in the DC window. It uses the Electro-thermal settings saved in the
  config; it **refuses with a message** if none were saved, or if the thermal part fails (board
  model, components, temperature solve), asking to fix it in the Electro-thermal window first.
- Coupling convergence: plain fixed-point iteration closes ~60 % of the gap per round on a strongly
  self-heating track (test board: 155, 213, 236, 244, 248 ... °C, not converged after 8). A geometric
  extrapolation after two plain rounds (restarting the series after each extrapolation) settles in
  6 rounds at 249.7 °C. Convergence criterion: the new temperatures match those the copper
  resistance was taken at, within 0.1 °C.

### 3.3c Completeness check (implemented 2026-12-05)

Problem: the run worked while ignoring the MOSFET of the test board (no power, return path not
simulated) – the result looked complete. Implemented (all but the structural fix): a check
(`kibsim/thermal/completeness.py`) with three rules – incomplete current path (load returning on an
unsimulated net, return pins not set, return net without reference), parts on the current path
without a power (Q/D/U/L/F/R/K/T joining two current-path nets), and "unknown ≠ 0 W" (explicit 0 W
acknowledges a part); a pre-run dialog (Edit components / Run anyway / Cancel); a results banner;
markers on the layer maps (heated parts labelled, flagged parts dashed magenta; not on the 3D view);
a "Heat sources" section in the summary; log warnings. The structural fix (series element or SPICE
currents, §3.4 item 1 / §3.5) is still to come; the check stays useful for parts without any model.

### 3.4 Improvements beyond the baseline (in order of usefulness for power boards)

1. *(implemented 2026-12-05 for the return side – low-side switches, return shunts, chains; see
   below. Still to do: the supply side – high-side switches, fuses and shunts in the supply path,
   where the downstream net's voltage depends on the upstream one; validation-board structure.)*
   **Switch / series element** in the power tree (MOSFET, shunt, fuse, ideal diode, load switch):
   two nets, pads on each side, a resistance. Completes the current path (drain net and GND
   carry the current: copper heating and drop) and computes I²R from the actual current.
   Fits the solver: currents are known in advance, so each net is solved with the current
   entering/leaving at the right pads, as return nets are today.
2. **Temperature-dependent losses**: R_DS(on)(T) on that element (×1.5–1.8 at 125 °C) – the
   self-heating feedback a constant power misses.
3. **Default thermal values per package** (SOT-23, SOIC, QFN/TDSON with exposed pad, DPAK, …).
4. **Transient**: power profiles (start-up, pulses, duty cycle), thermal capacitance of copper,
   FR4 and parts.
5. **Cooling**: board orientation, local airflow, enclosure, board-edge cooling.
6. **Validation by measurement**: thermal camera on the test board with a known power in Q43.

Trade-off of constant powers (raised in the discussion): they do not follow the operating point
(20 A → 25 A: 1.2 W stays 1.2 W instead of 1.9 W) nor temperature, and they cannot create the
copper heating of a current path. Hence: constant power for everything not computed; computed
losses for regulators and series elements.

### 3.4b Series element – implementation notes (2026-12-05)

- Model: `SeriesElement` per rail (`from_net/from_pads` → `to_net/to_pads`, `resistance_ohm` at 25 °C,
  `temp_coeff` 1/K); `UnifiedLoad.return_net` (the net the load returns on, "" = the rail's return net).
  Config: written only when used (older files unchanged).
- Currents: each load returning on another net follows the chain of elements (`from_net` → `to_net`)
  to the rail's return net (`element_currents`); every element carries the sum.
- Solve: return net first (element `to_pads` inject their current, like load return pins; a load
  returning elsewhere injects nothing at its own pins), then outwards: each net behind an element is
  solved with the element's `from_pads` held at V(to pads) + I·R(T) and the loads' return pads (and
  chained elements' to pads) injecting. Load voltage: V(supply pins) − V(return pins on its return net).
- Thermal: I²·R(T) as the part's power ("series" origin), updated each coupling round from its junction
  temperature (θJB given) or the board under its pads; an entered power overrides it (logged).
- Completeness: a load returning through a chain that reaches a solved return net is complete; the
  chain's nets join the current path; series-element parts are never flagged.
- Validated on a fake board against hand calculations (GND, drain, supply drops within 5 %, copper
  losses within 6 %, element drop and loss exact, R(T)); first board run: TH-09.

### 3.5 Schematic (SPICE) simulation as a data source – evaluated, sensible

KiCad integrates ngspice in the schematic editor. What it would give:
1. **Dissipated power per component consistent with the circuit**: Σ V·I over a part's pins.
   An ideal connector comes out at 0 W by itself; the MOSFET gives I²·R_DS(on) at the real current;
   switching losses with a transient simulation averaged over a period.
2. **The current at every pin** – the most powerful part: every net (+24V, drain, GND) could be
   solved with its real injections, without a power tree and without a series element.
3. **Temperature coupling**: thermal results back to SPICE as device temperatures (many MOSFET
   models change R_DS(on) with temperature; some vendor models have a thermal node).

Costs / limits:
- The schematic must be simulatable (a SPICE model for every part; off-board loads modelled, e.g.
  as a resistor or current source, and marked *exclude from board*). Real schematics are often only
  partly simulatable (MCUs, complex ICs) → the rest stays on manual powers.
- The schematic simulation ignores the copper resistance (small error on power boards; feeding it
  back into SPICE is an advanced step).
- Data access: as far as known, KiCad 10's IPC API covers mainly the PCB editor, not the schematic
  simulator → export the netlist (`kicad-cli` can write a SPICE netlist), run ngspice from KiBSim,
  read results. To check: reusing KiCad's bundled ngspice library, best way to read device currents.
- Device ↔ footprint mapping by reference (care with multi-unit symbols and subcircuits).

Planned order: (1) baseline incl. CSV import (a first bridge: SPICE results → CSV → table);
(2) SPICE power import; (3) SPICE pin currents driving the copper; (4) temperature coupling to SPICE.

### 3.6 Model notes worth remembering

- **Solder mask**: negligible as a conductor (20 µm at 0.25 W/m·K adds < 0.1 % to the surface
  resistance), **not negligible for radiation**: ε 0.85–0.95 (mask) vs 0.03–0.1 (bare copper,
  ENIG) / 0.1–0.2 (HASL). Masked areas cool ~1.5–2× better than exposed copper at the same
  temperature. Mask *under a heatsink* is in series: 25 µm over 1 cm² ≈ 1 K/W (significant vs a
  θSA of a few K/W) – open the mask there. *Implemented (2026-12-06)*: a heatsink footprint pressed on
  the board (paste / adhesive, no pads needed) touches it over its courtyard or outline; per cell mask
  (stackup thickness, over-copper value) + interface (θCS or default paste) in series; the covered face
  loses its air cooling; mask openings follow KiCad's rules (mask layer of the pads, margins, mask
  graphics, tenting), shared with the display. Possible later: a second mask thickness over bare
  laminate; temperature differences inside the heatsink (spreading in the block).
- Heat spreads through **all copper of every net** (planes carry heat without carrying current).
- Natural convection defaults: 8 W/m²K top, 4 W/m²K bottom of a horizontal board.
- Coupling converged in 2 iterations on the powermeter board; thermal run 7–12 s (PyPardiso).

---

## 4. Trace impedance

### 4.1 Difference to KiCad's built-in calculator (why phase 1 was skipped)
KiCad's *Calculator Tools → Transmission Lines* (closed-form Wadell/Hammerstad formulas, one
homogeneous dielectric) already covers a standalone calculator, including losses, skin depth,
roughness, frequency and synthesis. A field solver adds: mixed dielectrics (core/prepreg,
asymmetric stripline), solder mask, no formula-range limits, stackup read from the board – a few
% on typical boards. **What nothing in KiCad does is checking the routed tracks** → phase 2 built
first; the field solver is its engine.

### 4.2 Not done yet (phase 1 parts, "to add to the integrated simulator later")
- conductor and dielectric losses, frequency dependence (dispersion), copper roughness;
- etch trapezoid (rectangular cross-section today);
- a "what-if" calculator on the board's stackup (try a width / gap, synthesis to a target).

### 4.3 Decisions and numbers from the real boards
- Pair coupling limit **10 × h** (3.5 h still lowers Zdiff by 4 %: 97.0 vs 101.5 Ω on the USB pair);
  coplanar ground limit **3 × h** (< 1 % beyond).
- Pair naming: KiCad's `…P/…N`, `…+/…-`, plus **`…H/…L` for CAN** (both nets must exist).
- Gaps rounded to 5 µm, wider gaps (≥ 0.25 mm) in 2 % steps; cross-sections solved in parallel
  threads (~2×): all 90 nets of the powermeter board in 55 s.
- Only zone fills count as planes and coplanar ground (other tracks/pads are signals).
- A pair's two tracks are taken as equally wide (their mean), the ground beside both the same.

---

## 5. DC Drop – known limits and offered items

- Loads are constant-current; no voltage-driven elements (e.g. a heater) or resistive loads yet
  (offered).
- The series element of §3.4 item 1 is also a DC feature (drop across a MOSFET/shunt, the current
  path through switched nets).
- Offered, not done: save the mesh resolution in the `"dc"` config section; hide/relabel the colour
  bar labels on flat rails; split the validation boards by category (with / without return path).

---

## 6. KiCad / platform facts learned the hard way

- **Stackup via the IPC API (KiCad 10)**: dielectric layers come without εr and without
  sub-layers; every layer reports `enabled = False`. KiBSim reads the dielectric data from the
  **saved** `.kicad_pcb` file (save after changing Board Setup); copper finish likewise.
- Footprint fields are readable (`texts_and_fields`), e.g. `Thermal_*`.
- On Windows only the first KiCad instance serves the API; the token check rejects clients of
  other instances.
- KiCad sometimes launches no IPC plugin until the project is reopened (all plugins);
  `Start_KiBSim.bat` starts KiBSim by hand.
- One common config file per project, `<project>.kibsim.json`, one section per simulation
  (`"dc"`, `"impedance"`, `"thermal"`); saving one section keeps the others.

---

## 7. Other backlog (offered earlier)

- Publishing: PCM package (ZIP, `metadata.json`), pypardiso platform marker; decide KiCad PCM vs
  installing from GitHub.
- Rename or hide the impartGUI fallback.
- AC PDN: plane impedance vs frequency, decoupling capacitor models (C, ESR, ESL).

---

## 8. User interface – requested improvements

- **Change a power-tree item's role in place** (requested 2026-12-05): a dropdown on each item to switch
  it between *source* and *load* (later also *series element*), keeping its component, pins and return
  pins, instead of removing it and creating it again. Came up when the test board's connectors were
  renamed (input J2 → J1, output J1 → J2) and the source and load had to be recreated by hand.
  Notes for the implementation: the value means something different per role (a source's voltage
  comes from the rail, a load has a current), so switching to *load* needs a current (ask, or keep the
  last one); the pins must stay on the rail's net; the item moves between the rail's source and load
  lists in the config.

- **Stale and ineffective power-tree entries are shown without any warning** (question 2026-12-05:
  "why is J2 showing in the GND rail properties?"). Found on the test board's config (saved 18:56):
  the GND rail holds a load *J2, 20 A, pin 1, return pin 1*. It was not there at the TH-08 run (~18:35,
  GND rail empty), so it was added in between – KiBSim adds loads only through *+ Load* and
  *Auto-add loads…*, never on its own. Two problems hide behind it:
  1. *Ineffective:* GND is the return net of +24V, and a return net's own sources/loads are ignored
     (only a log note says so). The GND properties still list them as if they did something.
  2. *Stale after renaming:* it was entered when J2 was the input connector (pin 1 = GND); after the
     renaming J2 is the output (pin 1 = +24V), but the entry keeps pointing at "J2". The config stores
     references, not parts, so a renamed board silently changes what entries point at (the +24V
     source and load were affected the same way).
  Improvements: (a) on loading the config and before a run, check every power-tree item against the
  board – component exists, its pins exist and are on the rail's net (return pins on the return net) –
  and mark failing items in the list (red, with the reason) plus a warning; (b) on a rail used as a
  return net, grey out its own items with "ignored: GND is the return net of +24V" (or don't offer
  *+ Source* / *+ Load* there); (c) optionally offer to remap references after a renaming (by footprint
  position or symbol UUID, which survive the renaming).

- **Thermal tab: components are added by typing their reference** (question 2026-12-05: "why does Q1
  need to be added by reference designator? Wasn't it a list of possible devices before?"). The list
  the user remembers is the power tree's (*+ Source* / *+ Load*: a dialog listing the components on the
  rail's net, then their pads). The Thermal tab's *Add component…* was built as a plain text prompt
  (`QInputDialog`), and *Add power-tree parts* only adds regulators and loads – so a part outside the
  power tree, like the MOSFET, has to be typed. Improvement: a picker listing every footprint of the
  board (reference, value, footprint name), with a filter, multi-select, parts already in the table
  marked, and the parts flagged by the completeness check (and power-relevant ones: Q, D, U, L, F,
  R, K, T) listed first. The footprint data is already read for the completeness check
  (`thermal.board.read_footprints`).
