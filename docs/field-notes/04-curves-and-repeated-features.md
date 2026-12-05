# Curved shapes and repeated features

[Field notes](README.md) · [Previous chapter · process trials](03-toolpaths-and-process-trials.md)

## A repeated slot looked even in perspective

A circular test coupon was intended to compare openings at a controlled
fraction of open area. The first version repeated full-length radial slots
at constant angle. The face-on view showed the flaw before it printed.
The arc pitch grew with distance from the centre, so a sector had about
96% local open area near the inside and 21% farther out, a spread of about
4.6 times. In the most open sector some slots joined at the inner end.
The part would have varied aperture spacing and local open area together,
which defeated the experiment.

If the angular pitch is `Δθ` in radians, the local arc pitch of radial
slots is approximately `r × Δθ`. At fixed slot width, the local open
fraction therefore changes with radius. The correction divided the
pattern into concentric bands and recomputed the slot count at each
band's radius. That trades a small pitch step at each band for much more
consistent local spacing. If the real requirement is total open area
across each region, measure that area directly in the finished CAD or
section rather than relying on pitch alone.

This is the same review problem you get on a smooth loft. The design
input describes what happens at a few constructed stations, while the
surface and features between them determine how the part works. A
visually smooth isometric view does not measure local density, a narrow
radius, wall thickness or an in-between bulge.

## Choose sections that test the intended behaviour

| Feature | Measure on the export | Where to look |
| --- | --- | --- |
| Loft height or width | Entire envelope and section extremes | At input stations, halfway between them, and on either side of a strong taper |
| Skin thickness | Distance through the wall and minimum observed thickness | Across blend roots, internal cavities, end caps and where a cut passes close to the exterior |
| Smooth hand or cable contact | The sampled radius, tangent direction at joins and local surface highlights | Along the contact path and in cross-cuts through the suspected tight bend |
| Repeated holes or slots | Open area / region area, minimum remaining ligament, and individual aperture size | Each band or functionally distinct region, especially at the ends of the pattern |
| Intentional flats, rails and flanges | Flat contact area, seat position, perpendicular clearances | Sections through the mating datum and both ends of each contact surface |

For a profile that must feel or look smooth, agree which joins are
supposed to be corners. Where adjacent edges must transition smoothly,
match their tangent directions. If a change in radius still makes a
visible highlight step, inspect curvature through the join as well.
A single section describes the cut in that plane, and its sampled
minimum radius can miss a tighter area. Use several cuts, compare
nearby planes, and add samples around the smallest observed value.
Keep the design's mating faces anchored to their own dimensional
requirements while adjusting the appearance surface.

## Reproduce the section and envelope checks

1. Build the public loft example. Its five section sketches define the
   crown and taper with a flat sole. The stored STEP measurements give
   an 18.50 mm crown at the tallest input section and an 18.55 mm maximum
   across the whole solid. A max-height check on the station inputs
   would miss that 0.05 mm difference. The regression also raises a
   crown deliberately and checks that a valid solid can fail the
   overall height requirement.

   ```sh
   uv run --locked python projects/lofted-palm-rest/parts/palm_rest.py
   uv run --locked python -m pytest -q projects/lofted-palm-rest/test_palm_rest.py
   ```

2. Check a STEP section against a deliberately strict radius requirement.

   ```sh
   uv run --locked python scripts/check_curves.py \
     projects/lofted-palm-rest/exports/palm_rest_v1/palm_rest.step \
     --axis x --at 0 --samples 65 --min-radius 11
   ```

   The checker exits 1 and reports a minimum sampled radius near
   10.49 mm. The two 90° turns are the intended transitions at the
   sole. The 11 mm threshold is a planted software exercise. This
   example has no established ergonomic bend-radius requirement.

3. Add cuts between the defining stations and a perpendicular cut along
   the crown. Compare the reports in model coordinates and check any
   new tangent breaks against the design. A missing section or invalid
   export is an incomplete check.

   ```sh
   uv run --locked python scripts/check_curves.py \
     projects/lofted-palm-rest/exports/palm_rest_v1/palm_rest.step \
     --axis x --at -16 --samples 120 --json
   uv run --locked python scripts/check_curves.py \
     projects/lofted-palm-rest/exports/palm_rest_v1/palm_rest.step \
     --axis y --at 3.8 --samples 120 --json
   ```

   The example export gives sampled minima of 10.46 mm at X=−16
   and 44.78 mm at Y=3.8. The two cuts follow different directions
   through the shape.

4. For holes and slots, follow the same sampling logic on the actual
   open regions. Divide the functional face into equal-area patches
   or physically meaningful bands, intersect the openings with each,
   and divide the opening area by the patch area. Specify whether the
   requirement uses projected area or the actual curved surface area. A
   simple check is to compare equal 1 mm slots pitched every 10° at
   10 mm and 30 mm radii. The pitch is about 1.75 mm and 5.24 mm,
   leading to local width-to-pitch ratios of 57% and 19%. Recompute
   the pitch or feature count if the brief calls for uniform
   apertures. Follow up in the sliced paths, where extrusion width
   can close a nominally open feature.

5. Review the STL face-on and in sections at the same stations. Assess
   mesh approximation and support in the intended orientation. Revisit
   any shallow face that will stair-step in a critical zone, and use
   a representative printed coupon when appearance, grip, cleanability
   or comfort changes the design decision.

[Lofted palm rest](../../projects/lofted-palm-rest/) ·
[Curved construction methods](../ORGANIC-DESIGN.md) ·
[Section measurement tool](../../scripts/check_curves.py)
