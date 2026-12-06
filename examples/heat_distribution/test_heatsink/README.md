# test_heatsink: 20 A low-side MOSFET switch with a heatsink on the bottom, 4 cases compared

One KiCad 10 project with the same circuit four times, so one KiBSim run shows all four results
side by side.

**The circuit** is the same as in [test_mosfet](../test_mosfet/README.md):
- J1: input connector;
- Q1: low-side MOSFET, with gate resistors R1, R2;
- J2: output connector, 20 A, returning on `LOAD_N`;
- GND track 5 mm.

**HS1** is a 100 × 100 mm finned aluminium block on the board's bottom face, held with thermal
paste. It has no pads and no bolts.

## The four copies

| Copy | Refs | Board |
|---|---|---|
| 01 | J101, Q101, J102 | **No heatsink** (reference): no planes, no vias |
| 02 | J201, Q201, J202, HS201 | Heatsink only: no planes, no vias |
| 03 | J301, Q301, J302, HS301 | Heatsink + GND planes on F.Cu, In1.Cu, In2.Cu and B.Cu |
| 04 | J401, Q401, J402, HS401 | As 03 + 16 vias in Q1's drain pad (4 × 4, 0.5 mm / 0.3 mm drill), onto LOAD_N copper on B.Cu under Q1 (5.8 × 5.9 mm, cleared from the bottom GND plane) |

**Layout:**
- **Board:** 2 × 2 boards of 60 × 20 mm, 110 mm apart centre to centre, on an A3 sheet. Each heatsink touches only its own board, and the blocks don't overlap.
- **Schematic:** the four blocks 2 × 2. Copy 01 has no heatsink symbol, so schematic and board stay in step.

**Contact face:** each heatsink has a courtyard (B.CrtYd) as its real contact face. It's the 100 × 100 mm block with holes 1 mm around J1's and J2's through-hole pads. Their soldered leads stick out, and they carry +24V, GND and LOAD_N, so the block must not touch them. KiBSim leaves the holes out of the contact.

**Vias:** the base's vias under Q1 are removed in copies 01–03; copy 04 uses them as they are.

**Zones** connect to pads solidly.

**R2's GND pad** (the gate pull-down) is joined to Q1's source pin 3 by a 0.3 mm track.

**Copy 04 in the real design:** the LOAD_N copper on the bottom sits against the block, under the solder mask and the paste. An interface that insulates reliably is needed; the mask alone isn't enough.

## Running it

1. Open `test_heatsink.kicad_pro` in KiCad 10 and open the board.
2. Start KiBSim. The config `test_heatsink.kibsim.json` is loaded automatically:
   - **Power tree:** per copy:
     - +24V_n from J{n}01;
     - a 20 A load J{n}02 returning on LOAD_N_n;
     - series element Q{n}01: 1.2 mΩ, +0.5 %/K.
   - **Thermal table:**
     - Q{n}01: θJB 2.2, Tj max 150, power computed;
     - J{n}01 and J{n}02: 0.1 W each;
     - HS{n}01: role heatsink, θSA 1.5 K/W (a typical value; replace it with the datasheet's);
     - θCS empty, so the default paste is used (50 µm at 1 W/m·K, Thermal tab).
3. **Electro-thermal → Run.** Each heatsink's contact area is outlined (dashed cyan) on the B.Cu map, with its temperature and the heat it removes.

**To compare with and without a heatsink in another project:** set the heatsink's Role to *component*, which leaves it out completely. A high θSA doesn't do the same: the block still spreads heat over the bottom face, and it still blocks that face's air cooling.

## Regenerating

`generate.py` writes the project from the base project in `base/` (`base/test_heatsink_base.*`, its own KiCad project in its own folder: one project per folder, so KiCad's project tree, backups and lock files do not mix), fills the zones and runs DRC with schematic parity, using `kicad-cli` from KiCad 10:

```
python generate.py              # write, fill zones, run DRC (expects 0 errors)
python generate.py --no-fill    # write only; then press B in KiCad to fill the zones
```

The copying is shared with test_mosfet in `../kicad_variants.py`. Run the script with the KiBSim environment, since it uses shapely and KiBSim's thermal settings.

DRC reports these warnings, none of which matter for the simulation:
- the heatsink footprint differs from its library copy (the added courtyard);
- silkscreen clipped by the board edge and by pads;
- R2's GND via in copies 01–02, which have no copper on the bottom.
