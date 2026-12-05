# Measure parts from phone photos

`fbmeasure` uses a known ArUco marker layout to turn photos into measured
outlines, hole positions, point heights and scale-corrected CAD canvases.
It is useful for recording an interface with many features, such as the
mounting holes and connector edges on a circuit board. Use calipers for
fit-critical dimensions and record which measurements came from photos.

The CLI and tests use their own [uv](https://docs.astral.sh/uv/) script
environments. The first run can download Python and dependencies. Image
processing runs locally and writes results to disk.

## Verify the tool with synthetic photos

From the repository root:

```sh
cd tools/photo-measure
uv run --locked --script fbmeasure.py --help
sample_dir=$(mktemp -d)
uv run --locked --script fbmeasure.py selftest --quick --out "$sample_dir"
```

Open `synthetic_topdown.measure_top.png` in the output directory. Check that
the boundary and hole overlays follow the rendered edges, then read
`selftest_report.json`. The test compares results with a known 40 × 25 × 10 mm
box and 8 mm hole. It also tests partial marker occlusion, rectification,
camera calibration, heights and close-up measurements. The report lists each
test's error and tolerance. You can compare against a target generator you
maintain with `--photo-target SCRIPT.py`. Use only Python code you trust. The
command executes the explicitly supplied script.

Run the automated tests separately:

```sh
uv run --locked --script test_fbmeasure.py
```

Omit `--quick` from `selftest` for the full-resolution run. The quick run uses
one-third image resolution and looser tolerances. Keep both lockfiles and
`target_v1.json` next to the scripts.

## Set up a physical target

Generate an A4 sheet with all 36 planar markers in the supplied
[calibration layout](target_v1.json):

```sh
uv run --locked --script fbmeasure.py target-sheet -o target.svg
```

1. Open `target.svg` in an application that honours physical dimensions.
   Print in colour on matte A4 paper in portrait at **100% (Actual size)**.
   Turn off Fit to page and header/footer options.
2. Lay the sheet flat on a rigid surface. Keep the markers and the plain
   measurement area in the same plane. The orange area works best when it
   contrasts with the part.
3. Measure between the centres of the ticks for the 137 mm horizontal bar
   and the 142 mm vertical bar. Reprint if the paper size or fit settings
   scaled the page. Give the actual readings to `scale` for small residual
   differences. If you use a rigid frame instead, measure its matching
   137 × 142 mm opening with calipers.

Replace these example dimensions with your measurements:

```sh
uv run --locked --script fbmeasure.py scale \
  --opening-x 136.62 --opening-y 141.55 -o plate.json
```

The sheet marks the horizontal `z = 0` plane. The calibration data also
describes a separate side-view panel and a close-up card. Each requires its
own matching physical target. A different marker layout requires its own
compatible JSON via `--target`.

### Calibrate the camera

Capture about 15 sharp, original photos of the target. Use the same lens,
zoom and resolution for calibration and measurement. Include top-down and
tilted views from all sides, with markers near the image edges and corners.
Aim for at least eight sharp markers per calibration image and at least 12
visible in a measurement photo. Keep the target flat, use diffuse light, and
avoid editor crops and any automatic lens switch. Use original HEIC/HEIF,
JPEG or PNG files to retain camera metadata.

```sh
uv run --locked --script fbmeasure.py calibrate calibration/*.HEIC \
  --plate plate.json -o camera.json
```

Read the per-photo errors, rejected markers and coverage warnings. Re-take
images with blur, weak edge coverage or little tilt variation. Process a
separate calibration set for a macro lens or a different capture resolution.

## Make and verify a measurement

Choose a small straight-sided object with clear edges, such as a block with
a drilled hole. Measure its length, width, height and hole diameter with
calipers. Place the object in the opening without covering too many codes,
then take a sharp top-down photo and a few oblique views without moving it.
For a part that is 10 mm tall, run:

```sh
uv run --locked --script fbmeasure.py pose sample.HEIC \
  --plate plate.json --camera camera.json --overlay
uv run --locked --script fbmeasure.py measure sample.HEIC --height 10 \
  --plate plate.json --camera camera.json
uv run --locked --script fbmeasure.py rectify sample.HEIC --z 10 --annotate \
  --plate plate.json --camera camera.json -o sample-top.png
```

1. Check the pose overlay for markers that align with their projected
   positions. Reflections, blur and a warped target can spoil the fit.
2. Check the outline and hole overlays, including the flag for a shape
   touching the edge of the measurement area. In `sample.measure.json`,
   compare the edge-fit rectangle and circle fit with your caliper readings.
3. Repeat from a different camera position and record the spread and the
   disagreement with the calipers. Set the tolerance for your intended fit
   before using photo measurements in a design.
4. For CAD tracing, import `sample-top.png` into the matching plane. Verify
   its scale against the width in the sidecar JSON or the annotation grid.

`measure --height` assumes upright, vertical walls and estimates the
footprint from near and far edges. `measure --z` measures at one horizontal
plane, such as the top of a 1.6 mm board. The image from `rectify` is to scale
on its selected plane. Features at other heights still shift with perspective.

For a height check, measure the steps of a block with calipers. Use `height`
with the base and top pixel of a vertical edge, or `triangulate` with the same
feature picked in several views. Pixel coordinates are in the upright photo,
with x increasing right and y increasing down. For `triangulate`, a points
file uses `photo`, `u`, `v` and `label` for each pick. Use the same label for
the same point across photos, and set photo paths relative to the points
file. Check the reported reprojection error and ray miss distance before
using the result. See each subcommand's `--help` for its arguments.

### Outputs and sharing

Keep the output and sidecar paths distinct from each other and from your
input photos, calibration files, targets and point lists. The tool checks
all output paths before writing, including symlinks and hard links. Rerunning
a command can replace its earlier outputs.

Before publishing results, inspect the JSON for private paths and camera or
lens metadata. Review the original photos and overlays for sensitive details
visible in the image.

## Accuracy and limitations

- In the quick synthetic case, the largest box footprint error was 0.034 mm,
  the hole diameter error was 0.037 mm and the four-view height error was
  0.054 mm. The single-plane outline overstated one dimension by 0.208 mm.
  With nominal lens settings, the box length read 0.213 mm short. Those
  results quantify effects inside the simulation. Establish a separate error
  budget for your setup.
- A phone changes the effective focal length when it switches lenses or
  changes focus. Use calibration for dimensions. EXIF or `--focal-35mm`
  supplies a rough fallback when you need a quick view.
- Glare, transparent parts, weak contrast, rounded edges, shadows and small
  deep holes can defeat the outline fit. Verify overlays and measure these
  features directly if the image does not resolve the edge you need.
- Close-up card images support pose, rectification and picked points. Outline
  measurement uses a plain contrasting background. Check side-view heights
  against known steps, especially when only back-panel markers are visible.

## Licence and attribution

The tool and target data use the [MIT licence](LICENSE), copyright 2026
Toby Downs. The tool was originally written for a measurement setup used
with Fusion Buddy by DSL Design. The name in the calibration data identifies
that setup. The marker family is OpenCV ArUco `DICT_4X4_100`.
