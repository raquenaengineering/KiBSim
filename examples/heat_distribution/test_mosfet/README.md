# test_mosfet: 20 A low-side MOSFET switch, 8 copper layouts compared

One KiCad 10 project with the same circuit eight times. Each copy has a different copper
layout, so a single KiBSim run shows all eight results side by side.

Each copy uses the same circuit:
- **J1** (XT60): input, +24 V on pin 2, GND on pin 1;
- **J2** (XT60): output to a 20 A load, +24 V on pin 1, return on pin 2 (net `LOAD_N`);
- **Q1**: low-side MOSFET between `LOAD_N` (drain, pad 5) and GND (source, pads 1–3), with gate resistors R1, R2.

The full 20 A flow from J1 through the load to J2, back through Q1, and along GND to J1.

## The eight copies

Each copy builds on the previous one.

| Copy | Refs | Board |
|---|---|---|
| 01 | J101, J102, Q101 | Baseline: no copper planes, GND track 2 mm |
| 02 | J201, J202, Q201 | GND track 5 mm |
| 03 | J301, J302, Q301 | + GND plane on F.Cu |
| 04 | J401, J402, Q401 | + GND plane on B.Cu |
| 05 | J501, J502, Q501 | + GND planes on In1.Cu and In2.Cu (four GND planes) |
| 06 | J601, J602, Q601 | + second 5 mm +24V track on B.Cu |
| 07 | J701, J702, Q701 | + second 5 mm LOAD_N track on B.Cu, joined by 3 × 3 vias in Q's drain pad; 20 GND vias near Q's source pins and along the GND track to J1 |
| 08 | J801, J802, Q801 | As 07, with the +24V and LOAD_N tracks replaced by filled zones (polygons) of the same outline |

**Layout:**
- **Schematic:** 4 columns × 2 rows.
- **Board:** 2 columns × 4 rows of 60 × 20 mm boards, 4 layers, 1.6 mm, numbered left to right and top to bottom.
- Each copy has its own board outline, 10 mm from the next one, like a panel without tabs. No heat passes between copies, so a hot copy doesn't warm its neighbours.

**Nets:** each copy has its own nets: `+24V_n`, `GND_n`, `LOAD_N_n` and `TRIG_n`.

**Zones:** all zones connect to pads solidly, with no thermal reliefs; at 20 A the spokes would be the bottleneck.

**Gate pull-down:** R2's GND pad is joined to Q's source pin 3 by a 0.3 mm track. In the original board it was left unconnected.

## Running it

1. Open `test_mosfet.kicad_pro` in KiCad 10 and open the board.
2. Start KiBSim. The config `test_mosfet.kibsim.json` is loaded automatically:
   - **Power tree:** 8 rails (+24V_1 … +24V_8). Each has:
     - source J{n}01;
     - a 20 A load J{n}02 returning on LOAD_N_n;
     - series element Q{n}01: 1.2 mΩ at 25 °C, +0.5 %/K.
   - **Thermal table:** Q{n}01 has θJB 2.2 K/W and Tj max 150 °C, and its power is computed from the current. J{n}01 and J{n}02 have 0.1 W each.
3. **Electro-thermal → Run** shows all eight boards in one heat map. **DC Drop** gives the voltage drop for each rail.

The copper is about 8 times that of a single board, so a coupled thermal run takes correspondingly longer.

## Regenerating

`generate.py` writes the whole project from the single circuit in `base/` (`test_mosfet_base.*`):
- the schematic and the board with the 8 copies;
- the `.kicad_pro`;
- the KiBSim config.

It then fills the zones and runs DRC with schematic parity, using `kicad-cli` from KiCad 10.

```
python generate.py              # write, fill zones, run DRC (expects 0 errors)
python generate.py --no-fill    # write only; then press B in KiCad to fill the zones
```

To change the circuit or the baseline layout, edit `base/` in KiCad. To change the variants, edit the variant table and `apply_variant()` in the script. Then run it again. Running it twice on the same input gives the same files, because the UUIDs are derived from the base.

DRC reports these warnings, none of which matter for the simulation:
- 8 cases of silkscreen clipped by the board edge, from the connectors as in the base board;
- 16 references clipped by pads, because the 4-character references are longer;
- 3 dangling vias: R2's GND via in copies 01–03, which have no B.Cu copper.
