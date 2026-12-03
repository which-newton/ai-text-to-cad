# Designing curved and organic parts

Start with the geometry that controls how the part is used. On a palm rest,
that might be the height under the hand, the width at three stations, the curve
where the fingers leave the edge, and the flat contact surface. Record required
dimensions and tolerances so the shape can change without moving those
interfaces.

## Choose a construction

| Desired shape | Starting operation | What to check |
| --- | --- | --- |
| A circular form with a shaped silhouette | Revolve a dimensioned spline or a sequence of tangent arcs. | Inspect the silhouette and measure the minimum radius at the transition. |
| A section following a path | Sweep a profile along arcs or a B-spline. | Check orientation along the path, especially at an inflection, and look for self-intersections on tight turns. |
| A body changing shape along its length | Loft between compatible spline sections. | Match section order and seam positions. Check both the defining stations and intermediate sections for twists, bulges and flats. |
| A sculpted surface with local freeform detail | Sculpt a mesh in Blender and retain the editable `.blend` file. | Check dimensions and mesh topology after remeshing, then recheck contacts and minimum thickness on the final mesh. |

For a spline, use a few meaningful points and constrain the endpoint tangents
where the curve must flow into a neighbouring arc, edge, or plane. A visible
kink usually means the tangents disagree. A sudden change in curvature can
still create a highlight break after the tangents match. Set section dimensions
and tangents deliberately, then look for overshoot before adding more points.
[build123d curves and swept profiles](https://build123d.readthedocs.io/en/latest/how_to/build_line.html) ·
[build123d loft and sweep operations](https://build123d.readthedocs.io/en/latest/reference/operations.html)

A sculpted mesh is useful when a few sketches cannot express the intended
shape. Keep a separate copy before voxel remeshing and recheck the measurements
afterward, since remeshing reconstructs the surface at a selected resolution.
Preserve dimensioned mating faces in CAD wherever editability and fit matter.
[Blender remeshing guide](https://docs.blender.org/manual/en/latest/modeling/meshes/retopology.html)

## Inspect the actual export

Build the [lofted palm rest](../projects/lofted-palm-rest/) to see a crown defined
by spline stations above a flat print bed. Edit a station in the part source,
rebuild, and measure the resulting section rather than quoting the station
input as a result.

```sh
uv run --locked python projects/lofted-palm-rest/parts/palm_rest.py
uv run --locked python scripts/check_curves.py \
  projects/lofted-palm-rest/exports/palm_rest_v1/palm_rest.step \
  --axis x --at 0 --samples 80 --json
```

The checker reports sampled bend radius on the selected STEP section and
tangent breaks where section edges join. Use several sections along and across
the part. Inspect the reported coordinates and identify which breaks are
intentional before changing profiles. A minimum radius threshold applies to
the selected section, and the sampled values can miss a tight feature between
points. Use closer sections and denser sampling around a suspect region. The
section report measures curves in that plane. For a surface blending
requirement, also inspect surface highlights and cross-sections in several
directions.

Use [mesh inspection](TOOLS.md) on the STL or sculpted mesh. Check the shape's
silhouette and bed contact in the review sheet, and measure sampled wall
thickness where a shell, hollow, or stepped transition makes it relevant.
Evaluate overhangs in the intended print orientation and read the actual slice
before printing. Comfort, strength and finish belong in the first-article
review.
