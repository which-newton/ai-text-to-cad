# Field notes for functional prints

Use these notes when a part has to fit hardware, carry a load, move, or come
out of the printer with a working feature. Each chapter starts from a recorded
failure and ends with a check you can run on your own design. The public
examples use original geometry and synthetic inputs. The historical results
describe the particular parts, equipment and conditions in each trial.

| If your question is… | Start here | Evidence to bring back |
| --- | --- | --- |
| Will it fit the actual hardware? | [Photographs, measurements and fit](01-measure-and-fit.md) | Datum, dimensions with sources, clearance stack, positive and negative fit checks |
| Can it print in this orientation and work afterward? | [Orientation, support and strength](02-orientation-support-and-strength.md) | Functional surface and load direction, unsupported regions on the mesh and slice, removal path |
| Did the slicer execute the experiment I set up? | [Toolpaths, extrusion and process trials](03-toolpaths-and-process-trials.md) | Actual path features, commanded extrusion rates, plate position, physical observations |
| Does the shape between my sketches meet the requirement? | [Curved shapes and repeated features](04-curves-and-repeated-features.md) | Envelope, sections at and between stations, radii and joins, pattern density by region |

For a new part, copy the [brief](../../templates/design-brief.md) first.
Mark each number as a physical measurement, a value from a drawing, a CAD
measurement, an estimate or a design target. Keep the review sheet and
[verification record](../../templates/verification-record.md) with the
version they describe. Record the result of a first article against the same
requirements.

Run the reproductions from the repository root after installing the locked
environment. The CAD and synthetic-toolpath reproductions need no printer.
For your own process trial, review the exact slice and obtain explicit human
approval before starting a print. [Setup and examples](../../README.md) ·
[Workflow](../WORKFLOW.md) · [Tool reference](../TOOLS.md)
