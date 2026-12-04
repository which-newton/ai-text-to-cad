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

```text
Set up AI Text-to-CAD Workbench for me, then help me design a part.
I have no CAD experience. Please do the setup in this workspace.

1. Clone https://github.com/which-newton/ai-text-to-cad.git and enter the
   checkout. Reuse an existing checkout if present and preserve my changes.
2. Read AGENTS.md and the README. Check that Git and uv are installed.
   If a tool is missing, use its official installation instructions for my
   operating system. Ask me only if a step needs my approval or access.
3. Run uv sync --locked --group dev to set up the Python environment.
4. Build the dummy panel and corrected keyed insert from the README.
   Run the STEP fit check on the corrected insert and tell me whether it passed.
5. Ask what part I'd like to make. Help me identify any measurements I need
   before designing it. Make the editable CAD, STEP and STL exports and a
   review sheet for me. Obtain my approval before starting any print.
```

<details>
<summary>Set up manually</summary>

Install [Git](https://git-scm.com/install/) and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
git clone https://github.com/which-newton/ai-text-to-cad.git
cd ai-text-to-cad
uv sync --locked --group dev
```

Open the checkout in your coding agent and use the
[design brief](templates/design-brief.md) to describe the part you want.

</details>

## Projects designed with this workflow

| Flight-sim throttle | Rudder pedals | HOTAS mini console |
| --- | --- | --- |
| [![CAD render of a desk-clamped flight-sim throttle with a curved grip and integrated switch panel](docs/gallery/hotas-throttle-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/hotas-throttle-cycles.jpg) | [![CAD render of the two rudder pedals and their central linkage from the pilot's seat](docs/gallery/hotas-rudder-pedals-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/hotas-rudder-pedals-cycles.jpg) | [![CAD render of the printed mini console with guarded switches, buttons and a rotary knob](docs/gallery/hotas-mini-console-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/hotas-mini-console-cycles.jpg) |
| A gated lever, contoured grip and integrated switch panel. V11 CAD study. | The full pedal mechanism shown in CAD. Several components were printed. | The v4 console was printed and mechanically assembled. |

### More printed projects

| Electronics tray and cradle | Snap-in panel insert |
| --- | --- |
| [![CAD render of an electronics tray with standoffs and cable guides next to a small cradle](docs/gallery/electronics-tray-and-cradle-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/electronics-tray-and-cradle-cycles.jpg) | [![CAD render of a keyed panel insert with two double-D openings and four snap tabs](docs/gallery/keyed-panel-insert-cycles.jpg)](https://raw.githubusercontent.com/which-newton/ai-text-to-cad/main/docs/gallery/keyed-panel-insert-cycles.jpg) |
| A custom electronics mount with integrated cable guides and a separate power-module cradle. The v3 print completed. Fit remains unchecked. | An insert that snaps into an existing panel and holds two keyed modules. The corrected revision was printed and installed. |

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
```

The corrected key clears the modelled opening at the seat. The checker
reports 0.000 mm³ of overlap there and confirms the flange stops the insert
if it is moved 0.25 mm farther. Both revisions are synthetic and unprinted.
[Example requirements and verification](projects/keyed-panel-insert/) ·
[Download STEP and STL from v0.1.0](https://github.com/which-newton/ai-text-to-cad/releases/tag/v0.1.0)

A separate case study records the fit issue that surfaced when an actual
panel insert was printed and installed.
[Historical panel insert](docs/case-studies/panel-insert.md)

## Design a curved surface

The lofted palm rest uses editable B-spline sections to control the crown
across its length. Build it, change a section, and use the STEP curve checker
to measure bend radii and find tangent breaks in the resulting shape.
[Lofted palm rest](projects/lofted-palm-rest/) ·
[Organic design guide](docs/ORGANIC-DESIGN.md)

## What your agent checks before printing

1. It records measurable requirements and the source of each critical
   dimension.
2. It builds from editable Python CAD, measures the geometry, and reads the
   versioned STL and STEP back. [Part starter](templates/part_template.py)
3. Inspect the mesh, use sections to see critical interfaces and review
   unsupported regions. With a supported slice, check the paths the printer
   would receive. [Tools](docs/TOOLS.md)
4. Show the review sheet and slice findings and **get explicit human approval
   before starting any print**. Record physical fit and function on the part
   that was actually printed. [Workflow](docs/WORKFLOW.md) ·
   [Verification record](templates/verification-record.md)

The mesh review screens against a 256 mm build envelope. Toolpath checks
target supported Bambu-annotated G-code, and the fill check uses P2S bed
geometry. Verify settings and preview the intended slice in your own slicer.
Physical fit, strength and service performance need their own evidence.

## Repository checks

```sh
uv run --locked python -m pytest -q scripts projects
uv run --locked python scripts/test_audit.py
```

[Licence and attribution](LICENSES/README.md)
