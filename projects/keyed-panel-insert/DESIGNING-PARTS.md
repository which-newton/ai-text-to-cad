# Keyed insert and dummy panel interfaces

The insert blanks a synthetic rectangular panel recess. The flange registers
in the recess to fix the orientation. Two cantilevers are intended to spring
out behind the panel when it is seated. The key must enter the extra opening
on +X. These dimensions are original design targets for the example. The
dummy panel represents no manufactured hardware.

## Datums and nominal dimensions

All dimensions are in millimetres. In the assembly frame, the recess and
insert are centred at X=0, Y=0, the exposed face of the seated flange is Z=0,
and insertion proceeds in +Z. The recess floor and underside of the flange
meet at Z=2.4. The back surface of the panel is Z=5.4.

| Interface | Dummy panel | Insert | Nominal clearance or engagement |
| --- | --- | --- | --- |
| Flange recess | 34.6 × 26.6, depth 2.4 | 34.0 × 26.0 × 2.4 | 0.30 each side in X/Y. Z contact sets the seat. |
| Square opening | 20.0 × 20.0, 3.0 thick | 19.4 × 19.4 guide envelope through the panel | 0.30 each side before the key and snaps. |
| Key opening | +X to X=12.6, width 4.6 along Y | +X to X=12.3, width 4.0 along Y | 0.30 per side and 0.30 at the tip. |
| Snap arms | Opposite X walls, panel ends at Z=5.4 | 1.2 stem thickness, 3.6 width, centres at Y=−5.0 | Tooth peaks at X=±10.5 behind the panel. |
| Arm relief | Opening walls at X=±10.0 | Arm inner faces at X=±8.4, relief bottoms at X=±7.5 | 0.50 inward travel at each tooth for nominal passage. The nominal inner gap is 0.90. |

The v1 key is rotated +90° about Z, projecting towards +Y. Only the key's
placement changes in v2. The 34.0 mm flange dimension cannot enter the 26.6 mm
recess dimension if the whole insert is rotated 90°.

The insert sits flange-face down at Z=0 in its STL. The panel STL is flipped
180° about X and translated +5.4 mm in Z relative to the assembly frame, so
its back face sits on the bed and its flange recess opens upward. The same
rotation and translation convert that exported panel back to the assembly
frame.

## Fit acceptance and limits

At the nominal seat the corrected insert must have no solid overlap with
the panel within 0.001 mm³. At 0.25 mm beyond that seat it must hit the flange
stop. The planted v1 defect must overlap the wall on +Y. At a point 1.5 mm
before the nominal seat the rigid v2 model is expected to interfere with the
panel at the snap teeth. The insertion and removal motions depend on actual
arm flex. Rear access to both arms is assumed for release.

The 0.30 mm clearances and the 0.40 mm difference between arm gap and nominal
travel are budgets for combined dimensional error, centring error, surface
texture and deformation. Larger errors can cause a binding fit or remove
the travel available to the arms. There is no material qualification or
verified range of panel thicknesses for this example. Check printed flange,
opening, key and snap dimensions, then trial insertion, seating, retention
and removal on a first article before relying on either snap arm.
