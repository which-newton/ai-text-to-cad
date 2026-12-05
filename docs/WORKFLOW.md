# From a requirement to a reviewed print

Use this workflow for each printable part and revision. Apply the checks
that match the job and carry the results through to the print handoff.
[Default agent checklist](../AGENTS.md) · [Field notes](field-notes/)

## 1. Write a measurable brief

Describe the part's job and how you will tell whether it does it. For each
interface, record the mating item's revision, the datum, units, the source and
the measurement method. Say whether a clearance is per side or across the
whole opening. Track estimates and tolerances explicitly. A catalogue
dimension, a measurement from a CAD file and a caliper reading each describe
different evidence.

Think through assembly, motion and removal. Check where a plug, cable or
fastener actually has to pass. Include tool clearance and access after
assembly. For a stop or a key, describe both the intended fit and the motion
or orientation it should block. Set strength, sealing or durability criteria
in terms of the actual service conditions.

When a calibrated camera setup is suitable, the [photo-measurement tool](../tools/photo-measure/)
can help collect dimensions. Check fit-critical values with calipers or
a representative physical trial when the required tolerance demands it.

[Design brief template](../templates/design-brief.md)

## 2. Check the CAD and read the exports back

Measure the finished geometry against the brief. Use a face distance,
bounding box or intersection volume to test a stated dimension. For mating
parts, check clearance in the installed position and collision where material
should block an incorrect position. Add a planted error of known size to a
new check so you know it can detect the failure it reports.

In the pinned build123d version, a native intersection can read children at
their old positions after their compound is moved. A synthetic test moves an
assembly from 100 mm away into an overlap of 1,000 mm³. The native operation
reports 0 mm³. The placement-aware helper finds the overlap by checking the
placed solids. The native-operation test is an expected failure that calls
for review if a dependency update fixes the behavior.
[STEP fit checker](../scripts/check_fit.py) · [Fit helper](../scripts/fit.py) · [Regression cases](../scripts/test_fit.py)

Export the intended version and read the STL and STEP files back. Check their
bounds and volume and, for STEP, the solid count. Keep the source and export
hashes with the record. List drawings, measurements or other external build
inputs separately. The manifest hashes the source, imported project modules
and geometry exports, and records the CAD library versions. For swept or lofted parts, inspect several exported STEP
sections, including intermediate planes. [Curve checker](../scripts/check_curves.py)

[Export and manifest helpers](../scripts/workspace.py)

## 3. Review the mesh in print orientation

Put the model at Z = 0, with Z along the print direction. Inspect the file's
units, bounds, closure and intended contact with the bed. Check a face-on
view and take sections through the interfaces that matter, including
off-centre features such as a clip, catch or keyed hole. Where a sampled
wall-thickness result looks unusual, locate the sample and identify the
actual feature. Treat a sampled minimum as an observation within that sample.

Review the support map. A ledge anchored on one side, a bridge anchored on
two sides and a region with no anchor behave differently. Check the measured
spans or reaches and the access needed to remove support. The review sheet
uses a 256 mm build envelope. Support thresholds screen geometry for a
particular process. Confirm your own machine, nozzle, material and layer
settings before relying on them.

[Review sheet](../scripts/preview.py) · [Mesh inspector](../scripts/inspect_mesh.py) · [Support checker](../scripts/support_check.py)

## 4. Check the slice you intend to use

Slice with your own slicer and open the final project in its preview. Verify
the resolved machine, nozzle, material and process settings. Check actual
paths where fit or printability depends on them. Inspect narrow walls, small
holes, bridges, supported regions, the first layer, bed margins and slicer
features such as a brim or prime tower. Record the slicer version and hash the
reviewed file so the print handoff names the exact slice.

For supported Bambu-annotated toolpaths, the support checker examines model
extrusions and the paths beneath them. The fill checker estimates commanded
extrusion surplus in solid regions and reports plate margins. Check each
tool's input assumptions and exit status. An incomplete analysis leaves
the affected decision open. A flag gives you a location to investigate.
[Tool reference](TOOLS.md)

## 5. Get explicit approval and record the physical result

Show the person approving the print the review sheet, the relevant slice
findings, the material and the remaining unknowns. Get their explicit
approval for the identified part and slice before starting the printer.

Record what was printed and what was observed. A fitting cover establishes
fit on the item tried. Retention force, repeated removal, sealing or service
life each require their own evidence when the brief calls for them. Keep the
earlier trial when revising the design.

[Verification record template](../templates/verification-record.md) · [Historical panel insert](case-studies/panel-insert.md)
