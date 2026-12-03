# Keyed snap-in panel insert

This synthetic two-part example shows how an apparently valid mesh can fail
assembly. The flange fits a rectangular recess in a dummy panel. The insert's
first revision has its key 90° out of position. Its second revision moves the
key to the matching opening and keeps the flange, guides and snap arms the
same. The example is physically untested.

[Interface dimensions and tolerances](DESIGNING-PARTS.md) ·
[Historical panel-insert case study](../../docs/case-studies/panel-insert.md)

## Build the fixture and reproduce the failure

Run from the repository root. After the locked dependencies are installed,
this exercise can run offline.

```sh
uv sync --locked --group dev
uv run --locked projects/keyed-panel-insert/parts/dummy_panel.py
uv run --locked projects/keyed-panel-insert/parts/keyed_insert.py --revision bad
uv run --locked projects/keyed-panel-insert/check_fit.py \
  projects/keyed-panel-insert/exports/keyed_insert_v1/keyed_insert.step
```

The first insert exports successfully. The separate fit check reads the insert
and dummy panel STEP files and returns **exit 1** at the nominal seat. The
rectangular flange holds the orientation, so turning the whole insert 90°
cannot align the key and seat the flange.

## Move the key and run the same checks

```sh
uv run --locked projects/keyed-panel-insert/parts/keyed_insert.py --revision corrected
uv run --locked projects/keyed-panel-insert/check_fit.py \
  projects/keyed-panel-insert/exports/keyed_insert_v2/keyed_insert.step
uv run --locked python -m pytest -q projects/keyed-panel-insert/test_keyed_insert.py
```

| Measurement | v1 original | v2 corrected |
| --- | ---: | ---: |
| Key direction in XY section at Z=4 mm | +Y | +X |
| Panel overlap at nominal seat | 27.600 mm³ | 0.000 mm³ |
| Panel overlap 0.25 mm past the seat | 143.310 mm³ | 118.010 mm³ |
| Rigid panel overlap 1.50 mm before the seat | 17.823 mm³ | 2.183 mm³ |
| Fit check exit | 1 | 0 |

For v2, the overtravel overlap is the flange meeting the recess floor. The
approach overlap is the snap teeth meeting the panel while both bodies are
treated as rigid. The assembly can only pass that point if the arms deflect.
The regression also checks that the volume unique to each revision is the
key projection and that rotating the complete v1 insert still clashes.

Each build writes STEP, STL and a manifest with source and export hashes into
its own folder under `projects/keyed-panel-insert/exports/`. Use the STEP for
solid inspection and the STL for print orientation, review and slicing.

## Inspect the exported mesh

```sh
uv run --locked scripts/preview.py \
  projects/keyed-panel-insert/exports/keyed_insert_v2/keyed_insert.stl \
  --section z=4 --section y=-5
```

For the v1 sheet replace `keyed_insert_v2` with `keyed_insert_v1`. The exact
section at Z=4 shows the v1 key projecting upward on the +Y side and the v2
key projecting rightward on +X. The section at Y=−5 shows the same two sloped
teeth and inner flex gaps in both revisions. The dummy panel sheet shows
the +X notch and the stepped recess that stops the flange.

[v1 wrong-key sheet](review-v1.png) ·
[v2 corrected-key sheet](review.png) ·
[Dummy panel sheet](review-panel.png)

All three exported STLs passed exact basic mesh inspection with consistent
winding, zero boundary edges and a Z=0 bed datum. The review sheets reported
no regions requiring support at the screen's sampled layer height. The
assumed print orientation has the insert's exposed flange face on the bed
with the snaps growing upright, and the dummy panel's rear face on the bed
with the recess opening upward.

## What the example establishes

CAD verifies the nominal seat, flange stop and location of the snap contact.
The slicer, material and layer direction still affect whether the arms can
flex far enough without cracking and whether they recover to hold the insert.
A first article would need dimensional checks, several installation and
removal cycles, and a retention check for its intended load. Slice review,
explicit print approval and physical testing remain open.
