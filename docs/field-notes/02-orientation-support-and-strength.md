# Orientation, support and strength

[Field notes](README.md) · [Previous chapter · measurements and fit](01-measure-and-fit.md) ·
[Next chapter · process trials](03-toolpaths-and-process-trials.md)

## A lid with a 12.6 mm screw-well bridge

A small cover had recessed screw wells and a raised label plate. The slice
reported that it used no support. When printed, the 12.6 mm screw-well
ceilings and portions of the raised plate came out as strings. Support
generation had been off, so the reported absence of support described the
slice setting. The bridges had reached the printer without an assessment
of where the extrusions would land. An independent section-by-section check
would have put the unsupported areas in the review.

Look at the screw well in section. A decorative lip can tolerate something
that would stop a screw head from seating flat. A short bridge interrupted
by a clearance hole can leave paths with a free end. Inspect the intended
paths around the hole, seat or sealing land, and where the printer can put
removable support. The geometry alone cannot show which extrusion the
slicer will classify and place there.

## Choose a build orientation against the part's job

1. **Mark the critical surfaces.** Identify the contact and seal faces,
   locating edges, bearing seats, ports, slender tabs, cosmetic faces and
   surfaces that can accept support scars. Decide which interfaces get a
   section in the review sheet. A face-down assembly datum may be flat
   while a recessed nut seat in the same part becomes a ceiling.
2. **Mark the load paths.** Draw the load direction from its point of
   application to the mounts. For a snapping or bending arm, look at
   where tensile stress opens the root and whether it crosses layer
   interfaces. Watch for thin roots, sharp grooves, holes and seams
   crossing the same section. Turning the part may move those forces
   into continuous paths but put a mating surface onto support. Compare
   the two orientations explicitly.
3. **Inspect how support comes out.** A bore, latch or closed slot may
   accept a slicer's support with no practical removal path. A branch
   anchored on the plate can still lean through a side opening. Check
   the contact and approach in the layer preview. If a support tool
   cannot reach it, consider an open-end slot, tapered ceiling, different
   orientation or a split part with a positive locating joint.
4. **Check the intended physical failure mode.** Test insertion force,
   retention after repeated use, or bending at a known load as the
   requirement dictates. A hand flex is useful for screening obvious
   weakness. Record it as a hand flex. A load claim needs the fixture,
   span, force direction and magnitude, rate or hold time, and the
   observed outcome.

## Reproduce the difference between span and reach

1. Run the isolated regression tests for a ledge, a bridge, a slotted
   bridge and a floating island. They start from dimensioned synthetic
   meshes, so you can concentrate on the geometry classification.

   ```sh
   uv run --locked python -m pytest -q scripts/test_support_check.py \
     -k 'cantilever_ledge or bridge_span or long_bridge_needs or slot_through or floating_island'
   ```

   A cantilever has an unsupported reach from one anchored side. A
   bridge spans between anchors. An opening in a bridge can break
   that load path for some extrusions. The default support limits are
   screening values for 0.2 mm layers with a 0.4 mm nozzle in the
   original PLA/PETG workflow. The anchor pattern and suitability for
   the actual print are separate questions.

2. Put your own STL in each candidate print orientation, with its print
   base at Z=0. Check the mesh and review the section through the feature.

   ```sh
   uv run --locked python scripts/support_check.py part.stl \
     --layer 0.2 --json mesh-support.json --png mesh-support.png
   uv run --locked python scripts/preview.py part.stl --section y=12.5 \
     --output orientation-review.png
   ```

   Use the actual layer height and section coordinate. A map is written
   when there are findings. For each region, record the feature, reach
   or span, support decision, likely scar, and removal path. Compare
   the candidate orientations on total print time, material and the
   functional consequences.

3. Slice the chosen orientation and run the toolpath check. Confirm that
   support exists immediately below the region where the paths need it.

   ```sh
   uv run --locked python scripts/support_check.py --gcode plate.gcode.3mf \
     --json slice-support.json --png slice-support.png
   ```

   If you have no slicer set up, the next command exercises the two
   controlled toolpath cases. One ledge has supporting paths beneath it.
   The other has the same unsupported feature with nothing underneath.

   ```sh
   uv run --locked python -m pytest -q scripts/test_support_check.py \
     -k 'gcode_ledge_without_support or gcode_ledge_over_support'
   ```

4. Before committing an entire assembly to a process choice, use a small
   coupon with the same material, orientation, section and loading mode.
   A solid test bar does not exercise a screw seat or a thinned snap
   root. Inspect and measure the critical feature, then test the function
   under agreed conditions.

[Support tool and input requirements](../TOOLS.md#review-sheet-and-support-screening) ·
[Verification record](../../templates/verification-record.md)
