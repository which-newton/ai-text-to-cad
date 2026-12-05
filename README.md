# AI Text-to-CAD Workbench

**Describe a part in plain English and have your AI coding agent design it in CAD. No CAD experience needed to get started.**

The workbench gives the agent tools to turn your description and
measurements into an editable 3D model, export STEP and STL files, and check
the result before you print. Use it for a fitted part, an enclosure or an
organic shape. Your agent handles the CAD work. You tell it what the part
needs to do and review what it makes.

## Paste this into your AI coding agent

Use an agent that can read files and run commands on your computer. Copy
the whole prompt. The agent will set up the toolkit and check that it works.
If you downloaded the full toolkit ZIP, extract it and open that folder in
your agent. [Latest release](https://github.com/which-newton/ai-text-to-cad/releases/latest)

```text
Set up AI Text-to-CAD Workbench for me, then help me design a part.
I have no CAD experience. Please do the setup in this workspace.

1. Use the current folder if it contains AGENTS.md, pyproject.toml and uv.lock.
   A checkout or an unpacked release ZIP both work. Otherwise, reuse an existing
   local copy or clone https://github.com/which-newton/ai-text-to-cad.git.
   Preserve my changes.
2. Read AGENTS.md and the README. Check that uv is installed. Check for Git if
   you need to clone. Use official installation instructions for my operating
   system. Ask me only if a step needs my approval or access.
3. Run uv sync --locked --group dev to set up the Python environment.
4. Build the dummy panel and corrected insert from the README. Run the STEP
   fit check and make a review sheet for the insert. Tell me what passed.
5. Ask what part I'd like to make. Help me get the measurements I need.
   Follow the default workflow in AGENTS.md and use every check relevant to
   this part. Show me the editable CAD, checked STEP and STL, review sheet,
   and remaining unknowns. Get my approval before starting any print.
```

<details>
<summary>Set up manually</summary>

Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
If you downloaded the toolkit ZIP, open its extracted folder and run
`uv sync --locked --group dev`. To clone instead, install
[Git](https://git-scm.com/install/) and run the following commands.

```sh
git clone https://github.com/which-newton/ai-text-to-cad.git
cd ai-text-to-cad
uv sync --locked --group dev
```

Open the checkout in your coding agent and use the
[design brief](templates/design-brief.md) to describe the part you want.

</details>

## Projects designed with this workflow

These Blender Cycles renders show the project CAD. Tap an image to open the
full-size JPEG.

[![Flight-sim throttle with both desk clamps, a gated lever and integrated switch panel](docs/gallery/hotas-throttle-dark-grey-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/hotas-throttle-dark-grey-cycles.jpg)

**Flight-sim throttle.** A gated lever, contoured grip and integrated switch
panel. V11 CAD study in black with dark-grey cheeks and arc trim.

| Rudder pedals | HOTAS mini console |
| --- | --- |
| [![CAD render of the rudder pedals and their central linkage](docs/gallery/hotas-rudder-pedals-dark-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/hotas-rudder-pedals-dark-cycles.jpg) | [![CAD render of the printed mini console with guarded switches and a rotary knob](docs/gallery/hotas-mini-console-clear-key-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/hotas-mini-console-clear-key-cycles.jpg) |
| The V6 pedal mechanism in charcoal and graphite. Trial parts were printed in black PETG. | The v4 console was printed and mechanically assembled. The render shows the clear PETG key cap. |

### More printed projects

| Electronics tray and cradle | Snap-in panel insert |
| --- | --- |
| [![CAD render of an electronics tray with standoffs and cable guides next to a small cradle](docs/gallery/electronics-tray-and-cradle-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/49576e14377f3f92f3a013df420092a0c3576dae/docs/gallery/electronics-tray-and-cradle-cycles.jpg) | [![CAD render of a keyed panel insert with two double-D openings and four snap tabs](docs/gallery/keyed-panel-insert-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/49576e14377f3f92f3a013df420092a0c3576dae/docs/gallery/keyed-panel-insert-cycles.jpg) |
| A custom electronics mount with integrated cable guides and a separate power-module cradle. The v3 print completed. Fit remains unchecked. | An insert that snaps into an existing panel and holds two keyed modules. The corrected ABS revision was printed and installed. The render uses neutral grey. |

## See a fit mistake caught in CAD

![Section through both inserts on the panel. The v1 key intersects the panel wall. The v2 key fits its opening.](projects/keyed-panel-insert/fit-comparison.png)

This local demo runs without a printer, slicer or account. After setup, run:

```sh
uv run --locked python projects/keyed-panel-insert/parts/dummy_panel.py
uv run --locked python projects/keyed-panel-insert/parts/keyed_insert.py --revision bad
uv run --locked python projects/keyed-panel-insert/check_fit.py projects/keyed-panel-insert/exports/keyed_insert_v1/keyed_insert.step
```

The first fit check is expected to exit with status 1 and report 27.600 mm³
of overlap at the nominal seat. The key points into the dummy panel wall.
Run these commands next to check the corrected revision.
[Review sheet for the wrong-side key](projects/keyed-panel-insert/review-v1.png)

```sh
uv run --locked python projects/keyed-panel-insert/parts/keyed_insert.py --revision corrected
uv run --locked python projects/keyed-panel-insert/check_fit.py projects/keyed-panel-insert/exports/keyed_insert_v2/keyed_insert.step
uv run --locked python scripts/preview.py projects/keyed-panel-insert/exports/keyed_insert_v2/keyed_insert.stl --section z=4
```

The corrected key clears the modelled opening at the seat. The checker
reports 0.000 mm³ of overlap there and confirms the flange stops the insert
if it is moved 0.25 mm farther. Both revisions are synthetic and unprinted.
[Example requirements and verification](projects/keyed-panel-insert/) ·
[Download STEP and STL from the latest release](https://github.com/which-newton/ai-text-to-cad/releases/latest)

A separate case study records the fit issue that surfaced when an actual
panel insert was printed and installed.
[Historical panel insert](docs/case-studies/panel-insert.md)

## Design a curved surface

The lofted palm rest uses editable B-spline sections to control the crown
across its length. Build it, change a section, and use the STEP curve checker
to measure bend radii and find tangent breaks in the resulting shape.
[Lofted palm rest](projects/lofted-palm-rest/) ·
[Organic design guide](docs/ORGANIC-DESIGN.md)

## What your agent does for every design

The agent starts with what you want to make and helps you identify the
dimensions it needs. It measures the CAD against that brief, reads back the
STEP and STL, and inspects the mesh and supports before handing it over.
It uses the checks that match the design. That includes measured clearance
and stop tests for mating parts, curve checks for lofts, and analysis of the
actual toolpaths when a compatible slice is available.

You get the editable model, the review images and a record of what was checked
or still needs a physical trial. Approve the specific design and slice before
the agent starts a print.

[Default agent workflow](AGENTS.md) · [Tool reference](docs/TOOLS.md) ·
[Field notes from real design and print iterations](docs/field-notes/) ·
[Offline photo measurement](tools/photo-measure/) · [Blender studio renders](tools/studio-render/)

## Repository checks

```sh
uv run --locked python -m pytest -q scripts projects
uv run --locked python scripts/test_audit.py
uv run --locked --script tools/photo-measure/test_fbmeasure.py
```

[Licence and attribution](LICENSES/README.md)
