# Tool reference

Run these examples from the repository root, replacing the sample file names
with your own. See each command's `--help` for options.

## Mesh inspection

```sh
uv run --locked python scripts/inspect_mesh.py model.stl --json --walls
```

The inspector reads the file as supplied and reports structural findings.
STL coordinates are interpreted as millimetres. The `--walls` option casts
rays inward from samples on the mesh. It reports wall readings where the far
face is close to antiparallel, and lists the lowest observed readings and
their locations. Check the features that matter in the model and in section
views as well.

The inward ray-casting approach draws on the MIT-licensed **text-to-cad**
project by Thompson Labs LLC. This implementation samples the triangle
surfaces, filters by far-face normal and casts against the whole mesh.
[Upstream project](https://github.com/earthtojake/text-to-cad) · [Upstream licence](https://github.com/earthtojake/text-to-cad/blob/4d42cb0/LICENSE)

## STEP section curves

```sh
uv run --locked python scripts/check_curves.py part.step --axis x --at 0 --samples 80 --json
```

Cut the exported STEP with a plane at the given world coordinate in
millimetres. The report locates tight sampled radii and tangent breaks at
edge joins. Use `--min-radius MM` when the section has a required bend radius
and inspect any deliberate corners separately. Repeat for multiple planes
across a loft or sweep. [Organic design guide](ORGANIC-DESIGN.md)

## Review sheet and support screening

```sh
uv run --locked python scripts/preview.py model.stl --section x=0 --output review.png
uv run --locked python scripts/support_check.py model.stl --json support.json --png support.png
```

Choose a section through the functional feature under review. The preview
uses a 256 × 256 × 256 mm envelope for its bounds check. The support checker
looks at adjacent layers to locate unsupported regions and estimate bridge
spans and cantilever reach. Read the report alongside the map, which is
written when there are findings. Use its thresholds as screening limits
for the selected layer height and confirm decisions using your actual
process and slicer preview.

## Toolpath checks

```sh
uv run --locked python scripts/support_check.py --gcode plate.gcode.3mf --json support.json --png support.png
uv run --locked python scripts/fill_check.py plate.gcode.3mf --json fill.json
```

These checks read Bambu Studio annotated G-code from a plain `.gcode` file
or a single-plate `.gcode.3mf` archive. They require model extrusion with
absolute XY in millimetres, relative extrusion (M83), recognised feature
labels and line widths. Each measured layer needs a Z and thickness annotation
and must follow the previous layer or begin a new object at the bed. Motion
commands use space-separated words. Disable arc fitting for the fill check.
The support check can sample XY arcs with relative I/J centres.

The support check looks at model extrusions and the paths underneath. The
fill check uses a 256 mm square P2S bed and 1.75 mm filament. It estimates accumulation of commanded
extrusion surplus in solid regions and reports model bed margins. Inspect
brims, purge and prime towers in the slicer preview.

Read the findings even when the command exits 0. A review item can still
require a decision. Exit 1 signals a flagged outcome, and exit 2 signals
invalid or incomplete input. Physical extrusion and adhesion need print
evidence.
