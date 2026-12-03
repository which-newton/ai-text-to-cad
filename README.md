# CAD-to-Print Workbench

Build a parametric part, verify the exported geometry against its requirements,
and prepare a review sheet before printing. The workbench is for functional
3D-printed parts designed with humans and coding agents. It includes Python
CAD and inspection tools, a deliberate fit failure you can reproduce, a curved-surface design, and
templates for keeping the evidence with each revision.

![Section through both inserts on the panel. The v1 key intersects the panel wall. The v2 key fits its opening.](projects/keyed-panel-insert/fit-comparison.png)

## Start with a failed fit

Clone the repository and use uv to install the locked Python 3.13 environment.
The example uses local geometry and runs without a printer, slicer or account.
[Install uv](https://docs.astral.sh/uv/getting-started/installation/)

```sh
git clone https://github.com/which-newton/cad-to-print-workbench.git
cd cad-to-print-workbench
uv sync --locked --group dev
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
[Download STEP and STL from v0.1.0](https://github.com/which-newton/cad-to-print-workbench/releases/tag/v0.1.0)

A separate case study records the fit issue that surfaced when an actual
panel insert was printed and installed.
[Historical panel insert](docs/case-studies/panel-insert.md)

## Design a curved surface

The lofted palm rest uses editable B-spline sections to control the crown
across its length. Build it, change a section, and use the STEP curve checker
to measure bend radii and find tangent breaks in the resulting shape.
[Lofted palm rest](projects/lofted-palm-rest/) ·
[Organic design guide](docs/ORGANIC-DESIGN.md)

## Use it on your own part

Open the checkout in your preferred coding agent and give it the agent guide
and a design brief for your part. [Agent guide](AGENTS.md) ·
[Brief template](templates/design-brief.md)

1. List measurable requirements and identify the source of each critical
   dimension.
2. Build from the part source, measure the geometry, and read the versioned
   STL and STEP back. [Part starter](templates/part_template.py)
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
