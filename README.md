# KiBSim (KiCad Board Simulator)

KiBSim is a native KiCad plugin for simulating the board itself. It starts with Direct Current (DC) Power Integrity (PI) analysis: PCB designers can simulate voltage drops (IR drop) on power rails and their return paths, current densities, and thermal rise directly within the KiCad Pcbnew environment, without expensive proprietary tools or complex external workflows.

KiBSim was formerly called **Ki-PIDA** (KiCad Power Integrity & Delivery Analyzer). It started as a fork of Ki-PIDA by Kevin Bralten (see [Changes from the original Ki-PIDA](#-changes-from-the-original-ki-pida)) and was renamed as it grew beyond power integrity.

## 🚀 Why KiBSim?

Modern electronics operate with tight voltage margins. An IR drop of just 30mV can lead to system instability in sub-1.0V Socs. High current densities also pose thermal risks and reliability hazards like electromigration. 

KiBSim democratizes high-end PI analysis by:
- **Ensuring Stability:** Detect voltage violations at the layout stage.
- **Reducing Iterations:** Identify "neck-down" regions and hotspots before prototyping.
- **Seamless Workflow:** Interactive layout-driven analysis without leaving KiCad.

## ✨ Key Features

- **Native Integration:** Built for KiCad 10 using the IPC API (`kicad-python`).
- **Power Tree Management:** Auto-discover power rails and manage complex hierarchies including VRM efficiency modeling.
- **Hybrid 2.5D Solver:** Fast and accurate simulation using an optimized resistive mesh approach.
- **Electro-thermal Simulation:** Board and junction temperatures from copper I²R and component losses, with convection, radiation (solder mask vs. exposed copper), heatsinks and copper resistance at temperature.
- **Multi-Rail Analysis:** Simulate complex power trees with nested regulators (Buck, LDO) and enforce correct dependency solving.
- **Return Paths:** Each rail can return on its ground net (e.g. `GND`), simulated with the return currents of every rail on it. Each load's voltage is measured against its own ground pins, and regulators are referenced to their own GND pin.
- **Project Persistence:** Automatically saves your power tree configuration (sources, loads, regulators) in the project directory, so you don't lose your setup.
- **Trace Impedance Check:** The routed tracks of chosen nets against their target impedance, with reference planes, slots, coplanar ground and differential pairs found on the board and a 2D field solver on the real stackup.
- **Visual Feedback:** Interactive heatmaps for voltage and current density, with dedicated tabs for each power rail in the system.

## 📦 Installation

KiBSim targets **KiCad 10**. Follow these steps to install and enable the plugin:

### 1. Enable the KiCad API
KiBSim communicates with KiCad via the IPC-based API.
1. Open KiCad.
2. Go to **Preferences** > **Plugins**.
3. Enable the API server.
4. Restart KiCad if prompted.
![alt text](docs/images/image-3.png)

### 2. Install the Plugin
1. Locate your KiCad plugins directory (`${KICAD_DOCUMENTS_HOME}/10.0/plugins`):
   - **Windows:** `Documents\KiCad\10.0\plugins`
   - **Linux:** `~/.local/share/kicad/10.0/plugins`
2. Download or clone this repository.
3. Copy the repository folder into the `plugins` directory (it must contain `plugin.json` at its top level).

> [!NOTE]
> KiBSim brings all of its dependencies (including its PySide6 GUI) through `requirements.txt` and does not rely on anything bundled with KiCad. It works with KiCad 10's bundled Python 3.11 or any Python 3.11+ selected in KiCad's preferences. KiCad 11 no longer bundles Python: install Python yourself (the Windows installer offers it) and select it in KiCad's preferences.

> [!NOTE]
> On first load, KiCad creates a dedicated Python virtual environment for the plugin and installs the packages listed in `requirements.txt`. The toolbar button appears only once that environment is ready. If it never appears, right-click the plugin's action in the PCB Editor preferences and choose **Recreate Plugin Environment**. The environment lives in `%LOCALAPPDATA%\KiCad\10.0\python-environments\` on Windows.

> [!TIP]
> **If the toolbar button does nothing:** KiCad 10 sometimes launches no plugin at all until the project is reopened (open another project, then yours again). You can also start KiBSim without the button: double-click `Start_KiBSim.bat` in the plugin folder while KiCad is running with your board open. The board KiBSim works on is shown in its window title.

> [!NOTE]
> **Renamed from Ki-PIDA:** the plugin identifier changed to `com.github.raquenaengineering.kibsim`, so KiCad builds a new Python environment for it on the first click (the old `…kipida-pyside6` one can be deleted). Configurations are now saved as `<project>.kibsim.json`; an older `<project>.kipida.json` is still read when there is no new file.

---

## 📖 Tutorial: Your First IR Drop Analysis

Follow these steps to perform a DC Power Integrity analysis on your board.

### 1. Launch the Plugin
Open your PCB layout in KiCad Pcbnew and click the **KiBSim** icon in the top toolbar to open the simulator.

### 2. Review Discovered Power Rails
- **Auto-Discovery:** Upon launch, KiBSim scans your board for power rails and loads any existing configuration from `<project>.kibsim.json` in your project folder.
- **Add Roots:** Identify your main input rails (e.g., `+12V_IN`, `VBUS`).
- **Return Net:** Choose the net each rail returns on (e.g., `GND`); its return pins are found automatically. `(none)` simulates the rail alone, with absolute voltages.
- **Define Regulators:** Use the **+ Regulator** button to create relationships between rails (e.g., `12V -> 5V`). KiBSim supports:
    - **Linear Regulators (LDOs):** Pass current 1:1 from input to output.
    - **Switching Regulators (Buck/Boost):** Conserve power based on efficiency (e.g., 90%).
    - **Multi-Output Support:** Handle PMICs where one component drives multiple output rails.

![alt text](docs/images/image-4.png)

### 3. Add Sources (VRMs / Power Inputs)
Identify where power enters this net:
1. Click **+ Source**.
2. Select the source component (e.g., a regulator `U1` or connector `J1`).
3. In the dialog, check the **Pads** that are connected to the power net.
4. Click **OK**.

### 4. Add Loads (Integrated Circuits / Sinks)
Identify the components consuming power:
1. Click **+ Load**.
2. Select the sink component (e.g., MCU `U2` or FPGA `U3`).
3. Enter the **Total Current (A)** consumed by this component (e.g., `0.5` for 500mA).
4. Check the **Pads** through which the current is drawn.
5. Click **OK**.

![alt text](docs/images/image-5.png)

### 5. Run the Simulation
Before running, you can adjust the **Mesh Resolution (mm)**. A value of `0.1mm` is usually sufficient for accurate results.
- Click **Run Simulation**.
- The solver analyzes the power tree topology to determine the correct solution order (Leaf-to-Root) for current propagation.
- Example: For a `12V -> 5V -> 3.3V` chain, it solves 3.3V first, applies that load to the 5V rail, solves 5V, and finally solves the 12V input.

### 6. Analyze Results
Once "Simulation Success" appears, the UI will jump to the **Results** tab.

- **Rail Selection:** A tab will be created for each power rail in your system.
- **Per-Rail Visualization:** Inside each rail's tab, you can view:
    - **3D View:** All copper layers of the net stacked in 3D. Drag to rotate, scroll to zoom. Hover to see the layer and voltage under the pointer.
    - **Layer Views:** An interactive 2D voltage map for every copper layer, in stackup order. Pan and zoom with the mouse, hover to see the voltage next to the pointer (and the coordinates above the plot), and drag the colour bar handles to adjust the scale.
    - The hover value is the solved voltage of the mesh cell under the pointer (resolution = mesh resolution), not a value read back from the colours.
- **Keyboard shortcuts** (Results tab):

  | Key | Action |
  |---|---|
  | `1` – `9` | Show rail 1–9 (tabs are numbered), keeping the same view (e.g. F.Cu) |
  | `Tab` / `Shift+Tab` | Next / previous rail, keeping the same view |
  | `←` / `→` | Previous / next view of the rail (3D, then each layer); stops at the first / last view |
  | `C` | Fit the board to the canvas (2D and 3D) |
  | `F` | Toggle full screen; `Esc` also leaves full screen |
  | `Ctrl+S` | Save the configuration (power tree and settings) to `<project>.kibsim.json`, from any tab; also in the Electro-thermal and Trace Impedance windows (status-bar message, no popup). The bottom bar always shows **Saved** (green) when the power tree and settings match the config file, or **Unsaved changes** (red) when they differ or nothing has been saved yet |
- **Board outline:** The Edge.Cuts outline is drawn on every view as a position reference, and the 2D maps open framed on the whole board.
- **Silkscreen / Solder mask** (checkboxes next to the scale settings, also in the Electro-thermal window; Trace Impedance has *Silkscreen* above its map): the front silkscreen (component outlines, visible references and fields, board text, as KiCad renders them) is drawn as thin white lines on every view; the front solder mask is a translucent green layer on the F.Cu map and on the top of the 3D view, with its openings (pads, mask openings) left clear. Both on by default; switching them updates the views at once. Saved in a `"view"` section of the config, shared by the windows (written only once changed).
- **Colours:** blue = least drop, then green, yellow, red = most drop. On a supply rail red is the lowest voltage; on a return net (e.g. GND) red is the highest ground rise.
- **Advanced: copper at its simulated temperature** (checkbox next to the scale settings): the DC run is coupled with the board temperature, using the **Electro-thermal settings saved in the project's config** (cooling, component powers, see below). The drops are then those of the copper at its temperature, shown here as usual, with a summary line (hottest point, iterations). If no Electro-thermal settings have been saved yet, or the temperature simulation fails, a message asks to fix that in the Electro-thermal window first. Saved in the `"dc"` section.
- **Scale range (%):** The colour scale spans this percentage below each rail's maximum voltage; anything lower shows as red. **Auto** spans each rail's simulated minimum to maximum instead. Return nets always use their full range. On these full ranges, a difference below the readout's resolution (0.1 mV) counts as no drop and is shown blue; a rail with no drop at all is always blue. Changing either updates all plots instantly, without re-running. Both are saved with the configuration (*Save Config*), in a `"dc"` section of `<project>.kibsim.json`.

> [!TIP]
> Use the **Enable Debug Log** checkbox if you encounter issues during meshing or solving to see more detail in the Log tab.

## 📏 Trace Impedance

Checks the impedance of the tracks **as routed** against a target, for the nets you choose. Open it from the start window (**Trace Impedance**).

1. **Nets & Targets:** every net with tracks is listed. Differential pairs are recognised by their names: KiCad's `…P`/`…N` and `…+`/`…-`, plus `…H`/`…L` for CAN (`CANH`/`CANL`). Both nets must exist; **Select pairs** checks them all. Each net can have its own target (pairs: Zdiff, kept the same for both nets); empty uses the default target (single-ended 50 Ω, differential 100 Ω). The **Tolerance** sets what counts as on target.
2. **Run Check** reads the board again (tracks, zone fills, stackup) and walks each track in 0.1 mm steps, looking at what surrounds it:
   - **Reference planes:** the nearest layer above and below whose zone fills of *other* nets cover the track, with a margin of half the track width plus the distance to that layer. A split or slot in the plane under the track, or a plane that ends too close to it, shows up as **no reference**.
   - **Coplanar ground:** zone fills of other nets beside the track on its own layer, when closer than 3× the height above the plane (further away they change Z0 by less than 1 %).
   - **Pair partner:** the other net of the pair beside the track, up to 10× the height (pairs couple further than ground does).

   Lengths with the same surroundings form a **section**; each distinct cross-section is solved once.
3. **Results:** one row per section: layer, structure (microstrip, stripline, embedded/asymmetric, coplanar, differential), width, gaps, length, Z, deviation from target, effective εr and delay. Pairs compare Zdiff: coupled sections from the pair's odd mode, uncoupled parts (e.g. fan-outs) as 2 × Z0. The map shows the checked tracks coloured by status (green on target, blue low, red high, magenta no reference) over the other tracks of the board; selecting rows highlights their sections. Changing the tolerance recolours without re-running.

**How it is solved:** a 2D quasi-static field solver (finite volumes on a graded grid) solves the cross-section with and without the dielectrics, giving Z0 = 1/(c·√(C·C0)), εr eff = C/C0 and, for pairs, the even and odd modes. It is checked against exact results (stripline, coupled stripline: within 0.6–0.8 %) and Hammerstad–Jensen microstrip (within 1.2 %). It takes the real stackup into account: each dielectric layer with its own εr, copper thickness, and solder mask (conformal, over the board and the tracks).

**The stackup** comes from Board Setup. KiCad 10's API does not return the dielectric constants, so they are read from the saved `.kicad_pcb` file: save the board after changing the stackup. The stackup used is shown under the net list.

**Limits:** quasi-static (no losses, frequency dependence or copper roughness); rectangular track cross-section (no etch trapezoid); planes and coplanar ground count only as zone fills (tracks and pads of other nets are other signals); a pair's two tracks are taken as equally wide (their mean) with the same ground beside both.

Settings (selected nets, targets, tolerance) are saved in the `"impedance"` section of `<project>.kibsim.json`, next to the DC power tree.

## 🌡️ Electro-thermal

Board and component temperatures from the copper's I²R losses and the components' power. Open it from the start window (**Electro-thermal**). It uses the **same power tree** as DC Drop (same config file), so sources, loads and regulators are not entered twice.

**Heat sources**
- **Copper:** the I²R loss of every connection of the DC mesh (tracks, planes, vias), of every simulated rail and return net.
- **Regulators:** linear (Vin − Vout) × Iout, switching Pout × (1/η − 1), put into the regulator's **input** footprint (its output pins are often given on a capacitor).
- **Your own values** per component (the usual input of board thermal tools): the **Thermal** tab, footprint fields (see below) or a **CSV** import.
- **Loads:** a load of the power tree says where current goes, **not** what heats, so by default it adds no heat (a connector passing power on stays cool; the log lists the loads not counted). Set *Load V×I* to *yes* per load, or *All loads dissipate V × I*, for parts that really burn what they draw (e.g. an IC).

**The board model** (2.5D finite volumes, one node per grid cell per copper layer, *Thermal grid* 0.5 mm by default):
- conduction through **all copper of every net** (planes and pours spread the heat even when they carry no current), the dielectric (FR4 ≈ 0.8 W/m·K in-plane, 0.3 through) and the **plated barrels** of vias and through-hole pads;
- cooling of both faces by **convection** (presets: still air horizontal / vertical, forced air; or your own h) and **radiation**, with the emissivity of the **solder mask** (0.9) where the board is covered and of the **copper finish** where the mask is open (ENIG ≈ 0.05, HASL ≈ 0.12, bare/OSP ≈ 0.1, from Board Setup); the mask's own small thermal resistance is included.
- **Solder-mask openings as KiCad makes them** (the same in the model and in the display's mask overlay): pads whose padstack includes the mask layer (a copper-only pad stays covered, a mask-only pad is an opening), grown by their mask margin (the pad's own, else the board's pad-to-mask clearance), mask graphics on the board and in footprints, and vias that are not tented (the board's tenting, or the via's own setting). The mask's **thickness** comes from the board stackup (enter your fab's value **over copper**; KiCad's default is 10 µm), its conductivity is *Solder mask k* (0.25 W/m·K, LPI mask) in the Thermal tab.

**Components** (JEDEC two-resistor model): the power goes into a junction joined to the board under its pads by **θJB** and to the air by **θJC** plus the case-to-air path (the body's convection and radiation, or a heatsink's **θCS + θSA**). This gives the **junction temperature**. Without θJB the power goes straight into the pads (board temperature right, no junction temperature). Use θJB and θJC from the datasheet's thermal table, **not θJA**: it was measured on a test board, which is already being simulated.
- Role **heatsink**: a heatsink footprint, no power, one node at a single temperature (a solid aluminium block), joined to the air by its **θSA** (datasheet, e.g. ~1–2 K/W for a finned 100 × 100 mm block in still air):
  - **pressed on the board** (paste or adhesive): a heatsink footprint **without pads** touches the board over its outline on its own side – its **courtyard** (F/B.CrtYd) if it has one, else the outline of its graphics – clipped to the board. Outlines drawn **inside the courtyard are holes** in the contact face (e.g. 1 mm around through-hole pads the block must not touch; an outline inside a hole is contact again). Per cell, in series: the **solder mask** where it covers the board (stackup thickness / *Solder mask k*), then the interface: its **θCS** (K/W over the whole contact area) if given, else the *Heatsink paste* layer (50 µm at 1 W/m·K by default). The covered part of the face loses its air cooling. The results give the heatsink's temperature, the heat it removes, the contact area, θCS used, how much of it is under mask and the board-to-heatsink resistance; its contact area is outlined (dashed cyan) on the map of that side;
  - **soldered pads** join it to the board too (*heatsink contact* 0.1 K/W per pad); with pads, draw its courtyard as the contact face to have both;
  - **warnings** when the contact area touches exposed copper of several nets (they would be shorted through the heatsink: use an insulating interface or keep the contact face off them) or through-hole pads (their soldered leads stick out: the heatsink cannot sit flat there – draw the real contact face as the courtyard). The model still assumes full contact.
- Role **fixed**: pads held at a temperature (cold plate, chassis).

**Footprint fields** (read from the board; the Thermal tab overrides them per value): `Thermal_P` (W), `Thermal_RthJB`, `Thermal_RthJC`, `Thermal_RthCS`, `Thermal_RthSA` (K/W), `Thermal_Role` (`component` / `heatsink` / `fixed`), `Thermal_T` (°C, for `fixed`), `Thermal_TjMax` (°C). Units in the text are ignored ("1.2 W", "35 K/W").

**CSV import / export** of the component table (*Import CSV...*, *Export CSV...*): columns `ref, role, power_w, load_power, theta_jb, theta_jc, theta_cs, theta_sa, fixed_c, tj_max` in any order; friendlier headers work too (`Reference`, `Power (W)`, `RthJB`, `Tj max (°C)`...), other columns are ignored. Comma, semicolon or tab separated, decimal comma accepted. Importing replaces the rows with the same reference and adds the others.

**Temperature limits:** give a component a **Tj max** (table or `Thermal_TjMax`) and the results list it as **OVER** or within its limit, with the margin. The junction temperature is checked where there is one (θJB given), otherwise the board temperature under its pads. Components over their limit are also flagged in the log.

**Series elements** (power tree, *+ Series*): a part the rail's return current passes through – a low-side MOSFET switch, a shunt, a fuse. It joins two nets: the current enters on the *from* net (e.g. the drain, pin 5) and leaves on the *to* net towards the return net (e.g. the source pins 1–3 on GND), with a resistance (R_DS(on) at 25 °C) and an optional temperature coefficient (%/K; R_DS(on) typically ~0.5 %/K, about 1.5× at 125 °C). The load whose current goes through it sets its **Return net** (load dialog) to the from net – e.g. the output connector's pin 2 on the drain net. KiBSim then follows the current round the whole loop: the drain net and GND are solved with the current entering and leaving at the right pins (the from pins sit at V(to pins) + I·R), the part dissipates I²·R(T) in its footprint (electro-thermal: at its junction or board temperature each coupling round, unless a power is entered for it), and the load sees every drop of the loop. DC Drop lists each element's current, resistance, drop and loss. Chains (a switch then a shunt) work; parts in the supply path (high-side switches) are not supported yet.

**Completeness check** (the model only heats what it is told about, so a part that carries the current but has no power, e.g. a MOSFET switch, would otherwise stay silently cold):
- *Incomplete current path:* a load whose current returns on a net that is not simulated (e.g. a low-side switch's drain net), whose return pins are not set, or a return net without a source return pin.
- *Parts on the current path without a power:* transistors, diodes, ICs, inductors, fuses, resistors, relays, transformers (Q, D, U, L, F, R, K, T) joining two nets of the current path with no power given or computed.
- *Unknown is not 0 W:* an explicit 0 W (table or `Thermal_P = 0`) means "checked, negligible" and silences the warning for that part; an empty value keeps warning.

Before a run, missing heat sources are listed in a dialog: **Edit components** (adds the flagged parts to the table and opens the Thermal tab), **Run anyway** or **Cancel**. In the results, a **yellow banner** names what is missing; on the layer maps, parts carrying heat are outlined and labelled (e.g. "U3 0.65 W") and flagged parts get a dashed magenta outline ("? Q43: no power"); the summary has a **Heat sources** section: copper loss per net, each component's power and origin, the loads not counted as heat, and what is missing. The findings are also logged as warnings.

**Coupling:** with *Copper resistance follows the temperature*, each DC mesh connection's resistance is raised by 0.393 %/°C at its temperature and the power tree solved again (meshes reused), until the temperatures match those the resistance was taken at (within 0.1 °C). When the copper's self-heating is strong, each round closes only part of the gap; the steady trend is then extrapolated, which typically settles in about 6 rounds.

**Results:** a **Temperature** tab (3D view and a map per copper layer, blue = ambient, red = hottest; hover for the temperature), the hottest point, the heat balance (copper + components = heat to the air), the pass/fail list against Tj max, and per component its power, board temperature under its pads and junction temperature. This window shows the temperatures only: the power tree is solved underneath (it sets the copper heat), but its voltage drops belong to the DC Drop window (see its advanced option below).

**Checked against analytic results:** uniform heating with convection (exact), with radiation (to 0.05 K), a heated copper strip with fixed ends (parabola, within 3 %), the drop through the dielectric (1 %), a via barrel (0.5 %), and the junction/heatsink models. Limits: steady state only; air flow as one coefficient per face; component bodies as a single case-to-air path; the board edges do not cool.

Settings and the component table are saved with the power tree (*Save Config*) in the `"thermal"` section of `<project>.kibsim.json`.

## 💾 Saved results

To look at a result again without simulating, every simulation window (DC Drop, Electro-thermal, Trace Impedance) has **Save Results…** and **Load Results…**.

- **The last run is always kept.** Each finished run is written to `<project dir>/kibsim-results/last_<kind>.kibsimres` (`last_dc`, `last_thermal`, `last_impedance`). The next finished run of the same kind overwrites it. A failed or stopped run leaves the previous file in place.
- **Other results only when saved:** *Save Results…* writes the results shown to a file you name (default `<project>_<kind>_<date>_<time>.kibsimres` in `kibsim-results/`). Those files are never overwritten automatically.
- **Loading** shows the results exactly as after the run: maps, 3D view, tables, limits and warnings. A header above the results says they're loaded and when they were simulated. It also warns when:
  - the results belong to another board;
  - the board has changed since the run (the saved `.kicad_pcb` differs);
  - the current settings differ from the ones of the run. The differences are listed, e.g. `thermal.components[HS201].theta_sa: run 5.0, now 1.5`, and *Restore the saved settings* puts the run's settings back into the window (the config file is not saved until you save it).
- A file holds results of one simulation type, and the other windows refuse it.

A `.kibsimres` file is a zip archive containing:
- `meta.json`, readable in any editor: the simulation type, KiBSim version, dates, the board and its fingerprint, and the settings used;
- the result data.

Loading accepts only KiBSim's own data types, numpy arrays and shapely geometry, and refuses anything else. A file saved by an incompatible KiBSim version gives a message to run the simulation again.

Results files can be large and can be regenerated, so `*.kibsimres` and `kibsim-results/` are in `.gitignore`.

## 🧰 Troubleshooting

### Clicking the KiBSim button does nothing

KiCad 10 sometimes does not launch IPC plugins at all: no window, no error, and other IPC plugins
fail the same way. It has been seen after restarting KiCad, and when the **schematic editor is opened
before the PCB editor** in a project; opening the PCB editor first, or reopening the project, makes
the button work again. This is on KiCad's side: KiBSim never gets to run.

To tell which case you have, look at **`%TEMP%\kibsim_starts.log`** (e.g.
`C:\Users\<you>\AppData\Local\Temp\kibsim_starts.log`). KiBSim adds one line per start, first
thing, before anything else is loaded, and one per outcome; the file keeps the last 500 lines:

```
2026-12-06 10:15:02  pid 18244   start      KiBSim 0.5.1, KiCad button, Python 3.11.9 (...\pythonw.exe)
2026-12-06 10:15:04  pid 18244   connected  board test_mosfet.kicad_pcb, project test_mosfet
```

| What the log shows after your click | Meaning | What to do |
|---|---|---|
| No new `start` line | KiCad did not launch the plugin | Open the PCB editor first (close the schematic editor, or reopen the project), or use `Start_KiBSim.bat`. Also look at the warning icon at the bottom right of the PCB editor: since KiCad 10.0.1 it shows plugin output and launch errors |
| `start`, then `no board` | KiBSim ran but found no board | Open the board in the PCB editor of the **first** KiCad instance started (only that one serves the API on Windows) and press Retry |
| `start`, then `failed` | KiBSim stopped with an error | The line names the error; the detailed log of the last run is `%TEMP%\kibsim_entry.log` (rewritten on every start) |

`Start_KiBSim.bat` in the plugin folder starts KiBSim without the button (its lines say `manual`).
It uses the Python environment KiCad made for the plugin, so the button must have worked once on that
computer. If the environment itself is broken, right-click the KiBSim action in KiCad's
**Preferences → Plugins** and choose **Recreate Plugin Environment**.

## 🛠️ Technical Overview (For Developers)

KiBSim is built on a modular architecture designed for performance and maintainability. (The Python package is still called `kibsim`; it will be renamed separately.)

### Project Layout
```
plugin.json            KiCad IPC plugin manifest (must stay at root)
ipc_entry.py           Entry point launched by KiCad (thin launcher)
requirements.txt       Runtime deps KiCad installs into the plugin env
pyproject.toml         Dev metadata, optional deps, pytest config
resources/             Plugin icons (24/48 px) referenced by plugin.json
tools/                 Dev scripts (make_icon.py regenerates the icons)
kibsim/
  app.py               KiCad IPC connection + app bootstrap
  core/                Domain models, config persistence, saved results (pure Python)
  kicad/               Board access via kipy: net discovery, geometry extraction
  simulation/          Mesh generation, sparse DC solver, multi-rail power-tree solve
  impedance/           2D field solver, cross-sections from the stackup, board impedance check
  thermal/             Board thermal model, component models, DC coupling
  visualization/       Result preparation for display (mesh -> per-layer grids)
  ui/                  PySide6 (Qt) main window, panels and dialogs
tests/                 pytest suite
docs/images/           README screenshots
```

### Development Setup
```
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -e .[dev]
.venv\Scripts\python -m pytest
```

### Architecture
- **Extractor (`kibsim/kicad/extractor.py`):** Interfaces with the KiCad API to pull filled zone geometry, track layouts, and physical stackup data.
- **Mesher (`kibsim/simulation/mesh.py`):** Discretizes continuous copper geometry into a 2D/3D resistive grid (Rasterization).
- **Solver (`kibsim/simulation/solver.py`):** Uses an Admittance Matrix (Stamps method) and optimized SciPy sparse solvers (SuperLU/CG) to solve the electrical system.
- **Results view (`kibsim/ui/results_view.py`):** Interactive per-layer voltage maps and a 3D layer stack, drawn with pyqtgraph (OpenGL for 3D) from per-layer grids built by `kibsim/visualization/layer_grid.py`.

### Methodology
The tool utilizes a **Hybrid 2.5D Finite Difference Method (FDM)**. It represents PCB layers as 2D grids of resistors connected vertically by via/PTH resistor elements. This provides the ideal balance between the speed of a 2D solver and the accuracy of a full 3D FEM for planar PCB structures.

### Stack
- **Languages:** Python 3.11+ (KiCad 10 runs plugins on its bundled Python 3.11)
- **UI:** PySide6 (Qt 6)
- **Math:** NumPy & SciPy
- **Geometry:** Shapely

## � Current State (Alpha)

As of the current version, KiBSim implements a functional end-to-end pipeline for DC IR drop analysis.

### Capabilities:
- **Comprehensive Extraction:** Extracts tracks, pads, and filled zones (respecting thermal reliefs and voids) from KiCad 9.0+ boards.
- **3D Meshing Engine:** Converts geometry into a resistive mesh across multiple layers, correctly modeling via and PTH conductances.
- **Robust Linear Solver:** Solves the circuit using SciPy's sparse matrix backend. Includes island detection to warn about floating sections of copper that could cause numerical issues.
- **Automated Diagnostics:** Detects isolated copper nodes and disjoint electrical islands during the solve phase.

### User Experience:
- **Automated Rail Discovery:** Instantly find power nets based on zone connectivity.
- **Granular Control:** Assign sources and loads down to the individual pad level.
- **In-Memory Visualization:** Instant generation of color-coded heatmaps to inspect voltage distribution without exporting files.

## �🗺️ Roadmap

- **Phase 1 (Current):** DC IR Drop, basic thermal checks, and power tree UI.
- **Phase 2:** AC Impedance Analysis ($Z$ vs Frequency) and decoupling capacitor optimization.
- **Phase 3:** Full 3D Thermal modeling with airflow convection.


---

## 🔀 Changes from the original Ki-PIDA

This repository is a fork of the original Ki-PIDA plugin by Kevin Bralten (`kbralten`). The simulation method (resistive mesh plus sparse DC solver) is the same. The fork targets KiCad 10/11, replaces the user interface, and fixes several simulation bugs (see [Bug fixes](#-bug-fixes)).

### Platform and packaging
- **Targets KiCad 10, ready for KiCad 11.** KiCad 11 no longer bundles Python, wxPython or the SWIG API, so the plugin brings every dependency through `requirements.txt` and relies on nothing shipped with KiCad. It runs on Python 3.11 (KiCad 10's bundled interpreter) up to 3.14.
- **New dependencies:** `PySide6-Essentials` (Qt 6 UI), `pyqtgraph` (plots) and `PyOpenGL` (3D view). wxPython is no longer used.
- **Own plugin identity:** `com.github.raquenaengineering.kibsim`, shown as *KiBSim* (until the rename: `…kipida-pyside6`, *Ki-PIDA (PySide6)*). It can be installed next to the original plugin without the two sharing a Python environment.
- **Exact version in the window title**, e.g. `KiBSim v0.5.1+g6fc1a1e`: release number plus git commit when running from a checkout, followed by the board it works on. The same version is written to the log.
- **New toolbar icon** in 24 px and 48 px (HiDPI): a Z-shaped trace between two pads, coloured like a heat map. It is generated by `tools/make_icon.py`.

### Project structure
- All code moved into a `kibsim/` package: `core/` (models, config), `kicad/` (board access), `simulation/`, `visualization/`, `ui/`. Only `plugin.json`, `ipc_entry.py` and `requirements.txt` stay at the root, because KiCad needs them there.
- `pyproject.toml` for development, with `pip install -e .[dev]` and pytest configured.
- The multi-rail simulation was moved out of the UI into `kibsim/simulation/system.py`, so it can be tested on its own.
- Unused code for the old SWIG API was removed.

### User interface
- **Ported from wxPython to PySide6 (Qt 6):** main window, power-tree editor, net picker, component selector and regulator dialog.
- **The simulation runs in a background thread.** The window stays responsive during a solve, and log lines appear as they are produced.
- **Timing:** a live elapsed-time counter while running, plus per-rail and per-phase timings (geometry, mesh, setup, solve) and the plot rendering time.
- **Interactive results (pyqtgraph) instead of static matplotlib images.** Plots build about 30× faster:
  - a 2D voltage map per copper layer, with pan/zoom and a draggable colour bar
  - a 3D view with all copper layers stacked, which you can rotate and zoom, with its own colour bar
  - the board outline (Edge.Cuts) drawn on every view
  - the voltage under the mouse pointer shown next to the cursor, in 2D and 3D
  - **Scale range (%)** / **Auto** re-colour all plots instantly, without re-running (formerly *Max Drop %*)
  - layer tabs in board stackup order
- **Keyboard shortcuts** on the Results tab: `1`–`9` rail, `←`/`→` view, `C` fit to canvas, `F` full screen. Rail tabs are numbered to match.

### Tests
- From 22 tests (3 failing) to 80 passing tests, run on Python 3.11 and 3.14.
- New tests cover the multi-rail solve, pad/via geometry, board outline, results views, keyboard shortcuts and the UI dialogs (run headless).

---

## 🐞 Bug fixes

All of these exist in the original plugin. Most were found by running the fork against a real 4-layer test board in KiCad 10.

| Bug | Effect | Fix |
|---|---|---|
| **Pad rotation ignored.** KiCad's API reports pad angles as `Angle` objects; converting them with `float()` failed silently and the angle became 0°. | Every rotated pad had the wrong shape: on the test board, 190 of 297 pads on F.Cu. Tracks could miss a pad entirely, leaving floating copper islands with no source (shown at 0 V). | Pad outlines now come straight from KiCad (`get_pad_shapes_as_polygons`): exact shape, rotation, rounded corners, ovals and custom shapes. A corrected fallback reads the angle properly. |
| **Circle pads drawn as squares.** Shape code `0` (*unknown*) was treated as a circle, and the real circle code `1` as a rectangle. | Round pads were too large; unknown shapes were drawn as circles. | Correct shape codes; ovals drawn as rounded slots. |
| **Via resistance about half the real value.** Vias have no `width` field in the current API, so a default 0.6 mm was used, and the barrel was computed from that pad size instead of the drill. | Plated via barrels had about 2× too much copper, so voltage drop through vias was underestimated. | Pad size and drill are read from the via's padstack (e.g. 0.5 mm pad, 0.3 mm drill), and barrel resistance uses the drill. |
| **Through-hole pad resistance fixed at 1000 S.** The drill size was read from a field that doesn't exist, so a fixed value was used. | Layer-to-layer resistance of through-hole pads was wrong (about 2.7× too high for a 0.95 mm drill). | Drill read from the padstack. |
| **Regulator input current counted twice.** The code adding a regulator's input current as a load was duplicated. | Rails feeding regulators carried double the current, so their drop was overestimated. | Current is applied once; covered by tests for linear and switching regulators. |
| **False "isolated copper islands" warnings.** Connectivity was checked *after* the source pads were fixed to their voltage, which cuts their matrix rows. | Every rail reported islands, hiding real disconnections. | Connectivity is checked on the copper network before the sources are applied; only real islands are reported. |
| **Ground rails could not be colour-mapped.** The colour scale was "Max Drop % below the maximum", which is zero range for a 0 V rail. | GND maps were a single flat colour. | Ground-like rails use their actual voltage range. |
| **Layer order by layer number.** Since KiCad 9 the layer numbers no longer follow board order (B.Cu comes before the inner layers). | Layer tabs were shown out of order. | Layers follow the board stackup. |
| **Broken tests.** The tests used the removed SWIG `pcbnew` API, imported a module that didn't exist, and replaced `wx` for the whole test run. | 3 of 22 tests failed and others were unreliable. | Tests rewritten for the current API. |

**Pad rotation bug, before and after,** on a +5V net around an inductor pad. The dashed outline is where the pad really is on the board. Before the fix the pad was drawn unrotated (the purple block), the track did not reach it, and that copper was left floating at 0 V. Note also the round pad at the bottom left, previously drawn as a square.

![Pad rotation bug: before and after](docs/images/bugfix-pad-rotation.png)

Effect on the same test board, whole simulation at 0.1 mm mesh:

| Rail | Before | After |
|---|---|---|
| +5V | 0.000 – 5.000 V, a 312-node copper island with no source | 5.000 V, fully connected |
| 24 V input (VCC) | 8.82 mV drop | 8.69 mV drop |
| GND | 1.01 mV drop | 1.13 mV drop |
| Warnings | 4 island reports | none |

---

## 🖼️ New user interface

Toolbar icon: ![KiBSim icon](resources/kibsim-48.png)

**Power tree and configuration:** rails on the left; sources, loads and regulators of the selected rail on the right; global settings at the bottom.

![Power tree and configuration tab](docs/images/ui-power-tree.png)

**Regulator dialog:** input and output rail, component and pads, regulator type and efficiency. The name is generated automatically.

![Regulator dialog](docs/images/ui-regulator-dialog.png)

---

## 📊 Simulation results

Results from the 4-layer test board, 0.1 mm mesh, 3.6 A load on the 24 V input rail. The status bar shows the run time (about one minute here, almost all of it for the ground net's one million mesh nodes).

**2D layer map, 24 V rail on F.Cu.** The voltage falls from the input towards the load. The colour scale (then called *Max Drop %*, now *Scale range*) is set to 0.1 % because this drop is only about 9 mV. (Screenshot taken with the earlier viridis colours.) The label next to the cursor shows the voltage at that point.

![2D voltage map of the 24 V rail](docs/images/result-2d-layer.png)

**Ground plane (In1.Cu).** The ground return current spreads from the connector (bright spot) towards the load (darker region, about −1 mV).

![Ground plane voltage map](docs/images/result-gnd-plane.png)

**3D view of the 24 V rail.** All four copper layers stacked, with the board outline on each. Hovering shows the layer and voltage under the cursor.

![3D view of the 24 V rail](docs/images/result-3d.png)