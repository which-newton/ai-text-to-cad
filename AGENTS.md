# Working in AI Text-to-CAD Workbench

Follow the [default workflow](docs/WORKFLOW.md) for new designs and revisions.
Read the project's brief and verification record before changing geometry,
interfaces or acceptance checks.

## Design from evidence

1. Ask what the part must do, where it attaches, what moves and how the person
   will know it works. Explain how to take any missing measurements. Record
   units, datums, tolerances, material and service conditions. Label estimates.
2. Write editable build123d source in millimetres. Keep the assembly datum and
   print orientation explicit. Measure the geometry against the brief, then
   export versioned STEP and STL with the workspace helpers.
3. Read back both exports and run the matching checks below on the artifacts
   that will be handed off. Clear a finding with evidence or leave it open.
   Recheck affected interfaces when dimensions, orientation or process change.
4. Record the version, artifact hashes, commands, results and open checks in the
   [verification record](templates/verification-record.md). Mark checks that
   do not apply and explain why.

## Tools to use when they apply

| Situation | Default check |
| --- | --- |
| Designing around an existing object | Start from measurements on the actual item. For calibrated photographs, use the [photo-measurement tool](tools/photo-measure/) with its target and verify critical values against a physical measurement. |
| Parts that touch, locate, move or mate | Use the [STEP fit checker](scripts/check_fit.py) or [fit helpers](scripts/fit.py) in the installed pose. Check clearance and unwanted overlap. Use an interference probe where a stop or key should block motion, and check insertion and removal poses when relevant. |
| Lofted, swept or organic geometry | Use the [STEP curve checker](scripts/check_curves.py) in several directions and at intermediate stations. Check bend radii, tangent breaks and the full envelope against the brief. [Organic design guide](docs/ORGANIC-DESIGN.md) |
| Any printable STL | Use [mesh inspection](scripts/inspect_mesh.py), [support screening](scripts/support_check.py) and a [review sheet](scripts/preview.py) in print orientation. Add sections at critical features and `--walls` where thickness matters. Inspect the generated views and findings. |
| A presentation render is useful | Render the checked geometry with the [Blender studio tool](tools/studio-render/). Keep the model version and pose with the image, and base acceptance on the measured checks. |
| A slice is available | Open the actual slice in its preview. Run support and fill analysis on [supported Bambu toolpaths](docs/TOOLS.md#toolpath-checks) and record the file hash and slicer version. Check printer envelope, filament, first-layer footprint and functional overhangs. Record incomplete checks. |
| An unfamiliar high-risk feature or process choice | Make a small, attributable test where it can answer the question. Plant a known defect when adding a geometry check so a clean result has meaning. Use the [field notes](docs/field-notes/) for worked examples. |

## Handoff and print approval

- Give the person the editable source, checked outputs and review sheet.
  Explain what passed, what changed and what still needs a measurement or trial.
- Show the intended part version, slice findings and remaining unknowns.
  **Get explicit approval before starting any print.**
- Keep CAD measurements, slicer results and physical observations separate.
  Record physical fit and function against the brief after the trial.

[Design brief](templates/design-brief.md) · [Verification record](templates/verification-record.md) · [Tool reference](docs/TOOLS.md)

## Repository checks

```sh
uv sync --locked --group dev
uv run --locked python -m pytest -q scripts projects
uv run --locked python scripts/test_audit.py
uv run --locked --script tools/photo-measure/test_fbmeasure.py
```
