"""Synthetic cases for scripts/fill_check.py: a packed block must fail, a gapped one and a thin skin must pass."""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fill_check  # noqa: E402

FIL_AREA = math.pi * (1.75 / 2) ** 2


def block(x0, y0, size, layers, pitch, flow, lh=0.2, width=0.45, solid_layers=None):
    """A square of straight lines, turning 90 degrees each layer. pitch = line spacing in mm.
    solid_layers: layers (from the top) printed at pitch = width whatever `pitch` says."""
    out = ["G90", "M83"]
    for k in range(layers):
        p = width if solid_layers and k >= layers - solid_layers else pitch
        out += ["; CHANGE_LAYER", f"; Z_HEIGHT: {(k + 1) * lh:.2f}", f"; LAYER_HEIGHT: {lh}",
                "; FEATURE: Internal solid infill", f"; LINE_WIDTH: {width}"]
        e = size * width * lh * flow / FIL_AREA
        for i in range(int(size / p)):
            a = x0 + (i + 0.5) * p
            if k % 2:
                out += [f"G1 X{x0:.3f} Y{a:.3f} F6000", f"G1 X{x0 + size:.3f} Y{a:.3f} E{e:.5f}"]
            else:
                out += [f"G1 X{a:.3f} Y{y0:.3f} F6000", f"G1 X{a:.3f} Y{y0 + size:.3f} E{e:.5f}"]
    return "\n".join(out) + "\n"


class FillCheck(unittest.TestCase):
    def run_on(self, text):
        path = Path(self.id().split(".")[-1] + ".gcode")
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / path
            f.write_text(text)
            return fill_check.check(f)

    def test_packed_block_fails(self):
        r = self.run_on(block(98, 98, 60, 65, 0.45, 1.046))
        self.assertEqual(r["fill"], "FAIL")
        self.assertGreater(r["trapped_surplus_mm"], fill_check.FAIL_MM)
        self.assertTrue(r["centred"])

    def test_eighty_percent_passes(self):
        r = self.run_on(block(98, 98, 60, 65, 0.45 / 0.8, 1.046))
        self.assertEqual(r["fill"], "pass")
        self.assertEqual(r["trapped_surplus_mm"], 0.0)

    def test_top_skin_passes(self):
        r = self.run_on(block(98, 98, 60, 65, 0.45 / 0.25, 1.046, solid_layers=5))
        self.assertEqual(r["fill"], "pass")

    def test_exact_fill_passes(self):
        r = self.run_on(block(98, 98, 60, 65, 0.45, 1.0))               # packed, but nothing over
        self.assertEqual(r["fill"], "pass")

    def test_narrow_solid_passes(self):
        r = self.run_on(block(124, 124, 8, 65, 0.45, 1.046))            # an 8 mm boss: its sides are free
        self.assertEqual(r["fill"], "pass")

    def test_corner_plate_is_not_centred(self):
        r = self.run_on(block(3, 3, 120, 3, 0.45 / 0.25, 1.0))
        self.assertFalse(r["centred"])
        self.assertFalse(r["ok"])
        self.assertGreater(r["could_move_to_centre_mm"][0], 50)

    def test_full_bed_plate_is_centred(self):
        r = self.run_on(block(3, 3, 250, 2, 0.45 / 0.15, 1.0))
        self.assertTrue(r["centred"])


if __name__ == "__main__":
    unittest.main()
