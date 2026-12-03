# Working in AI Text-to-CAD Workbench

Read the [workflow](docs/WORKFLOW.md) and the project's brief and verification
record before changing geometry, interfaces or acceptance checks.

## Design and verify

- Record the part's job, measurable acceptance criteria and evidence for
  each interface. Flag estimates and unknown dimensions.
- Treat the Python build123d program as the source of the part. Use mm and
  document the mating datums and print orientation. Use the workspace
  helpers for versioned exports, file read-back and manifests.
- Measure the constructed geometry against the brief. Test intended
  clearance and intentional interference separately. Use a defect of known
  size to verify a new check.
- Review the actual mesh and the face-on and sectional views. Inspect the
  support findings and state what matters for this part.
- When a slice is available, check the actual paths and record its identity
  and slicer version. Keep failed and incomplete results visible.

## Handoff

- Name the part version, source and reviewed artifacts. Say which commands
  ran, which requirements they cover, and what remains open.
- Show the review sheet, slice findings and limitations to the person who
  approves the print. **Get explicit approval before starting any print.**
- Keep CAD results, slice results and physical observations separately in
  the verification record. Tie any carried-forward finding to the version
  and conditions under which it was established.

[Design brief template](templates/design-brief.md) · [Verification record template](templates/verification-record.md)

## Repository checks

```sh
uv sync --locked --group dev
uv run --locked python -m pytest -q scripts projects
uv run --locked python scripts/test_audit.py
```

## Curved geometry

For organic parts, write down the section stations, dimensional targets and
intentional tangent breaks before making the spline, sweep or loft. Measure
sections of the resulting STEP, including intermediate stations where the loft
can overshoot. Review several directions and check the mesh's print orientation
and support requirements separately. [Organic design guide](docs/ORGANIC-DESIGN.md)
