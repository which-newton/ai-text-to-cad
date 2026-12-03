# Lofted palm rest

This original example uses five B-spline cross-sections to shape a low,
asymmetric palm rest for a desk. The near and far sides turn inward from a
flat sole, and the crown tapers towards both ends. It is a geometry exercise
with synthetic dimensions and an untested physical fit.

## Requirements

Use millimetres. X runs along the rest, Y across it and +Z away from the desk.
The sole sits at Z=0. The part must fit in a 104 × 56 × 20 mm envelope,
allowing 0.02 mm measurement tolerance, with one continuous flat sole of
at least 3,500 mm². The three interior stations have these section targets
and a measurement tolerance of 0.05 mm.

| X station | Near edge Y | Far edge Y | Crown Z |
| ---: | ---: | ---: | ---: |
| −32 | −22.0 | 24.0 | 15.3 |
| 0 | −25.0 | 27.0 | 18.5 |
| +32 | −20.5 | 23.0 | 14.0 |

The solids and meshes are for learning and software review. Actual desk
stability, material, durability and hand comfort need physical evaluation.

## Edit the shape

Start with the `STATIONS` table in [palm_rest.py](parts/palm_rest.py). Each row
sets a section's X position, its two sole edges along Y, the crown's lateral
position, and its height. Moving the crown towards one side changes the
distribution of curvature while preserving the edge positions. The first
and last stations control the small flat end faces. Intermediate stations
control the taper and height along X.

Each arch uses seven interpolated points with tangents. The lateral mapping
sets the sole edges and crown independently, and the arch has a horizontal
tangent at the crown. A straight segment closes each arch on the desk datum.
Keep the station order and corresponding edges consistent so the smooth loft
connects the arches and soles as intended. Add a station where you need local
control, then check the sections on either side. More stations can produce
unwanted waves, especially when several are close together.

## Build and review

Run from the repository root. Once dependencies are installed, all checks
below run offline.

```sh
uv sync --locked --group dev
uv run --locked projects/lofted-palm-rest/parts/palm_rest.py
uv run --locked scripts/preview.py \
  projects/lofted-palm-rest/exports/palm_rest_v1/palm_rest.stl \
  --section x=-32 --section x=0 --section x=32
uv run --locked python -m pytest -q projects/lofted-palm-rest/test_palm_rest.py
```

The build writes a STEP, STL and hash-bound manifest in
`projects/lofted-palm-rest/exports/palm_rest_v1/`. It reads both exports
back and reports envelope and section dimensions from the exported STEP.
The regression also reads a freshly exported STEP. It checks a section
between input stations and confirms that a raised crown can produce a valid
solid while violating the height limit.

| Measured STEP section X (mm) | Near Y (mm) | Far Y (mm) | Crown Z (mm) |
| ---: | ---: | ---: | ---: |
| −32 | −22.00 | 24.00 | 15.30 |
| −16 | −24.66 | 26.71 | 18.05 |
| 0 | −25.00 | 27.00 | 18.50 |
| +16 | −23.85 | 25.95 | 17.26 |
| +32 | −20.50 | 23.00 | 14.00 |

The full STEP envelope is 104.00 × 52.13 × 18.55 mm with a 4,600.2 mm² flat
sole. The highest point is 0.05 mm above the tallest input crown. A smooth
loft can reach its maximum between sketch planes, so check the full envelope
and inter-station sections after changing the shape.

## Inspect curvature

```sh
uv run --locked scripts/check_curves.py \
  projects/lofted-palm-rest/exports/palm_rest_v1/palm_rest.step \
  --axis x --at 0 --samples 65
```

At X=0 the tool found one closed contour with a minimum sampled radius of
10.49 mm on the arch where it meets the near edge. It also reported two 90°
tangent breaks where the arch meets the flat sole. Those edges are intentional.
The radius is sampled along the cut, and the angle check describes transitions
in that cut. Move the plane or increase sampling to inspect other regions of
the exported surface. Use `--axis y --at 3.8` to see the longitudinal crown
and the two end faces.

## Review status

The [review sheet](review.png) shows the changing cross-sections, the planar
sole and the lower ends. Exact STL inspection found zero boundary edges.
The sampled support screen reported no regions needing support with the
sole down. Slice review, print approval and physical trials remain open.
