# Photographs, measurements and fit

[Field notes](README.md) · [Next chapter · orientation and support](02-orientation-support-and-strength.md)

## A fitting body with the key turned the wrong way

A replacement insert needed to cover an irregular panel opening and continue
an existing row of controls. The available photograph was oblique. The raised
rim was closer to the camera than the face carrying the sockets, and the far
edge of each opening was partially hidden by the panel thickness. Rectifying
the outer rim made a convenient drawing, but the socket row still needed a
scale reference on its own plane.

A trial plate bracketed the opening with two body sizes. The 86 × 46 mm design
fit. That ruled out the smaller body. The modules revealed a different
error. The trial put the double-D flats parallel to the row, and the real
modules needed them perpendicular. Re-reading the photograph with the
correct orientation gave an opening estimate of 86.3 × 46.6 mm and a
44.8 mm estimated pitch. The accepted part retained its 43.5 mm CAD pitch.
The approximate ±2 mm photo uncertainty covered the disagreement, and
the exact pitch was not confirmed by direct measurement.

The revised STL matched the earlier body's reported envelope and volume.
Nine sections located the changes inside the two keyed-hole regions. The
owner recorded the revised insert installed with both modules. That result
settled fit on the panel tried. The opening dimensions came from the design
and photo estimate, and snap retention force remained unmeasured.
[Historical fit record](../case-studies/panel-insert.md)

## Build a useful reference from a photograph

1. **Pick the contact plane and datum.** For a flat panel, use a rim or
   straight edge for direction, a hole centre or corner for origin, and a
   scale target lying on the contact plane. Establish depth separately.
   Photograph both sides when a lip or recess conceals the true edge.
2. **Get several independent measurements.** Use four distributed points
   on the same plane to rectify perspective, and a known separation on
   that plane to check scale. For equal circular features on a row,
   measure the same edge on two holes to recover the centre spacing.
   Record which edge or surface was placed against the caliper.
3. **Treat different planes independently.** For a near-normal camera
   at a 205 mm working distance, an edge 10 mm closer appears about
   `205 / 195 = 1.051` times larger with a simple pinhole model. A ruler
   under the part can therefore make a 30 mm feature read about 31.5 mm.
   An angled shot also shifts its apparent position. A planar homography
   can rectify one plane at a time. Use a scale on the plane of the
   feature, a camera calibration and additional views, or a direct
   measurement.
4. **Check what the image leaves open.** Ask for the critical caliper
   measurement, choose a trial that brackets it, or design an adjustable
   interface. Hole orientation, insertion depth and the thickness under a
   nut usually deserve their own checks. Visible bezels and raised rims
   can hide the geometry that actually mates.

A separate photo-measuring trial found the four step heights of a printed
gauge within 0.14 mm of caliper readings in two nearly level, calibrated
side views. An oblique view missed the lowest step. The difference is a
reason to record view, calibration and feature visibility with the number.
The [photo-measurement tool](../../tools/photo-measure/) generates a full-size
marker sheet and reports alignment before you use its measurements.

## Budget clearance for the whole stack

For a centred rectangular part, the worst-case clearance on each side is
half of `smallest opening − largest part`. Deduct any one-sided shift from
the datum, surface texture allowance, warping allowance or other error
that this calculation has yet to include. Use round numbers only after
recording what they cover.

| Worked example | Value |
| --- | ---: |
| Measured opening / allowed variation | 20.00 ± 0.15 mm |
| Printed guide target / allowed variation | 19.40 ± 0.15 mm |
| Worst-case total gap | 19.85 − 19.55 = 0.30 mm |
| Worst-case gap on either side when centred | 0.15 mm |
| Remaining narrow-side gap with 0.10 mm of locating error | 0.05 mm |

The figures above are an illustrative budget. Flatness or a corner
radius can spend the last 0.05 mm. Print compensation belongs with the
process and orientation tested. For a circular fit, say explicitly
whether you are comparing diameters or radial clearance. In an assembly,
also check the entry path, fastener head, tool access and removal. A part
can sit at its nominal seat in CAD while an unmodelled cable or screw
makes that position unreachable.

## Reproduce a wrong-side key

The public dummy panel and snap insert are separate geometry from the
historical part. They give you a known good control and a planted defect.

1. Build the mating solid and the intentionally wrong insert.

   ```sh
   uv run --locked python projects/keyed-panel-insert/parts/dummy_panel.py
   uv run --locked python projects/keyed-panel-insert/parts/keyed_insert.py --revision bad
   uv run --locked python projects/keyed-panel-insert/check_fit.py \
     projects/keyed-panel-insert/exports/keyed_insert_v1/keyed_insert.step
   ```

   The read-back checker exits 1. It finds 27.600 mm³ of overlap at the
   seat. Use a face-on section through the key to see which wall it enters.

2. Build and check the corrected insert.

   ```sh
   uv run --locked python projects/keyed-panel-insert/parts/keyed_insert.py --revision corrected
   uv run --locked python projects/keyed-panel-insert/check_fit.py \
     projects/keyed-panel-insert/exports/keyed_insert_v2/keyed_insert.step
   ```

   The seated overlap reads 0.000 mm³. Moving it 0.25 mm past the seat
   produces 118.010 mm³ of interference at the intended stop. Before
   the seat, the rigid snap teeth still collide. The physical test has
   to establish that the arms flex, retain the insert and can be released.

3. Use the same pairs of poses on your own parts. Check the maximum-sized
   item in the minimum-sized opening, the valid seat, the early portion
   of the insertion path, and one deliberately wrong orientation. If a
   coupon can reproduce the interface, keep its orientation, layer height,
   contour settings and material consistent with the full build.

With two STEP files in a shared assembly frame, run the [generic fit
checker](../../scripts/check_fit.py) for nominal clearance and overlap.
Use a probe offset for the intended stop. Check intermediate poses where
the assembly could snag during insertion or removal.

[Dummy panel and print geometry](../../projects/keyed-panel-insert/) ·
[Placement-aware fit helpers](../../scripts/fit.py)
