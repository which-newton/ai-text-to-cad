# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "opencv-python-headless==4.10.0.84",
#     "numpy==2.4.6",
#     "pillow==12.3.0",
#     "pillow-heif==1.8.1",
#     "pytest==9.1.1",
# ]
# ///
"""Fast tests for fbmeasure.py on synthetic photos (quarter resolution, 1428 x 1071).

Run either way (from this folder):

    uv run test_fbmeasure.py
    uv run --no-project --with-requirements test_fbmeasure.py pytest -q -p no:cacheprovider test_fbmeasure.py

The full-resolution acceptance test is `uv run fbmeasure.py selftest`. Tolerances here are
for quarter-resolution images (pixels 4x larger in mm), so they are about 2x the
full-resolution acceptance limits; the actual errors are usually far smaller.
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402

import fbmeasure as fb  # noqa: E402

SCALE = 0.25
TD = json.loads(fb.DEFAULT_TARGET.read_text())


@pytest.fixture(scope="module")
def topdown():
    return fb.run_case_topdown(TD, SCALE)


def test_dictionary_and_target_geometry():
    d = fb.check_dictionary(TD)
    assert d["ids_unique"] and d["json_corner_max_error_mm"] < 1e-3
    assert d["dict100_prefix_is_dict50"] and d["max_id_in_dictionary"]
    assert d["closeup_saddle_max_error_mm"] < 1e-3 and d["closeup_markers_in_white_squares"]


def test_dictionary_only_runs_an_explicit_generator(tmp_path, monkeypatch):
    parts = tmp_path / "parts"
    parts.mkdir()
    generator = parts / "photo_target.py"
    generator.write_text('raise RuntimeError("generator ran")\n')
    monkeypatch.setattr(fb, "HERE", tmp_path / "measure")
    assert fb.check_dictionary(TD)["photo_target"] is None
    with pytest.raises(RuntimeError, match="generator ran"):
        fb.check_dictionary(TD, generator)


def test_target_sheet_matches_the_photo_geometry(tmp_path):
    output = tmp_path / "target.svg"
    assert fb.main(["target-sheet", "-o", str(output)]) == 0
    page = ET.parse(output).getroot()
    ns = {"svg": "http://www.w3.org/2000/svg"}
    assert (page.get("width"), page.get("height"), page.get("viewBox")) == (
        "210mm", "297mm", "0 0 210 297",
    )
    assert page.find("svg:rect[@id='opening']", ns).get("width") == "137"
    assert page.find("svg:rect[@id='opening']", ns).get("height") == "142"
    for axis, length in (("x", 137), ("y", 142)):
        line = page.find(f".//svg:line[@id='scale-{axis}']", ns)
        assert abs(float(line.get(f"{axis}2")) - float(line.get(f"{axis}1"))) == length

    px_per_mm = 6
    image = np.full((297 * px_per_mm, 210 * px_per_mm), 255, dtype=np.uint8)
    groups = page.findall(".//svg:g[@data-marker-id]", ns)
    markers = {m["id"]: m for m in TD["markers"] if m["on"] == "plate"}
    assert sorted(int(group.get("data-marker-id")) for group in groups) == sorted(markers)
    expected_corners = {}
    for marker in groups:
        marker_id = int(marker.get("data-marker-id"))
        world = np.asarray(markers[marker_id]["corners"])[:, :2]
        expected_corners[marker_id] = expected = np.c_[18.5 + world[:, 0], 237.5 - world[:, 1]]
        cells = np.array([[float(cell.get(k)) for k in ("x", "y", "width", "height")]
                          for cell in marker.findall("svg:rect", ns)])
        np.testing.assert_allclose(cells[:, :2].min(axis=0), expected[0], rtol=0, atol=0.0001)
        np.testing.assert_allclose((cells[:, :2] + cells[:, 2:]).max(axis=0), expected[2], rtol=0, atol=0.0001)
        for x, y, w, h in np.rint(cells * px_per_mm).astype(int):
            image[y:y + h, x:x + w] = 0

    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_100)
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary).detectMarkers(image)
    assert ids is not None
    assert sorted(ids.ravel()) == sorted(markers) == list(range(36))
    for marker_id, detected in zip(ids.ravel(), corners):
        # Raster detection reports inclusive border pixels within one pixel of the vector corners.
        expected_pixels = np.rint(expected_corners[marker_id] * px_per_mm)
        assert np.max(np.abs(detected[0] - expected_pixels)) <= 1


@pytest.mark.parametrize("code", range(1, 9))
def test_orientation_maps_match_pillow(code):
    a = np.arange(5 * 7 * 3, dtype=np.uint8).reshape(5, 7, 3)
    im = Image.fromarray(a)
    ex = im.getexif()
    ex[0x0112] = code
    im.info["exif"] = ex.tobytes()
    ref = np.asarray(ImageOps.exif_transpose(Image.open(_roundtrip(im, ex))))
    assert np.array_equal(fb.apply_orientation(a, code), ref)
    pts = np.array([[0, 0], [6, 0], [2, 3], [6, 4]], float)
    up = fb.display_from_stored(pts, code, (7, 5))
    for (x, y), (X, Y) in zip(pts.astype(int), up.astype(int)):
        assert np.array_equal(ref[Y, X], a[y, x])
    assert np.allclose(fb.stored_from_display(up, code, (7, 5)), pts)
    assert fb.apply_orientation(fb.apply_orientation(a, code), fb.inverse_orientation(code)).tobytes() == a.tobytes()


def _roundtrip(im, ex):
    import io
    buf = io.BytesIO()
    im.save(buf, format="PNG", exif=ex.tobytes())
    buf.seek(0)
    return buf


@pytest.mark.parametrize("ext", ["jpg", "heic"])
def test_photo_loading_keeps_sensor_orientation(tmp_path, ext):
    yy, xx = np.mgrid[0:120, 0:160]
    a = np.stack([xx * 1.5, yy * 2, np.full_like(xx, 80)], -1).astype(np.uint8)
    a[:30, :40] = [255, 0, 0]
    ex = Image.Exif()
    ex[0x0112] = 6
    if ext == "heic":
        import pillow_heif
        pillow_heif.register_heif_opener()
    Image.fromarray(a).save(tmp_path / f"p.{ext}", exif=ex.tobytes(), quality=95)
    ph = fb.load_photo(tmp_path / f"p.{ext}")
    assert ph.size == (160, 120) and ph.orientation == 6
    assert np.abs(ph.image[..., ::-1].astype(int) - a).mean() < 3
    assert ph.upright(ph.image).shape[:2] == (160, 120)


def test_heic_without_pillow_heif_is_a_clear_error(tmp_path, monkeypatch):
    f = tmp_path / "x.heic"
    f.write_bytes(b"\x00\x00\x00\x18ftypheic" + bytes(32))
    monkeypatch.setitem(sys.modules, "pillow_heif", None)          # import now raises ImportError
    with pytest.raises(fb.FBError, match="pillow-heif"):
        fb.load_photo(f)


def test_projection_matches_opencv_and_backprojects():
    cam = fb.synth_camera(SCALE)
    R, t = fb.look_at(fb.orbit((86, 89, 0), 40, -70, 300), (86, 89, 0))
    X = np.random.default_rng(1).uniform([0, 0, -3], [173, 178, 20], (200, 3))
    uv = fb.project(X, R, t, cam)
    ref = cv2.projectPoints(X, cv2.Rodrigues(R)[0], t, cam.K, cam.dist)[0].reshape(-1, 2)
    assert np.abs(uv - ref).max() < 1e-6
    back = fb.backproject_plane(uv, R, t, cam, (0, 0, 1), 0.0)
    flat = X.copy()
    flat[:, 2] = 0
    assert np.abs(fb.backproject_plane(fb.project(flat, R, t, cam), R, t, cam, (0, 0, 1), 0.0) - flat).max() < 1e-6
    assert np.all(np.isfinite(back))


def test_topdown_pose_and_footprint(topdown):
    r = topdown
    assert r["markers_used"] == 36
    assert abs(r["height_error_mm"]) < 0.5
    assert np.linalg.norm(r["camera_error_mm"]) < 1.0
    assert abs(r["bleed_mm"] - 0.08) < 0.05                 # print bleed of the synthetic plate
    assert abs(r["length_error_mm"]) < 0.2 and abs(r["width_error_mm"]) < 0.2
    assert abs(r["hole_d_error_mm"]) < 0.3 and r["hole_centre_error_mm"] < 0.3
    assert r["n_objects"] == 1 and not r["measure"]["objects"][0]["touches_card_edge"]


def test_single_plane_includes_near_walls():
    """Back-projecting a tall part's whole outline onto its top plane over-measures it:
    the visible near-side wall is included. Prism mode removes that."""
    r = fb.run_case_topdown(TD, SCALE, prism=False)
    assert r["width_error_mm"] > 0.12


def test_occlusion_and_card_edge_flag():
    occ = {"centre": (160.0, 75.0), "size": (34.0, 110.0, 2.0), "angle": 4.0, "rgb": (30, 110, 60)}
    b0 = fb.default_scene(TD)["boxes"][0]
    r = fb.run_case_topdown(TD, SCALE, scene_kw={"boxes": [b0, occ]}, seed=3)
    assert 24 <= r["markers_used"] < 36 and abs(r["height_error_mm"]) < 0.5
    assert abs(r["length_error_mm"]) < 0.2 and abs(r["width_error_mm"]) < 0.2
    assert any(o["touches_card_edge"] for o in r["measure"]["objects"])


def test_obliques_triangulation_and_height():
    r = fb.run_case_obliques(TD, SCALE, views=fb.OBLIQUE_VIEWS[:3])
    assert max(r["camera_error_mm"]) < 1.0
    assert max(abs(e) for e in r["tri_height_error_mm"]) < 0.4
    assert max(abs(e) for e in r["single_view_height_error_mm"]) < 0.6


def test_closeup_card_pose_and_points():
    r = fb.run_case_closeup(TD, SCALE)
    assert r["views"][0]["frame_markers"] == 0 and r["views"][0]["main_body"] == "closeup_card"
    assert all(v["saddles"] >= 30 for v in r["views"])
    assert max(np.linalg.norm(v["camera_error_mm"]) for v in r["views"]) < 0.1
    assert max(max(v["card_plane_point_error_mm"]) for v in r["views"]) < 0.06
    assert max(np.linalg.norm(e) for e in r["triangulated_top_error_mm"]) < 0.1
    co = fb.run_case_card_offset(TD, SCALE)
    assert abs(co["dx_error_mm"]) < 0.06 and abs(co["dy_error_mm"]) < 0.06 and co["measure_refused"]


def test_errors_are_clear():
    target = fb.Target(TD)
    cam = fb.synth_camera(SCALE)
    blank = fb.Photo("blank", np.full((cam.size[1], cam.size[0], 3), 128, np.uint8), 1, {})
    with pytest.raises(fb.FBError, match="markers detected"):
        fb.solve_photo(blank, cam, target)
    with pytest.raises(fb.FBError, match="focal"):
        fb.camera_from_exif(blank, None, [])
    w: list = []
    fb.camera_from_exif(fb.Photo("x", blank.image, 1, {"focal_35mm": 24.0}), None, w)
    assert "NO CAMERA CALIBRATION" in w[0]


def _topdown_render(blur_px):
    cam = fb.synth_camera(SCALE)
    scene = fb.default_scene(TD)
    scene["boxes"] = []
    R, t = fb.look_at((84.0, 92.0, 205.0), (89.5, 87.0, 0.0), up=(0, 1, 0), roll_deg=1.0)
    return cv2.cvtColor(fb.render_photo(scene, cam, R, t, ss=4, blur_px=blur_px, seed=3), cv2.COLOR_BGR2GRAY)


def _edge_widths(gray):
    dets = [d for d in fb.detect_markers(gray) if d.id < 36]
    return dets, [fb.marker_edge_width(fb._SRGB_LUT[gray], d) for d in dets]


def test_edge_width_follows_optical_blur():
    """About 2.5 sigma of a Gaussian blur, in linear light; sharper photos measure narrower."""
    med = {}
    for blur in (0.8, 2.5):
        _, w = _edge_widths(_topdown_render(blur))
        med[blur] = float(np.median([x for x in w if np.isfinite(x)]))
    assert med[2.5] > 2 * med[0.8]
    assert 2.0 < med[2.5] / 2.5 < 3.1, med


def test_blur_gate_leaves_out_only_the_out_of_focus_codes():
    """Half the photo out of focus (as with AF locked on a subject): the gate drops codes
    there and keeps every code on the sharp half; factor 0 keeps everything."""
    sharp, soft = _topdown_render(0.8), _topdown_render(3.0)
    W = sharp.shape[1]
    gray = sharp.copy()
    gray[:, W // 2:] = soft[:, W // 2:]
    dets, widths = _edge_widths(gray)
    kept, excluded, ref = fb.blur_gate(dets, widths)
    on_sharp = [d.id for d in dets if d.corners[:, 0].max() < W // 2 - 4]
    on_soft = [d.id for d in dets if d.corners[:, 0].min() > W // 2 + 4]
    assert len(on_sharp) >= 8 and len(on_soft) >= 4
    gone = {d.id for d, _ in excluded}
    assert not gone & set(on_sharp)
    assert len(gone & set(on_soft)) >= 0.8 * len(on_soft)
    assert ref is not None and all(w > fb.BLUR_FACTOR * ref for _, w in excluded)
    assert fb.blur_gate(dets, widths, 0)[1] == []


def test_cli_refuses_to_overwrite_the_target(tmp_path, capsys):
    target = tmp_path / "target.json"
    target.write_bytes(fb.DEFAULT_TARGET.read_bytes())
    original = target.read_bytes()
    assert fb.main(["scale", "--opening-x", "137", "--opening-y", "142",
                    "--target", str(target), "-o", str(target)]) == 2
    assert "would overwrite input" in capsys.readouterr().err
    assert target.read_bytes() == original


def test_selftest_refuses_to_overwrite_the_explicit_generator(tmp_path, capsys):
    generator = tmp_path / "photo_target.py"
    generator.write_text('raise RuntimeError("generator ran")\n')
    (tmp_path / "selftest_report.json").hardlink_to(generator)
    original = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert fb.main(["selftest", "--quick", "--out", str(tmp_path), "--photo-target", str(generator)]) == 2
    assert "would overwrite input" in capsys.readouterr().err
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == original


@pytest.mark.parametrize("collision", ["photo", "overlay", "camera-sidecar", "measure-top", "output-alias"])
def test_cli_checks_all_outputs_before_writing(tmp_path, topdown, capsys, collision):
    photo = tmp_path / "photo.png"
    camera = tmp_path / "camera.json"
    output = tmp_path / "result.json"
    cv2.imwrite(str(photo), topdown["photo"].image)
    camera.write_text(json.dumps(fb.synth_camera(SCALE).to_json()))
    args = ["pose", str(photo), "--camera", str(camera), "-o", str(output)]
    error = "would overwrite input"
    if collision == "photo":
        args[-1] = str(photo)
    elif collision == "overlay":
        output.with_suffix(".png").symlink_to(photo)
        args.append("--overlay")
    elif collision == "camera-sidecar":
        output.hardlink_to(camera)
        args[0] = "rectify"
        args[-1] = str(output.with_suffix(".png"))
    elif collision == "measure-top":
        (tmp_path / "result_top.png").hardlink_to(photo)
        args[0] = "measure"
        args[-1] = str(output.with_suffix(".png"))
    else:
        args.append("--overlay")
        output.write_bytes(b"prior result")
        output.with_suffix(".png").hardlink_to(output)
        error = "aliases another output"
    original = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert fb.main(args) == 2
    assert error in capsys.readouterr().err
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == original


def test_triangulate_protects_relative_photo_paths(tmp_path, topdown, capsys):
    image = tmp_path / "photo.png"
    points = tmp_path / "points.json"
    cv2.imwrite(str(image), topdown["photo"].image)
    photo_bytes = image.read_bytes()
    points.write_text(json.dumps({"points": [{"photo": image.name, "u": 20, "v": 20, "label": "point", "z": 0}]}))
    assert fb.main(["triangulate", str(points), "--focal-35mm", "24", "-o", str(image)]) == 2
    assert "would overwrite input" in capsys.readouterr().err
    assert image.read_bytes() == photo_bytes


def test_cli_end_to_end(tmp_path, topdown):
    """scale -> pose -> rectify -> measure -> height -> triangulate through main()."""
    cam = fb.synth_camera(SCALE)
    (tmp_path / "camera.json").write_text(json.dumps(cam.to_json()))
    sx, sy = fb.default_scene(TD)["plate_scale"]
    assert fb.main(["scale", "--opening-x", f"{137 * sx:.4f}", "--opening-y", f"{142 * sy:.4f}",
                    "-o", str(tmp_path / "plate.json")]) == 0
    photo = tmp_path / "top.png"
    cv2.imwrite(str(photo), topdown["photo"].image)
    common = ["--camera", str(tmp_path / "camera.json"), "--plate", str(tmp_path / "plate.json")]
    assert fb.main(["pose", str(photo), *common, "--overlay"]) == 0
    pose = json.loads((tmp_path / "top.pose.json").read_text())
    assert pose["plate"]["markers_used"] and abs(pose["plate"]["height_above_code_face_mm"] - 205) < 1
    assert fb.main(["pose", str(photo), *common, "--overlay"]) == 0
    assert fb.main(["rectify", str(photo), *common, "--px-per-mm", "5", "--annotate"]) == 0
    side = json.loads((tmp_path / "top.rect_z0.json").read_text())
    assert side["px_per_mm"] == 5 and side["size_px"][0] == round(side["size_mm"][0] * 5)
    assert fb.main(["measure", str(photo), *common, "--height", "10"]) == 0
    m = json.loads((tmp_path / "top.measure.json").read_text())
    r = m["objects"][0]["edge_fit_rect"]
    assert abs(r["length_mm"] - 40) < 0.2 and abs(r["width_mm"] - 25) < 0.2
    assert "prism" in m["outline_plane"] and (tmp_path / "top.measure_top.png").exists()
    # two oblique photos and picked pixels of the box's top corners
    scene = fb.default_scene(TD)
    tops = np.c_[fb.box_truth(scene["boxes"][0])["corners"], np.full(4, 10.0)]
    pts = []
    for k, (el, az, dist, roll) in enumerate(fb.OBLIQUE_VIEWS[:2]):
        R, t = fb.look_at(fb.orbit((86.5, 89.0, 0.0), el, az, dist), (86.5, 92.0, 0.0), roll_deg=roll)
        cv2.imwrite(str(tmp_path / f"ob{k}.png"), fb.render_photo(scene, cam, R, t, seed=k))
        for j, uv in enumerate(fb.project(tops, R, t, cam)):
            pts.append({"photo": f"ob{k}.png", "u": float(uv[0]), "v": float(uv[1]), "label": f"top{j}"})
        if k == 0:
            base = fb.project(np.c_[tops[:, :2], np.zeros(4)], R, t, cam)
            top_uv = fb.project(tops, R, t, cam)
    (tmp_path / "pts.json").write_text(json.dumps({"points": pts, "distances": [["top0", "top1"]]}))
    assert fb.main(["triangulate", str(tmp_path / "pts.json"), *common]) == 0
    tri = json.loads((tmp_path / "pts.triangulated.json").read_text())
    assert all(abs(tri["points"][f"top{j}"]["xyz_mm"][2] - 10) < 0.3 for j in range(4))
    assert abs(tri["distances"]["top0-top1"] - 40) < 0.3
    # single-view height on a vertical edge seen in the first oblique view (corner 0 faces it)
    assert fb.main(["height", str(tmp_path / "ob0.png"), *common, "--pair", *map(str, base[0]),
                    *map(str, top_uv[0])]) == 0
    h = json.loads((tmp_path / "ob0.height.json").read_text())
    assert abs(h["pairs"][0]["height_above_base_mm"] - 10) < 0.3


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider", *sys.argv[1:]]))
