# Toolpaths, extrusion and process trials

[Field notes](README.md) · [Previous chapter · orientation and support](02-orientation-support-and-strength.md) ·
[Next chapter · curves and repeated features](04-curves-and-repeated-features.md)

## Five distinct flow settings produced the same wall paths

A five-fin test used long straight wall runs to compare commanded volumetric
flows of 12, 17, 22, 27 and 32 mm³/s on one high-flow hotend with one PETG and
a 255 °C nozzle setting. A first slice applied per-object speeds to the
standard-hotend value in a process with separate standard and high-flow
settings. The high-flow paths retained the profile speeds and its cooling
rule. The resulting files commanded the same wall flows on every fin,
about 19.5 and 21.1 mm³/s for the two walls. Reading the actual extrusion
caught the error before printing.

After setting both hotend speed values, the wall paths met the five targets.
The first printed high-flow plate still had torn areas in the floors. Its solid fill
had retained the profile speed after the common flow cap was raised. The
file commanded about 47.0 mm³/s in every floor, even higher than the fastest
test wall. The short diagonal floor passes did not establish that the
machine reached this commanded speed.

The next slice set solid fill and walls per fin. The wall paths commanded
12.0, 17.0, 22.0, 27.0 and 32.0 mm³/s. The verified floor commands were
12.05, 17.06, 22.08, 27.09 and 32.07 mm³/s. The revised experiment also reversed
the fin order on the bed. After printing the torn floor patches were gone,
and the fastest two samples still showed some face or seam roughness. All
five survived the owner's hand bend test. This comparison implicates the
original floor commands, with bed position also changed. Part strength,
sustained melt rate and limits for other spools remain unmeasured.

## Turn an experiment into measurable paths

1. **Write a feature-by-feature test plan.** A wall speed change gives a
   wall experiment. If the part also uses solid fill, first layers,
   bridges or short features, decide which are controls and which should
   change per sample. Record material, spool and temperature, hotend,
   nozzle, layer height, line widths, fan and process. Give every printed
   sample an identifier that survives getting lifted from the bed.
2. **Read the resolved slice.** Inheritance can defeat a valid-looking
   override at machine, hotend, filament, process or object level.
   Reopening or saving in a slicer can re-resolve settings. The useful
   handoff file is the exact slice you intend to print. Check real
   paths for the features that distinguish the experiment. If a
   feature is missing, its planned setting has no effect.
3. **Calculate a commanded rate on a straight segment.** With relative
   extrusion in mm of filament, find the segment length from XY, the
   positive E amount and the active F feed rate. The rate in mm³/s
   is `π × (filament diameter / 2)² × E × (F / 60) / length`, with
   F in mm/min. For 1.75 mm filament, an E of 0.831 mm over a 25 mm
   move at F15000 commands about 20.0 mm³/s. That calculation applies
   to a deposited line. Isolate feature labels and object regions,
   skip retractions and travel, and account for the active coordinate
   and extrusion modes. Machine acceleration and other limits affect
   the delivered rate.
4. **Verify the whole matrix.** Compare distributions over each feature
   of each sample. Check that every fin has several long runs at the
   intended rate. Inspect stubby lines, transitions and cooling delays
   separately. On repeat plates, reverse or counterbalance positions
   and record print order so plate position and the treatment do not
   stay tied together. Change one variable at a time when you need an
   isolated cause.

## Distinguish instantaneous flow from material packing

A file can command a melt rate the hotend can supply and still command
too much plastic into a wide, closed region. In one historical solid
plate, the local commands asked for about 1.046 times the target layer
volume. At a 0.20 mm layer that corresponds to about 0.009 mm of equivalent
excess thickness per layer if everything stays in the same area. The
print had a ploughed surface and material on the nozzle. That was an
observed defect, while the equivalent thickness came from toolpaths.
Sparse infill with room between lines, a narrow region near a free edge
and a long run of fully packed layers behave differently. Use the heat map
to find the wide affected areas and check the actual feature and placement.

## Reproduce the process checks

1. Confirm that the public parser distinguishes a supported single-plate
   file from a travel-only, discontinuous, unsupported or multi-plate
   input. These cases use synthetic slices and need no printer.

   ```sh
   uv run --locked python -m pytest -q scripts/test_gcode_input.py
   ```

2. Compare a packed 60 mm square block and an otherwise equivalent block
   with wider line spacing. The synthetic packed case has 65 layers and
   a 1.046 extrusion multiplier. Its accumulated surplus trips the
   fill threshold, even though it is centred. The gapped block passes.
   Use a separate first article to qualify strength before changing a
   loaded part's wall or infill strategy.

   ```sh
   uv run --locked python -m pytest -q scripts/test_fill_check.py \
     -k 'packed_block or eighty_percent or corner_plate'
   ```

3. Run both checks on your own exported slice. Open the map or report
   alongside the slicer preview. The commands measure support and fill
   within the documented dialect. Use the separate straight-segment
   calculation to verify per-feature flow. Use a fresh report path and
   read the exit status so an older report cannot be mistaken for the
   outcome of a failed run.

   ```sh
   uv run --locked python scripts/fill_check.py plate.gcode.3mf \
     --json fill.json --png fill.png
   uv run --locked python scripts/support_check.py --gcode plate.gcode.3mf \
     --json slice-support.json
   ```

4. After approval and printing, record path settings and physical results
   separately. Inspect floor and wall separately, record defects by
   position and layer if possible, and repeat the control when moving to
   a new material, hotend or temperature. If the part must carry load,
   agree on a measured trial and margin appropriate to the application.

[Accepted G-code and exit statuses](../TOOLS.md#toolpath-checks) ·
[Verification record](../../templates/verification-record.md)
