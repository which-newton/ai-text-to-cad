#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "opencv-python-headless==4.10.0.84",
#     "numpy==2.4.6",
#     "pillow==12.3.0",
#     "pillow-heif==1.8.1",
# ]
# ///
"""fbmeasure: measure parts from phone photos of the Fusion Buddy code frame.

Run it with uv, which fetches the pinned dependencies by itself:

    uv run fbmeasure.py --help
    uv run fbmeasure.py selftest

Frames and conventions
----------------------
T       Target frame (target_v1.json): origin at the front-left outer corner of the code
        face, x right, y away from you, z up. The code face and the card face are z = 0,
        the table is z = -3. Every length is in mm.
P       Back-panel frame: the panel's nominal position in T (face at y = 178, centred on
        the plate). The panel can stand anywhere along the back edge, so P equals T only
        after its offset has been solved from a photo that also shows the plate's codes.
Pixels  Images are processed in the sensor's stored orientation, so one calibration covers
        portrait and landscape shots. Pixel coordinates that people type (triangulate,
        height) are in the *upright* photo, as an image viewer shows it. Pixel centres
        are at integer coordinates (OpenCV's convention).
Pose    X_cam = R @ X_T + t (OpenCV). The camera centre in T is C = -R.T @ t.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import math
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

try:
    import cv2
    import numpy as np
    from PIL import Image
except ImportError as _e:      # run without uv and without the libraries installed
    sys.exit(f"fbmeasure needs {_e.name}: run it with `uv run fbmeasure.py ...` (uv installs the pinned "
             "libraries), or `pip install opencv-python-headless numpy pillow pillow-heif`")

TOOL = "fbmeasure"
VERSION = "1.1.0"   # 1.1.0 (6 Nov 2026): calibrate leaves out out-of-focus codes (--blur-factor)
HERE = Path(__file__).resolve().parent
DEFAULT_TARGET = HERE / "target_v1.json"
FULL_FRAME_DIAG_MM = math.hypot(36.0, 24.0)   # "35 mm equivalent" focal lengths refer to this
ARUCO = cv2.aruco
HEIF_EXT = {".heic", ".heif", ".hif"}


class FBError(Exception):
    """A user-facing error: printed without a traceback."""


def now_iso() -> str:
    """Local time read from the clock (never hard-coded)."""
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def warn(warnings: list, msg: str) -> None:
    warnings.append(msg)
    print(f"WARNING: {msg}", file=sys.stderr)


# =========================================================================================
# Target geometry
# =========================================================================================

@dataclass
class Marker:
    id: int
    body: str            # "plate" or "panel"
    centre: np.ndarray   # (3,) in the body frame, mm, shrink-scaled
    right: np.ndarray    # unit vector TL -> TR
    up: np.ndarray       # unit vector BL -> TL
    half_r: float        # half side along `right`, mm
    half_u: float

    def corners(self, bleed: float = 0.0) -> np.ndarray:
        """TL, TR, BR, BL (OpenCV's order). `bleed` grows the black square by that much on
        every side (negative shrinks it), which moves each corner diagonally outwards. The
        centre is unchanged, so diagonal intersections are immune to uniform bleed."""
        out = [self.centre + sr * (self.half_r + bleed) * self.right + su * (self.half_u + bleed) * self.up
               for sr, su in ((-1, 1), (1, 1), (1, -1), (-1, -1))]
        return np.array(out)


BODIES = ("plate", "panel", "closeup_card")


class Target:
    """Marker and plate geometry from target_vN.json, with the owner's shrink scale applied.

    Bodies: "plate" (frame codes, T), "panel" (back panel, its frame P) and "closeup_card"
    (the ChArUco-style card, its frame K = T with the card centred in the window; it has
    +/-0.3 mm play, solved when frame codes are also in view).

    Shrink scale (plate.json) maps nominal coordinates to the printed parts: the plate's
    x' = sx x, y' = sy y about T's origin (the printed corner). Panel markers use sx along
    the panel and the mean scale for heights above the table (an approximation). The
    close-up card is scaled about its board centre by its own measured scale, or by the
    plate's when only the plate was measured."""

    def __init__(self, data: dict, scale=(1.0, 1.0), source: str = "", plate_info: dict | None = None,
                 card_scale=None):
        self.data, self.source, self.plate_info = data, source, plate_info
        self.scale = (float(scale[0]), float(scale[1]))
        self.card_scale = tuple(float(v) for v in (card_scale or self.scale))
        self.dictionary = data.get("dictionary", "DICT_4X4_50")
        p = data["plate"]
        self.plate_w, self.plate_d, self.plate_t = p["width"], p["depth"], p["thickness"]
        sx, sy = self.scale
        sz = 0.5 * (sx + sy)
        cu = data.get("closeup_card")
        if cu:
            n, sq = cu["squares"], cu["square"]
            ox, oy = cu["origin_back_left"][:2]
            self.board_centre = np.array([ox + n * sq / 2, oy - n * sq / 2, 0.0])
        else:
            self.board_centre = np.zeros(3)
        csx, csy = self.card_scale
        self._maps = {"plate": (np.diag([sx, sy, 1.0]), np.zeros(3)),
                      "panel": (np.diag([sx, sy, sz]), np.array([0.0, 0.0, -self.plate_t])),
                      "closeup_card": (np.diag([csx, csy, 1.0]), self.board_centre)}
        self.markers: dict[int, Marker] = {}
        for m in data["markers"]:
            if m["on"] not in BODIES:
                continue
            c, up, nn = (np.array(m[k], float) for k in ("centre", "up", "normal"))
            right = np.cross(up, nn)
            S, o = self._maps[m["on"]]
            h = m["size"] / 2
            self.markers[m["id"]] = Marker(m["id"], m["on"], S @ (c - o) + o, right, up,
                                           h * float(np.linalg.norm(S @ right)), h * float(np.linalg.norm(S @ up)))
        x0, y0, x1, y1 = p["opening"]
        self.opening = (x0 * sx, y0 * sy, x1 * sx, y1 * sy)
        gap_x = ((x1 - x0) - data["card"]["width"]) / 2
        gap_y = ((y1 - y0) - data["card"]["depth"]) / 2
        self.card = (self.opening[0] + gap_x, self.opening[1] + gap_y, self.opening[2] - gap_x, self.opening[3] - gap_y)
        self.card_gap = (gap_x, gap_y)
        self.panel = data.get("panel", {})
        # close-up card saddles (inner chessboard corners): positions, the markers in the
        # two white squares that touch each one, and which diagonal is black
        self.saddles = np.zeros((0, 3))
        self.saddle_adj: list[list[int]] = []
        self.saddle_black: list[int] = []
        if cu:
            S, o = self._maps["closeup_card"]
            raw = np.array(cu["saddle_points"], float)
            self.saddles = (raw - o) @ S.T + o
            cards = [mm for mm in self.markers.values() if mm.body == "closeup_card"]
            blacks = np.array(cu["black_square_centres"], float)
            for q in raw:
                self.saddle_adj.append([mm.id for mm in cards
                                        if np.abs(((mm.centre - o) / np.diag(S) + o)[:2] - q[:2]).max() < 0.6 * sq + 1e-6])
                # +1 when the black squares are at (+x,+y)/(-x,-y) of the saddle, -1 for the other diagonal
                near = blacks[np.abs(blacks - q[:2]).max(1) < 0.6 * sq]
                d = near[0] - q[:2]
                self.saddle_black.append(1 if d[0] * d[1] > 0 else -1)
            self.board_square = sq * float(np.mean(self.card_scale))
            self.board_margin = (sq - cu["marker"]) / 2 * float(np.mean(self.card_scale))
            self.board_extent = (ox, oy - n * sq, ox + n * sq, oy)

    def ids(self, body: str) -> list[int]:
        return sorted(i for i, m in self.markers.items() if m.body == body)

    def plane_axes(self, body: str) -> list[int]:
        return [0, 2] if body == "panel" else [0, 1]

    @property
    def nominal_opening(self) -> tuple[float, float]:
        cc = self.data["plate"]["caliper_check"]
        return float(cc["opening_x"]), float(cc["opening_y"])


def load_target(target_path=None, plate_path=None) -> Target:
    tp = Path(target_path) if target_path else DEFAULT_TARGET
    if not tp.exists():
        raise FBError(f"target geometry {tp} not found (pass --target target_v1.json)")
    data = json.loads(tp.read_text())
    scale, info, cscale = (1.0, 1.0), None, None
    if plate_path:
        info = json.loads(Path(plate_path).read_text())
        if info.get("fbmeasure") != "plate":
            raise FBError(f"{plate_path} is not a plate.json written by `fbmeasure.py scale`")
        if int(info.get("target_version", -1)) != int(data["target_version"]):
            raise FBError(f"{plate_path} is for target v{info.get('target_version')}, this target is v{data['target_version']}")
        scale = tuple(info["scale"])
        cscale = info.get("closeup_scale")
    return Target(data, scale, str(tp), info, cscale)


# =========================================================================================
# Photos: loading, orientation, EXIF
# =========================================================================================

def apply_orientation(img: np.ndarray, code: int) -> np.ndarray:
    """Turn a stored image into the upright (display) image for EXIF orientation `code`."""
    ops = {1: lambda a: a, 2: lambda a: a[:, ::-1], 3: lambda a: a[::-1, ::-1], 4: lambda a: a[::-1],
           5: lambda a: a.swapaxes(0, 1), 6: lambda a: a[::-1].swapaxes(0, 1),
           7: lambda a: a[::-1, ::-1].swapaxes(0, 1), 8: lambda a: a[:, ::-1].swapaxes(0, 1)}
    return np.ascontiguousarray(ops.get(int(code), ops[1])(img))


def inverse_orientation(code: int) -> int:
    return {6: 8, 8: 6}.get(int(code), int(code))   # the other codes are their own inverse


def display_from_stored(xy, code: int, size) -> np.ndarray:
    """Pixel coordinates in the stored image -> upright image. size = stored (W, H)."""
    W, H = size
    x, y = np.asarray(xy, float).reshape(-1, 2).T
    m = {1: (x, y), 2: (W - 1 - x, y), 3: (W - 1 - x, H - 1 - y), 4: (x, H - 1 - y), 5: (y, x),
         6: (H - 1 - y, x), 7: (H - 1 - y, W - 1 - x), 8: (y, W - 1 - x)}[int(code)]
    return np.stack(m, -1)


def stored_from_display(XY, code: int, size) -> np.ndarray:
    W, H = size
    X, Y = np.asarray(XY, float).reshape(-1, 2).T
    m = {1: (X, Y), 2: (W - 1 - X, Y), 3: (W - 1 - X, H - 1 - Y), 4: (X, H - 1 - Y), 5: (Y, X),
         6: (Y, H - 1 - X), 7: (W - 1 - Y, H - 1 - X), 8: (W - 1 - Y, X)}[int(code)]
    return np.stack(m, -1)


@dataclass
class Photo:
    path: str
    image: np.ndarray            # BGR uint8, stored (sensor) orientation
    orientation: int = 1         # EXIF orientation that makes it upright
    exif: dict = field(default_factory=dict)

    @property
    def size(self) -> tuple[int, int]:
        return self.image.shape[1], self.image.shape[0]

    @property
    def gray(self) -> np.ndarray:
        return cv2.cvtColor(self.image, cv2.COLOR_BGR2GRAY)

    def to_stored(self, uv_upright) -> np.ndarray:
        return stored_from_display(uv_upright, self.orientation, self.size)

    def to_upright(self, uv_stored) -> np.ndarray:
        return display_from_stored(uv_stored, self.orientation, self.size)

    def upright(self, img: np.ndarray) -> np.ndarray:
        return apply_orientation(img, self.orientation)


def _exif_value(v):
    try:
        return float(v) if isinstance(v, (int, float)) or hasattr(v, "numerator") else (str(v).strip("\x00 ") if v else None)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def load_photo(path) -> Photo:
    path = Path(path)
    if not path.is_file():
        raise FBError(f"{path}: no such file")
    ext = path.suffix.lower()
    if ext in (".dng", ".raw"):
        raise FBError(f"{path}: RAW/DNG is not supported; use the phone's HEIF or JPEG output")
    head = path.read_bytes()[:32]
    is_heif = ext in HEIF_EXT or b"ftypheic" in head or b"ftypheix" in head or b"ftypmif1" in head
    if is_heif:
        try:
            import pillow_heif
        except ImportError as e:
            raise FBError(f"{path} is HEIF/HEIC, which needs pillow-heif. Run with `uv run fbmeasure.py ...` "
                          "(installs it) or `pip install pillow-heif`, or export the photo as JPEG.") from e
        pillow_heif.register_heif_opener()
    try:
        im = Image.open(path)
        im.load()
    except Exception as e:  # noqa: BLE001 - surface any decoder failure as a user error
        raise FBError(f"{path}: cannot read image ({e})") from e
    exif = im.getexif()
    sub = exif.get_ifd(0x8769) if exif else {}
    rgb = np.asarray(im.convert("RGB"))
    if im.format in ("HEIF", "AVIF"):
        # pillow-heif has already applied the container's rotation and reset EXIF to 1;
        # undo it to get the sensor's orientation back.
        orient = int(im.info.get("original_orientation") or 1)
        stored = apply_orientation(rgb, inverse_orientation(orient))
    else:
        orient = int(exif.get(0x0112, 1) or 1) if exif else 1
        stored = rgb
    if orient not in range(1, 9):
        orient = 1
    info = {"make": _exif_value(exif.get(0x010F)) if exif else None,
            "model": _exif_value(exif.get(0x0110)) if exif else None,
            "lens": _exif_value(sub.get(0xA434)), "focal_mm": _exif_value(sub.get(0x920A)),
            "focal_35mm": _exif_value(sub.get(0xA405)), "datetime_original": _exif_value(sub.get(0x9003)),
            "format": im.format}
    return Photo(str(path), cv2.cvtColor(np.ascontiguousarray(stored), cv2.COLOR_RGB2BGR), orient, info)


# =========================================================================================
# Camera model
# =========================================================================================

@dataclass
class Camera:
    K: np.ndarray                 # 3x3
    dist: np.ndarray              # k1 k2 p1 p2 k3 (OpenCV's 5-term model)
    size: tuple[int, int]         # image size this K belongs to (sensor orientation)
    source: str
    calibrated: bool
    info: dict = field(default_factory=dict)

    @property
    def f(self) -> float:
        return float(0.5 * (self.K[0, 0] + self.K[1, 1]))

    def for_size(self, size, warnings: list) -> "Camera":
        size = (int(size[0]), int(size[1]))
        if size == tuple(self.size):
            return self
        W, H = self.size
        if size == (H, W):
            raise FBError(f"camera is for {W}x{H} but this photo is {H}x{W} in sensor orientation: "
                          "a different camera or an edited/rotated export. Calibrate with original photos.")
        if abs(size[0] / size[1] - W / H) > 0.003 * W / H:
            raise FBError(f"camera is for {W}x{H}, photo is {size[0]}x{size[1]} (different aspect ratio: "
                          "a crop or another lens mode). Calibrate at the photo's resolution.")
        s = size[0] / W
        K = self.K.copy()
        K[0, 0] *= s
        K[1, 1] *= s
        K[0, 2] = (K[0, 2] + 0.5) * s - 0.5
        K[1, 2] = (K[1, 2] + 0.5) * s - 0.5
        warn(warnings, f"camera calibrated at {W}x{H} scaled to {size[0]}x{size[1]} (x{s:.4f}); "
                       "calibrating at the resolution you shoot is better")
        return Camera(K, self.dist.copy(), size, self.source + f" (scaled x{s:.4f})", self.calibrated, self.info)

    def to_json(self) -> dict:
        return {"fbmeasure": "camera", "version": 1, "image_size": list(self.size),
                "K": self.K.tolist(), "dist": self.dist.tolist(), **self.info}

    @staticmethod
    def load(path) -> "Camera":
        d = json.loads(Path(path).read_text())
        if d.get("fbmeasure") != "camera":
            raise FBError(f"{path} is not a camera.json written by `fbmeasure.py calibrate`")
        dist = np.zeros(5)
        dv = np.array(d["dist"], float).ravel()
        if dv.size > 5 and np.any(dv[5:] != 0):
            raise FBError(f"{path}: only the 5-term distortion model (k1 k2 p1 p2 k3) is supported")
        dist[:min(5, dv.size)] = dv[:5]
        info = {k: v for k, v in d.items() if k not in ("K", "dist", "image_size", "fbmeasure", "version")}
        return Camera(np.array(d["K"], float), dist, tuple(d["image_size"]), str(path), True, info)


def camera_from_exif(photo: Photo, f35: float | None, warnings: list) -> Camera:
    """Fallback without calibration: focal length from the 35 mm-equivalent EXIF value,
    principal point at the image centre, no distortion. Planar measurements stay fairly
    good (the plate's homography absorbs focal error) but distortion is uncorrected."""
    f35 = f35 or photo.exif.get("focal_35mm")
    if not f35:
        raise FBError("no camera calibration (--camera camera.json) and the photo has no 35 mm-equivalent focal "
                      "length in EXIF; pass --focal-35mm (24 for an iPhone main camera at 1x)")
    w, h = photo.size
    f = float(f35) / FULL_FRAME_DIAG_MM * math.hypot(w, h)
    K = np.array([[f, 0, (w - 1) / 2], [0, f, (h - 1) / 2], [0, 0, 1.0]])
    warn(warnings, f"NO CAMERA CALIBRATION: using EXIF/--focal-35mm {float(f35):g} mm equivalent (f = {f:.0f} px), "
                   "principal point at the centre and zero lens distortion. Accuracy is reduced; run "
                   "`fbmeasure.py calibrate` once for your phone.")
    return Camera(K, np.zeros(5), (w, h), f"EXIF fallback ({float(f35):g} mm equiv.)", False,
                  {"focal_35mm": float(f35)})


def get_camera(args, photo: Photo, warnings: list) -> Camera:
    if getattr(args, "camera", None):
        return Camera.load(args.camera).for_size(photo.size, warnings)
    return camera_from_exif(photo, getattr(args, "focal_35mm", None), warnings)


# =========================================================================================
# Projection helpers
# =========================================================================================

def rodrigues(rvec) -> np.ndarray:
    return cv2.Rodrigues(np.asarray(rvec, float).reshape(3, 1))[0]


def project(X, R, t, cam: Camera) -> np.ndarray:
    """Pinhole + Brown-Conrady projection of (N,3) body-frame points to pixels.
    Points behind the camera come back as NaN."""
    X = np.asarray(X)
    Xc = X @ np.asarray(R, X.dtype if X.dtype == np.float32 else float).T + np.asarray(t, float).ravel()
    z = Xc[:, 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        x, y = Xc[:, 0] / z, Xc[:, 1] / z
    k1, k2, p1, p2, k3 = cam.dist[:5]
    r2 = x * x + y * y
    rad = 1 + r2 * (k1 + r2 * (k2 + r2 * k3))
    xd = x * rad + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)
    yd = y * rad + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y
    K = cam.K
    uv = np.stack([K[0, 0] * xd + K[0, 1] * yd + K[0, 2], K[1, 1] * yd + K[1, 2]], -1)
    uv[z <= 0] = np.nan
    return uv


def undistort_norm(uv, cam: Camera) -> np.ndarray:
    """Pixels -> ideal normalised image coordinates (x/z, y/z)."""
    pts = np.asarray(uv, np.float64).reshape(-1, 1, 2)
    if not np.any(cam.dist):
        Ki = np.linalg.inv(cam.K)
        h = np.c_[pts.reshape(-1, 2), np.ones(len(pts))] @ Ki.T
        return h[:, :2] / h[:, 2:]
    crit = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 50, 1e-12)
    return cv2.undistortPointsIter(pts, cam.K, cam.dist, None, None, crit).reshape(-1, 2)


def distort_norm(xn, cam: Camera) -> np.ndarray:
    """Normalised coordinates -> pixels (inverse of undistort_norm)."""
    xn = np.asarray(xn, float).reshape(-1, 2)
    return project(np.c_[xn, np.ones(len(xn))], np.eye(3), np.zeros(3), cam)


def rays(uv, R, t, cam: Camera):
    """Camera centre and (unnormalised) ray directions in the body frame for pixels uv."""
    xn = undistort_norm(uv, cam)
    d = np.c_[xn, np.ones(len(xn))] @ np.asarray(R)   # == (R.T @ d_cam) for each row
    C = -np.asarray(R).T @ np.asarray(t, float).ravel()
    return C, d


def backproject_plane(uv, R, t, cam: Camera, normal, offset) -> np.ndarray:
    """Intersect pixel rays with the plane normal . X = offset (body frame).

    For a horizontal plane z = h this is the inverse of the plane's homography
    H_h = K [r1 r2 (r3 h + t)], done on undistorted rays so lens distortion is handled."""
    C, d = rays(uv, R, t, cam)
    n = np.asarray(normal, float)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = (offset - n @ C) / (d @ n)
    P = C + s[:, None] * d
    P[~(s > 0)] = np.nan
    return P


# =========================================================================================
# Marker detection
# =========================================================================================

_DETECTORS: dict = {}


def aruco_dictionary(name: str):
    if not name.startswith("DICT_") or not hasattr(ARUCO, name):
        raise FBError(f"unknown ArUco dictionary {name!r} in the target JSON")
    return ARUCO.getPredefinedDictionary(getattr(ARUCO, name))


def aruco_detector(name: str = "DICT_4X4_100"):
    if name not in _DETECTORS:
        p = ARUCO.DetectorParameters()
        p.cornerRefinementMethod = ARUCO.CORNER_REFINE_NONE    # refined below at full resolution
        _DETECTORS[name] = ARUCO.ArucoDetector(aruco_dictionary(name), p)
    return _DETECTORS[name]


@dataclass
class Detection:
    id: int
    corners: np.ndarray   # (4,2) stored-orientation pixels, TL TR BR BL of the marker
    side_px: float
    edge_pts: list | None = None   # sub-pixel points on the 4 outer edges (pixels), for refits


def detect_markers(gray: np.ndarray, cam: "Camera | None" = None, max_side: int = 2400,
                   dictionary: str = "DICT_4X4_100") -> list[Detection]:
    """Find DICT_4X4_50 markers. Phone photos are large, and ArUco's adaptive threshold
    works on small windows, so detection runs on downscaled copies (and full resolution
    for small images); corners are then refined on the full-resolution image: first
    cornerSubPix, then edge-line intersections (see edge_line_corners). Without a camera
    the lines are fitted in pixels; calibrate() refits them once intrinsics are known."""
    H, W = gray.shape
    long_side = max(W, H)
    scales = [1.0] if long_side <= 1.25 * max_side else [max_side / long_side, min(1.0, 2 * max_side / long_side)]
    found: list[Detection] = []
    for s in scales:
        img = gray if s == 1.0 else cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        sx, sy = img.shape[1] / W, img.shape[0] / H
        corners, ids, _ = aruco_detector(dictionary).detectMarkers(img)
        if ids is None:
            continue
        for c, i in zip(corners, ids.ravel()):
            c = c.reshape(4, 2).astype(np.float64)
            c = np.c_[(c[:, 0] + 0.5) / sx - 0.5, (c[:, 1] + 0.5) / sy - 0.5]
            side = float(np.mean(np.linalg.norm(c - np.roll(c, -1, 0), axis=1)))
            dup = [k for k, d in enumerate(found) if d.id == int(i)
                   and np.linalg.norm(d.corners.mean(0) - c.mean(0)) < 0.3 * side]
            if dup:
                found[dup[0]] = Detection(int(i), c, side)      # prefer the finer scale
            else:
                found.append(Detection(int(i), c, side))
    lin = _SRGB_LUT[gray]
    out = []
    for d in found:
        d = refine_corners(lin, d)
        d.edge_pts = marker_edges(lin, d)
        out.append(refit_corners(d, cam))
    return out


_SRGB_LUT = np.where(np.arange(256) / 255 <= 0.04045, np.arange(256) / 255 / 12.92,
                     ((np.arange(256) / 255 + 0.055) / 1.055) ** 2.4).astype(np.float32)


def refine_corners(gray: np.ndarray, det: Detection) -> Detection:
    """Sub-pixel corners with cv2.cornerSubPix. The window stays inside one cell so it
    sees only the marker's outer corner (black border cell against the white margin).

    `gray` should be linear light: in gamma-encoded pixels a blurred black/white edge is
    asymmetric (white blooms into black), which pulls corners about half a pixel into
    the black square. Whatever remains (print bleed, the phone's own tone curve) is
    what the pose's bleed term absorbs."""
    c = det.corners
    edges = np.linalg.norm(c - np.roll(c, -1, 0), axis=1)
    cell = float(edges.min()) / 6.0
    win = int(np.clip(round(cell * 0.4), 2, 30))
    pts = c.astype(np.float32).reshape(-1, 1, 2).copy()
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 0.002)
    try:
        cv2.cornerSubPix(gray, pts, (win, win), (-1, -1), crit)
    except cv2.error:
        return det
    new = pts.reshape(4, 2).astype(np.float64)
    moved = np.linalg.norm(new - c, axis=1)
    new[moved > 0.6 * cell] = c[moved > 0.6 * cell]          # refinement wandered off: keep original
    return Detection(det.id, new, float(np.mean(edges)))


def marker_edges(lin: np.ndarray, det: Detection) -> list | None:
    """Sub-pixel points along the four outer edges of a marker (pixels), or None.

    cornerSubPix looks at the corner tip, which blur and the printer's rounded corners
    pull towards the inside of the square by 0.1-0.3 px, varying with blur. The middle
    of each edge is free of that: each point is the centroid of the intensity gradient
    across the edge (symmetric for a blurred step, in linear light), sampled on the
    middle 72 % of the edge so the corner tips are not used."""
    c = det.corners
    edges = np.linalg.norm(c - np.roll(c, -1, 0), axis=1)
    cell = float(edges.min()) / 6.0
    if cell < 2.0:
        return None
    reach = float(np.clip(0.42 * cell, 2.5, 8.0))
    ds = 0.25
    s = np.arange(-reach, reach + 1e-9, ds)
    frac = np.linspace(0.14, 0.86, 25)
    cen = c.mean(0)
    H, W = lin.shape
    out = []
    for k in range(4):
        a, b = c[k], c[(k + 1) % 4]
        tdir = (b - a) / np.linalg.norm(b - a)
        nrm = np.array([tdir[1], -tdir[0]])
        if np.dot(nrm, (a + b) / 2 - cen) < 0:
            nrm = -nrm                                    # outwards: black -> white
        base = a[None] + frac[:, None] * (b - a)[None]
        P = base[:, None, :] + s[None, :, None] * nrm[None, None, :]
        if P[..., 0].min() < 1 or P[..., 1].min() < 1 or P[..., 0].max() > W - 2 or P[..., 1].max() > H - 2:
            return None                                   # marker at the image border
        prof = cv2.remap(lin, P[..., 0].astype(np.float32), P[..., 1].astype(np.float32), cv2.INTER_LINEAR)
        g = np.gradient(prof, ds, axis=1)                 # positive outwards (black -> white)
        contrast = prof[:, -4:].mean(1) - prof[:, :4].mean(1)
        # centroid of the gradient in a +/-3 px window centred on its peak (a wide window
        # lets noise bias the centroid towards the window's centre)
        kpk = np.argmax(cv2.GaussianBlur(g.astype(np.float32), (9, 1), 1.5), 1)
        half = int(round(3.0 / ds))
        idx = np.clip(kpk[:, None] + np.arange(-half, half + 1)[None, :], 0, len(s) - 1)
        gw = np.take_along_axis(g, idx, 1)
        gw = np.maximum(gw - gw.min(1, keepdims=True), 0)
        pos = (gw * s[idx]).sum(1) / np.maximum(gw.sum(1), 1e-12)
        ok = (contrast > 0.25 * max(float(np.max(contrast)), 1e-6)) & (kpk > half // 2) & (kpk < len(s) - 1 - half // 2)
        pts = (base + pos[:, None] * nrm[None])[ok]
        if len(pts) < 8:
            return None
        out.append(pts)
    return out


BLUR_FACTOR = 1.5    # calibrate: drop codes whose edges are this many times wider than the photo's sharp codes


def marker_edge_width(lin: np.ndarray, det: Detection) -> float:
    """How blurred a marker's outer edges are, in pixels: contrast / steepest gradient
    across the edge, in linear light (about 2.5 sigma for a Gaussian blur), median over
    the middle of the four edges. inf when it cannot be measured (tiny, or at the border).
    The profile reaches 0.42 cell either side, so on small codes heavy blur reads low
    (about 2.1 sigma at sigma 2.5 px with 10 px cells); the order of codes is kept.

    Symmetric blur does not move the edge points `marker_edges` finds, but it makes them
    noisier: on the 5 Nov 2026 photos codes with edges 4-6 px wide fitted 1.5x worse than
    those at 2-3 px, so calibrate leaves out the blurriest codes of each photo."""
    c = det.corners
    edges = np.linalg.norm(c - np.roll(c, -1, 0), axis=1)
    cell = float(edges.min()) / 6.0
    if cell < 2.0:
        return math.inf
    reach = float(np.clip(0.42 * cell, 2.5, 8.0))
    ds = 0.25
    s = np.arange(-reach, reach + 1e-9, ds)
    frac = np.linspace(0.2, 0.8, 9)
    cen = c.mean(0)
    H, W = lin.shape
    widths = []
    for k in range(4):
        a, b = c[k], c[(k + 1) % 4]
        tdir = (b - a) / np.linalg.norm(b - a)
        nrm = np.array([tdir[1], -tdir[0]])
        if np.dot(nrm, (a + b) / 2 - cen) < 0:
            nrm = -nrm                                    # outwards: black -> white
        P = (a[None] + frac[:, None] * (b - a)[None])[:, None, :] + s[None, :, None] * nrm[None, None, :]
        if P[..., 0].min() < 1 or P[..., 1].min() < 1 or P[..., 0].max() > W - 2 or P[..., 1].max() > H - 2:
            return math.inf
        prof = cv2.remap(lin, P[..., 0].astype(np.float32), P[..., 1].astype(np.float32), cv2.INTER_LINEAR)
        prof = cv2.GaussianBlur(prof.astype(np.float32), (5, 1), 0.75)       # along the profile only
        g = np.gradient(prof, ds, axis=1)
        contrast = prof[:, -4:].mean(1) - prof[:, :4].mean(1)
        peak = g.max(1)
        ok = (contrast > 0) & (peak > 0)
        widths.extend((contrast[ok] / peak[ok]).tolist())
    return float(np.median(widths)) if widths else math.inf


def blur_gate(dets: list, widths: list, factor: float = BLUR_FACTOR):
    """Split one photo's detections into (kept, excluded, reference width). A code is
    excluded when its edge width is more than `factor` x the photo's 25th-percentile width,
    i.e. its sharp codes: relative, so it follows where each photo was focused (AF lock, or
    a subject in focus, always leaves some codes soft) instead of an absolute pixel size.
    Codes whose width could not be measured are kept. factor <= 0 keeps everything."""
    finite = [w for w in widths if math.isfinite(w)]
    if factor <= 0 or len(finite) < 4:
        return list(dets), [], None
    ref = float(np.percentile(finite, 25))
    kept, excluded = [], []
    for d, w in zip(dets, widths):
        (excluded if math.isfinite(w) and w > factor * ref else kept).append((d, w))
    return [d for d, _ in kept], excluded, ref


def refit_corners(det: Detection, cam: "Camera | None") -> Detection:
    """Corners = intersections of lines fitted (total least squares) to the edge points.
    With a camera the points are undistorted first, so the edges are truly straight."""
    if not det.edge_pts:
        return det
    lines = []
    for pts in det.edge_pts:
        q = undistort_norm(pts, cam) if cam is not None else pts
        for _ in range(2):                                # one outlier pass
            m = q.mean(0)
            nl = np.linalg.svd(q - m)[2][1]
            r = (q - m) @ nl
            keep = np.abs(r) < 3 * max(float(np.std(r)), 1e-12)
            if keep.all() or keep.sum() < 6:
                break
            q = q[keep]
        lines.append(np.r_[nl, -nl @ m])
    out = []
    for k in range(4):
        x = np.cross(lines[(k - 1) % 4], lines[k])
        out.append(x[:2] / x[2])
    out = np.array(out)
    if cam is not None:
        out = distort_norm(out, cam)
    cell = det.side_px / 6
    if not np.all(np.isfinite(out)) or np.linalg.norm(out - det.corners, axis=1).max() > 0.5 * cell:
        return det
    return Detection(det.id, out, det.side_px, det.edge_pts)


# =========================================================================================
# Pose
# =========================================================================================

POSE_METHODS = ("bleed", "corners", "centres", "saddles")
FRAME_METHODS = ("bleed", "corners", "centres")         # "saddles" exists only on the close-up card


@dataclass
class Pose:
    body: str
    R: np.ndarray
    t: np.ndarray
    used: list
    rejected: dict
    rms_px: float
    per_marker_px: dict
    bleed_mm: float
    method: str
    sigma_C: np.ndarray
    n_points: int
    saddles_used: list = field(default_factory=list)
    saddle_rms_px: float | None = None

    @property
    def C(self) -> np.ndarray:
        return -self.R.T @ self.t

    @property
    def rvec(self) -> np.ndarray:
        return cv2.Rodrigues(self.R)[0].ravel()

    def looking_down_deg(self) -> float:
        """Angle of the optical axis below the horizontal (90 = straight down)."""
        return float(np.degrees(np.arcsin(np.clip(-self.R[2, 2], -1, 1))))

    def summary(self) -> dict:
        C = self.C
        return {"body": self.body, "method": self.method,
                "camera_centre_mm": [round(float(v), 3) for v in C],
                "height_above_code_face_mm": round(float(C[2]), 3),
                "sigma_camera_centre_mm": [round(float(v), 3) for v in self.sigma_C],
                "optical_axis_below_horizontal_deg": round(self.looking_down_deg(), 2),
                "tilt_from_straight_down_deg": round(90 - self.looking_down_deg(), 2),
                "reprojection_rms_px": round(self.rms_px, 3), "points": self.n_points,
                "markers_used": self.used, "markers_rejected": self.rejected,
                "bleed_estimate_mm": round(self.bleed_mm, 4),
                "per_marker_rms_px": {str(k): round(v, 3) for k, v in self.per_marker_px.items()},
                "rvec": [float(v) for v in self.rvec], "tvec": [float(v) for v in self.t]}


def diag_centres(norm4: np.ndarray) -> np.ndarray:
    """Intersection of each marker's diagonals, in undistorted normalised coordinates.

    A perspective view maps straight lines to straight lines and the diagonal
    intersection of the printed square to the image of its centre, exactly. Uniform print
    bleed or blooming moves all four corners outwards along the diagonals, so the
    intersection does not move: centres are bleed-invariant (one point per marker)."""
    a, b, c, d = norm4[:, 0], norm4[:, 1], norm4[:, 2], norm4[:, 3]
    h = lambda p: np.c_[p, np.ones(len(p))]
    l1 = np.cross(h(a), h(c))
    l2 = np.cross(h(b), h(d))
    x = np.cross(l1, l2)
    return x[:, :2] / x[:, 2:3]


def _lm(fun, p0, iters=60):
    """Levenberg-Marquardt for small problems; fun(p) -> (residuals, Jacobian)."""
    p = np.asarray(p0, float).copy()
    r, J = fun(p)
    cost = r @ r
    lam = 1e-3
    for _ in range(iters):
        A, g = J.T @ J, J.T @ r
        improved = False
        while lam < 1e10:
            step = np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-12), -g)
            r2, J2 = fun(p + step)
            c2 = r2 @ r2
            if np.isfinite(c2) and c2 < cost:
                done = (cost - c2) < 1e-12 * max(cost, 1e-30) or np.abs(step).max() < 1e-12
                p, r, J, cost = p + step, r2, J2, c2
                lam = max(lam / 4, 1e-9)
                improved = True
                break
            lam *= 5
        if not improved or done:
            break
    return p, r, J


def _pose_problem(markers, img_pts, cam: Camera, method: str, extra_X=None):
    """Residual function for LM over (rvec, tvec[, bleed]). Image points are the markers'
    points (corners, or centres for "centres", none for "saddles") followed by the
    bleed-free extra points (close-up card saddles)."""
    K, dist = cam.K, cam.dist
    if method == "saddles":
        X0 = np.zeros((0, 3))
    elif method == "centres":
        X0 = np.array([m.centre for m in markers])
    else:
        X0 = np.vstack([m.corners(0.0) for m in markers])
    dX = np.vstack([m.corners(1.0) for m in markers]) - X0 if method in ("bleed", "corners") else np.zeros_like(X0)
    if extra_X is not None and len(extra_X):
        X0 = np.vstack([X0, extra_X])
        dX = np.vstack([dX, np.zeros_like(extra_X)])
    fit_b = method == "bleed"

    def fun(p):
        b = p[6] if fit_b else 0.0
        X = X0 + b * dX
        proj, jac = cv2.projectPoints(X, p[:3], p[3:6], K, dist)
        r = (proj.reshape(-1, 2) - img_pts).ravel()
        J = jac[:, :6]
        if fit_b:
            eps = 1e-3
            proj2 = cv2.projectPoints(X + eps * dX, p[:3], p[3:6], K, dist)[0]
            J = np.c_[J, (proj2.reshape(-1) - proj.reshape(-1)) / eps]
        return r, J
    return fun


def detect_saddles(lin: np.ndarray, dets: list[Detection], target: Target, cam: Camera):
    """Inner chessboard corners of the close-up card, ChArUco-style.

    Each saddle's position is predicted from the local homography of the (one or two)
    detected markers in the white squares touching it, then refined with cornerSubPix.
    An X-corner is symmetric, so blur and uniform print bleed do not move it: these are
    the card's most precise points. A refined point is kept only if it stayed close to
    the prediction and the four quadrants around it show the expected black/white
    diagonal. Returns (saddle indices, pixel positions)."""
    if not len(target.saddles):
        return np.zeros(0, int), np.zeros((0, 2))
    cdets = {}
    for d in dets:
        m = target.markers.get(d.id)
        if m is not None and m.body == "closeup_card" and d.id not in cdets:
            cdets[d.id] = d
    if not cdets:
        return np.zeros(0, int), np.zeros((0, 2))
    Hs = {}
    for i, d in cdets.items():
        src = target.markers[i].corners(0.0)[:, :2]
        Hm, _ = cv2.findHomography(src, undistort_norm(d.corners, cam), 0)
        if Hm is not None:
            Hs[i] = Hm
    h_img, w_img = lin.shape
    out_i, out_uv = [], []
    mg = target.board_margin
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 0.002)

    def to_px(Hm, xy):
        v = np.c_[xy, np.ones(len(xy))] @ Hm.T
        return distort_norm(v[:, :2] / v[:, 2:], cam)

    for k, (q, adj) in enumerate(zip(target.saddles, target.saddle_adj)):
        hs = [Hs[a] for a in adj if a in Hs]
        if not hs:
            continue
        probe = q[:2] + np.array([[0, 0], [1, 0], [0, 1]], float)
        pts = np.mean([to_px(Hm, probe) for Hm in hs], 0)
        if not np.all(np.isfinite(pts)):
            continue
        ppmm = min(np.linalg.norm(pts[1] - pts[0]), np.linalg.norm(pts[2] - pts[0]))
        margin_px = mg * ppmm
        win = int(np.clip(0.5 * margin_px, 2, 30))
        u, v = pts[0]
        if not (win + 3 < u < w_img - win - 3 and win + 3 < v < h_img - win - 3):
            continue
        c = np.array([[pts[0]]], np.float32)
        try:
            cv2.cornerSubPix(lin, c, (win, win), (-1, -1), crit)
        except cv2.error:
            continue
        c = c.reshape(2).astype(np.float64)
        if np.linalg.norm(c - pts[0]) > 0.35 * margin_px:
            continue
        a = 0.5 * mg
        quad = np.array([[a, a], [-a, -a], [a, -a], [-a, a]])
        qp = np.mean([to_px(Hm, q[:2] + quad) for Hm in hs], 0) + (c - pts[0])
        vals = cv2.remap(lin, qp[:, 0].astype(np.float32).reshape(1, -1), qp[:, 1].astype(np.float32).reshape(1, -1),
                         cv2.INTER_LINEAR).ravel()
        diag_pp, diag_pm = vals[:2].mean(), vals[2:].mean()
        dark_minus_light = (diag_pp - diag_pm) if target.saddle_black[k] > 0 else (diag_pm - diag_pp)
        if -dark_minus_light < 0.04 or max(np.ptp(vals[:2]), np.ptp(vals[2:])) > 0.5 * abs(dark_minus_light):
            continue
        out_i.append(k)
        out_uv.append(c)
    return np.array(out_i, int), np.array(out_uv).reshape(-1, 2)


def solve_pose(dets: list[Detection], target: Target, cam: Camera, body: str = "plate",
               method: str = "bleed", min_markers: int = 4, saddles=None) -> Pose:
    """Pose of one body from its markers (and, for the close-up card, its saddles).

    Initial pose: RANSAC homography on marker centres (drops misreads), then IPPE on the
    corners. Final pose: Levenberg-Marquardt on pixel reprojection error with the lens
    model, optionally with a print-bleed term; outlying markers/saddles are dropped."""
    if method not in POSE_METHODS:
        raise FBError(f"unknown pose method {method!r}")
    obs = [d for d in dets if d.id in target.markers and target.markers[d.id].body == body]
    if len({d.id for d in obs}) < min_markers:
        raise FBError(f"only {len({d.id for d in obs})} {body} markers detected (need {min_markers}); "
                      "keep at least 12 codes in view, sharp and without glare")
    axes = target.plane_axes(body)                       # in-plane coordinates of the body face
    norm = np.array([undistort_norm(d.corners, cam) for d in obs])
    cen = diag_centres(norm)
    plane2d = np.array([target.markers[d.id].centre[axes] for d in obs])
    keep = np.ones(len(obs), bool)
    rejected: dict = {}
    if len(obs) >= 5:
        Hm, inl = cv2.findHomography(plane2d, cen, cv2.RANSAC, 8.0 / cam.f, maxIters=3000, confidence=0.9995)
        if Hm is not None:
            keep = inl.ravel().astype(bool)
            for d, k in zip(obs, keep):
                if not k:
                    rejected[d.id] = "inconsistent with the other markers (RANSAC)"
    by_id: dict[int, int] = {}
    for k, d in enumerate(obs):
        if keep[k]:
            if d.id in by_id:
                keep[k] = False
                rejected[d.id] = "duplicate id"
            else:
                by_id[d.id] = k
    idx = [k for k in range(len(obs)) if keep[k]]
    if len(idx) < min_markers:
        raise FBError(f"only {len(idx)} consistent {body} markers (need {min_markers})")
    s_idx, s_uv = (saddles if saddles is not None else (np.zeros(0, int), np.zeros((0, 2))))
    s_keep = list(range(len(s_idx)))
    if method == "saddles" and len(s_idx) < 6:
        method = "bleed"                                  # too few saddles: fall back to the markers
    per = {"centres": 1, "saddles": 0}.get(method, 4)

    def solve(idx, s_keep, rvec=None, tvec=None):
        markers = [target.markers[obs[k].id] for k in idx]
        if rvec is None:
            obj = np.vstack([m.corners(0.0) for m in markers])
            n, rvs, tvs, errs = cv2.solvePnPGeneric(obj, norm[idx].reshape(-1, 2), np.eye(3), None,
                                                    flags=cv2.SOLVEPNP_IPPE)
            if n == 0:
                raise FBError(f"{body} pose could not be solved")
            best = int(np.argmin(np.asarray(errs).ravel()))
            rvec, tvec = rvs[best].ravel(), tvs[best].ravel()
        if method == "centres":
            img = distort_norm(cen[idx], cam)
        elif method == "saddles":
            img = np.zeros((0, 2))
        else:
            img = np.vstack([obs[k].corners for k in idx])
        eX = target.saddles[s_idx[s_keep]] if len(s_keep) else None
        if len(s_keep):
            img = np.vstack([img, s_uv[s_keep]])
        fun = _pose_problem(markers, img, cam, method, eX)
        p0 = np.r_[rvec, tvec, 0.0] if method == "bleed" else np.r_[rvec, tvec]
        return _lm(fun, p0)

    def split(r):
        nm = len(idx) * per
        rm, rs = r[:2 * nm], r[2 * nm:]
        em = np.sqrt((rm.reshape(-1, max(per, 1), 2) ** 2).sum(-1).mean(-1)) if per else np.zeros(0)
        es = np.hypot(rs[0::2], rs[1::2])
        return em, es

    p, r, J = solve(idx, s_keep)
    for _ in range(8):        # drop the worst outlier (marker or saddle), then re-solve
        em, es = split(r)
        allv = np.r_[em, es]
        thr = max(2.0, 5.0 * float(np.median(allv)))
        worst = int(np.argmax(allv))
        if allv[worst] <= thr:
            break
        if worst < len(em):
            if len(idx) <= min_markers:
                break
            rejected[obs[idx[worst]].id] = f"reprojection error {em[worst]:.2f} px"
            idx.pop(worst)
        else:
            k = worst - len(em)
            rejected[f"saddle{int(s_idx[s_keep[k]])}"] = f"reprojection error {es[k]:.2f} px"
            s_keep.pop(k)
        p, r, J = solve(idx, s_keep, p[:3], p[3:6])
    em, es = split(r)
    dof = max(1, r.size - p.size)
    s2 = float(r @ r) / dof
    try:
        cov = s2 * np.linalg.inv(J.T @ J)
    except np.linalg.LinAlgError:
        cov = np.full((p.size, p.size), np.nan)

    def centre_of(q):
        return -rodrigues(q[:3]).T @ q[3:6]
    Jc = np.zeros((3, p.size))
    for k in range(6):
        dq = np.zeros(p.size)
        dq[k] = 1e-6
        Jc[:, k] = (centre_of(p + dq) - centre_of(p - dq)) / 2e-6
    sig = np.sqrt(np.clip(np.diag(Jc @ cov @ Jc.T), 0, None))
    pose = Pose(body, rodrigues(p[:3]), p[3:6].copy(), sorted(obs[k].id for k in idx), rejected,
                float(np.sqrt((r ** 2).sum() / max(1, r.size / 2))),
                {obs[k].id: float(e) for k, e in zip(idx, em)} if per else {},
                float(p[6]) if method == "bleed" else 0.0, method, sig, int(r.size // 2))
    pose.saddles_used = [int(s_idx[k]) for k in s_keep]
    pose.saddle_rms_px = float(np.sqrt(np.mean(es ** 2))) if len(es) else None
    return pose


@dataclass
class PhotoPose:
    photo: Photo
    cam: Camera
    dets: list
    plate: Pose | None
    panel: Pose | None
    panel_in_T: tuple | None        # (R, t): X_T = R @ X_P + t
    warnings: list
    panel_face_y: float = 178.0     # nominal face position in P
    card: Pose | None = None        # close-up card pose (its frame K)
    card_in_T: dict | None = None   # 2D offset of the close-up card in the window

    @property
    def main(self) -> Pose:
        """Pose for work in T: the frame's when 12+ of its codes were used (or nothing better
        is seen); else the close-up card's (K taken as T, +/-0.3 mm); else the panel's."""
        if self.plate is not None and (len(self.plate.used) >= 12 or self.card is None
                                       or self.card.n_points <= self.plate.n_points):
            return self.plate
        for p in (self.card, self.plate, self.panel):
            if p is not None:
                return p
        raise FBError("no pose")

    def summary(self) -> dict:
        out = {"photo": self.photo.path, "image_size_stored": list(self.photo.size),
               "exif_orientation": self.photo.orientation, "exif": self.photo.exif,
               "camera": {"source": self.cam.source, "calibrated": self.cam.calibrated,
                          "K": self.cam.K.tolist(), "dist": self.cam.dist.tolist()},
               "markers_detected": sorted(d.id for d in self.dets),
               "frame_used_for_T": self.main.body,
               "plate": self.plate.summary() if self.plate else None,
               "panel": self.panel.summary() if self.panel else None,
               "closeup_card": self.card.summary() if self.card else None}
        if self.card is not None:
            out["closeup_card"]["saddles_used"] = len(self.card.saddles_used)
            out["closeup_card"]["saddle_rms_px"] = self.card.saddle_rms_px
        if self.card_in_T is not None:
            out["closeup_card_in_T"] = self.card_in_T
        if self.panel_in_T is not None:
            R, t = self.panel_in_T
            ypr = np.degrees([math.atan2(R[1, 0], R[0, 0]), math.asin(np.clip(R[2, 1], -1, 1)),
                              math.atan2(-R[2, 0], R[2, 2])])
            out["panel_in_T"] = {"x_offset_mm": round(float(t[0]), 3),
                                 "face_y_mm": round(float((R @ np.array([0, self.panel_face_y, 0]) + t)[1]), 3),
                                 "z_offset_mm": round(float(t[2]), 3),
                                 "yaw_deg": round(float(ypr[0]), 3), "lean_deg": round(float(ypr[1]), 3),
                                 "roll_deg": round(float(ypr[2]), 3), "R": R.tolist(), "t": t.tolist()}
        out["warnings"] = self.warnings
        return out


def card_offset_in_T(plate: Pose, cam: Camera, target: Target, s_idx, s_uv, dets) -> dict | None:
    """Where the close-up card sits in the window: its saddles and marker centres are
    back-projected onto z = 0 with the frame's pose and a 2D rigid fit (Kabsch) maps the
    card frame K onto T."""
    K_pts, uv = [], []
    if len(s_idx):
        K_pts.append(target.saddles[s_idx][:, :2])
        uv.append(s_uv)
    cd = [d for d in dets if d.id in target.markers and target.markers[d.id].body == "closeup_card"]
    if cd:
        nrm = np.array([undistort_norm(d.corners, cam) for d in cd])
        K_pts.append(np.array([target.markers[d.id].centre[:2] for d in cd]))
        uv.append(distort_norm(diag_centres(nrm), cam))
    if not K_pts:
        return None
    A = np.vstack(K_pts)
    if len(A) < 3:
        return None
    B = backproject_plane(np.vstack(uv), plate.R, plate.t, cam, (0, 0, 1), 0.0)[:, :2]
    ma, mb = A.mean(0), B.mean(0)
    U, _, Vt = np.linalg.svd((A - ma).T @ (B - mb))
    Rm = (U @ Vt).T
    if np.linalg.det(Rm) < 0:
        Vt[-1] *= -1
        Rm = (U @ Vt).T
    tv = mb - Rm @ ma
    res = B - (A @ Rm.T + tv)
    c = target.board_centre[:2]
    dc = Rm @ c + tv - c
    return {"dx_mm": round(float(dc[0]), 4), "dy_mm": round(float(dc[1]), 4),
            "rotation_deg": round(math.degrees(math.atan2(Rm[1, 0], Rm[0, 0])), 4),
            "fit_rms_mm": round(float(np.sqrt((res ** 2).sum(1).mean())), 4), "points": int(len(A)),
            "R2": Rm.tolist(), "t2": tv.tolist()}


def solve_photo(photo: Photo, cam: Camera, target: Target, method="bleed", min_markers=4,
                warnings: list | None = None, need_plate=True, card_method="bleed") -> PhotoPose:
    warnings = [] if warnings is None else warnings
    gray = photo.gray
    dets = detect_markers(gray, cam, dictionary=target.dictionary)
    count = lambda b: len({d.id for d in dets if d.id in target.markers and target.markers[d.id].body == b})
    n_plate, n_panel, n_card = count("plate"), count("panel"), count("closeup_card")
    plate = panel = card = None
    if n_plate >= min_markers:
        plate = solve_pose(dets, target, cam, "plate", method, min_markers)
        if len(plate.used) < 12:
            warn(warnings, f"only {len(plate.used)} plate markers used; 12 or more give a steadier pose")
    if n_panel >= 4:
        try:
            panel = solve_pose(dets, target, cam, "panel", method, 4)
        except FBError as e:
            warn(warnings, f"panel pose failed: {e}")
    s_idx, s_uv = np.zeros(0, int), np.zeros((0, 2))
    if n_card >= 1:
        s_idx, s_uv = detect_saddles(_SRGB_LUT[gray], dets, target, cam)
    if n_card >= 4:
        try:
            card = solve_pose(dets, target, cam, "closeup_card", card_method, 4, (s_idx, s_uv))
        except FBError as e:
            warn(warnings, f"close-up card pose failed: {e}")
    if plate is None and card is None and (need_plate or panel is None):
        if panel is None:
            raise FBError(f"only {n_plate} frame, {n_card} close-up card and {n_panel} panel markers detected "
                          f"(need {min_markers} of the frame's or the close-up card's, or 4 of the panel's)")
    panel_T = None
    if plate is not None and panel is not None:
        panel_T = (plate.R.T @ panel.R, plate.R.T @ (panel.t - plate.t))
    card_T = None
    if plate is not None and n_card:
        card_T = card_offset_in_T(plate, cam, target, s_idx, s_uv, dets)
    if card is not None and (plate is None or (len(plate.used) < 12 and card.n_points > plate.n_points)):
        warn(warnings, "close-up: coordinates are in the close-up card's frame (T if the card is centred in the "
                       "window; it has about +/-0.3 mm play)")
    elif plate is None and panel is not None:
        warn(warnings, "no plate markers: coordinates are in the panel's frame, taken as T with the panel centred "
                       "on the plate. Heights and y are fine; x is relative to the panel, not the plate.")
    pids = target.ids("panel")
    face_y = float(np.mean([target.markers[i].centre[1] for i in pids])) if pids else 0.0
    return PhotoPose(photo, cam, dets, plate, panel, panel_T, warnings, face_y, card, card_T)


# =========================================================================================
# Rectification
# =========================================================================================

def plane_maps(R, t, cam: Camera, origin, ex, ey, ppmm: float, w_px: int, h_px: int):
    """Pixel maps for an orthographic image of a plane. Output pixel (i, j) has its centre
    at origin + ex (j + .5)/ppmm - ey (i + .5)/ppmm (origin = image's top-left corner)."""
    origin, ex, ey = (np.asarray(v, float) for v in (origin, ex, ey))
    mapx = np.empty((h_px, w_px), np.float32)
    mapy = np.empty((h_px, w_px), np.float32)
    j = (np.arange(w_px) + 0.5) / ppmm
    step = max(1, 2_000_000 // max(1, w_px))
    for r0 in range(0, h_px, step):
        i = (np.arange(r0, min(h_px, r0 + step)) + 0.5) / ppmm
        X = origin + j[None, :, None] * ex - i[:, None, None] * ey
        uv = project(X.reshape(-1, 3), R, t, cam).reshape(len(i), w_px, 2)
        uv[~np.isfinite(uv)] = -1e6
        mapx[r0:r0 + len(i)] = uv[..., 0]
        mapy[r0:r0 + len(i)] = uv[..., 1]
    return mapx, mapy


def rectify_plane(img, R, t, cam, origin, ex, ey, ppmm, w_px, h_px):
    mapx, mapy = plane_maps(R, t, cam, origin, ex, ey, ppmm, w_px, h_px)
    # pre-blur when the output is much coarser than the photo, to avoid aliasing
    cx, cy = mapx[h_px // 2, w_px // 2], mapy[h_px // 2, w_px // 2]
    c2x, c2y = mapx[h_px // 2, min(w_px - 1, w_px // 2 + 1)], mapy[h_px // 2, min(w_px - 1, w_px // 2 + 1)]
    ratio = math.hypot(c2x - cx, c2y - cy)
    src = img
    if np.isfinite(ratio) and ratio > 1.5:
        src = cv2.GaussianBlur(img, (0, 0), 0.42 * ratio)
    return cv2.remap(src, mapx, mapy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def visible_extent(pose: Pose, cam: Camera, z: float):
    """Bounding box (mm) of the plane z seen by the photo."""
    W, H = cam.size
    s = np.linspace(0, 1, 40)
    border = np.vstack([np.c_[s * (W - 1), np.zeros(40)], np.c_[np.full(40, W - 1), s * (H - 1)],
                        np.c_[(1 - s) * (W - 1), np.full(40, H - 1)], np.c_[np.zeros(40), (1 - s) * (H - 1)]])
    P = backproject_plane(border, pose.R, pose.t, cam, (0, 0, 1), z)
    P = P[np.all(np.isfinite(P), 1)]
    if not len(P):
        raise FBError("the plane is not visible in this photo")
    return P[:, 0].min(), P[:, 1].min(), P[:, 0].max(), P[:, 1].max()


def parse_crop(spec: str, target: Target, z: float, pose: Pose | None = None, cam: Camera | None = None):
    plate = (-2.0, -2.0, target.plate_w * target.scale[0] + 2, target.plate_d * target.scale[1] + 2)
    if spec == "plate":
        return plate
    if spec in ("opening", "card"):
        x0, y0, x1, y1 = target.opening
        return (x0 - 1, y0 - 1, x1 + 1, y1 + 1)
    if spec == "auto":
        if pose is None:
            raise FBError("--crop auto needs a pose")
        v = visible_extent(pose, cam, z)
        b = plate
        out = (max(v[0], b[0]), max(v[1], b[1]), min(v[2], b[2]), min(v[3], b[3]))
        if out[2] <= out[0] or out[3] <= out[1]:
            raise FBError("the visible part of the plane lies outside the plate")
        return tuple(math.floor(a) if k < 2 else math.ceil(a) for k, a in enumerate(out))
    try:
        v = [float(s) for s in spec.split(",")]
        assert len(v) == 4 and v[2] > v[0] and v[3] > v[1]
        return tuple(v)
    except (ValueError, AssertionError) as e:
        raise FBError(f"--crop must be plate, opening, auto or x0,y0,x1,y1 in mm, not {spec!r}") from e


def save_png(path: Path, bgr: np.ndarray, ppmm: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    kw = {"dpi": (ppmm * 25.4, ppmm * 25.4)} if ppmm else {}
    im.save(path, **kw)


def put_text(img, text, org, scale=0.6, colour=(255, 255, 255), thick=1):
    org = (int(org[0]), int(org[1]))
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, colour, thick, cv2.LINE_AA)


def annotate_rectified(img, x0, y_top, ppmm, xlabel="x", ylabel="y", title=""):
    """mm grid (10 mm, labelled every 50), origin axes and a 50 mm scale bar."""
    out = img.copy()
    h, w = out.shape[:2]
    over = out.copy()
    to_u = lambda x: (x - x0) * ppmm
    to_v = lambda y: (y_top - y) * ppmm
    xs = np.arange(math.ceil(x0 / 10) * 10, x0 + w / ppmm, 10)
    ys = np.arange(math.ceil((y_top - h / ppmm) / 10) * 10, y_top, 10)
    for x in xs:
        cv2.line(over, (int(round(to_u(x))), 0), (int(round(to_u(x))), h - 1),
                 (255, 255, 255) if abs(x % 50) < 1e-6 else (200, 200, 200), 1)
    for y in ys:
        cv2.line(over, (0, int(round(to_v(y)))), (w - 1, int(round(to_v(y)))),
                 (255, 255, 255) if abs(y % 50) < 1e-6 else (200, 200, 200), 1)
    cv2.addWeighted(over, 0.35, out, 0.65, 0, out)
    fs = max(0.4, min(1.2, w / 2000))
    for x in xs:
        if abs(x % 50) < 1e-6:
            put_text(out, f"{xlabel}={x:g}", (to_u(x) + 3, h - 8), fs)
    for y in ys:
        if abs(y % 50) < 1e-6:
            put_text(out, f"{ylabel}={y:g}", (4, to_v(y) - 4), fs)
    if x0 <= 0 <= x0 + w / ppmm and y_top - h / ppmm <= 0 <= y_top:
        o = (int(round(to_u(0))), int(round(to_v(0))))
        cv2.arrowedLine(out, o, (o[0] + int(20 * ppmm), o[1]), (0, 0, 255), 2, tipLength=0.15)
        cv2.arrowedLine(out, o, (o[0], o[1] - int(20 * ppmm)), (0, 255, 0), 2, tipLength=0.15)
    bar = int(round(50 * ppmm))
    y = int(h - 30 * fs - 10)
    cv2.rectangle(out, (20, y - 6), (20 + bar, y + 6), (0, 0, 0), -1)
    cv2.rectangle(out, (20, y - 4), (20 + bar // 2, y + 4), (255, 255, 255), -1)
    put_text(out, "50 mm", (24 + bar, y + 6), fs)
    if title:
        put_text(out, title, (10, int(30 * fs) + 4), fs)
    return out


# =========================================================================================
# Segmentation and outline measurement
# =========================================================================================

def srgb_to_linear(img_u8: np.ndarray) -> np.ndarray:
    x = img_u8.astype(np.float32) / 255.0
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4).astype(np.float32)


def linear_to_srgb_u8(lin: np.ndarray) -> np.ndarray:
    y = np.clip(lin, 0, 1)
    s = np.where(y <= 0.0031308, 12.92 * y, 1.055 * np.power(y, 1 / 2.4) - 0.055)
    return np.clip(s * 255 + 0.5, 0, 255).astype(np.uint8)


def rect_polygon(x0, y0, x1, y1, z, n=60) -> np.ndarray:
    """Dense rectangle outline so that its projection follows lens distortion."""
    s = np.linspace(0, 1, n, endpoint=False)
    pts = np.vstack([np.c_[x0 + (x1 - x0) * s, np.full(n, y0)], np.c_[np.full(n, x1), y0 + (y1 - y0) * s],
                     np.c_[x1 - (x1 - x0) * s, np.full(n, y1)], np.c_[np.full(n, x0), y1 - (y1 - y0) * s]])
    return np.c_[pts, np.full(len(pts), z)]


def colour_distance(lab: np.ndarray, ref: np.ndarray) -> tuple[np.ndarray, str]:
    """Distance from the card colour, built so shadows and uneven light count as card.

    On a coloured card (orange, ice blue) a shadow scales linear RGB; in CIELAB that
    scales L+16, a and b by the same factor (the cube root of the light ratio), so a and b
    renormalised to the card's lightness keep the card's value in shade. Lightness only
    counts when it leaves the band a shadow or highlight could explain. On a grey/black
    (charcoal) card the hue is undefined, so the plain Lab distance (mostly lightness) is
    used: dark parts on the charcoal card cannot be separated - use the orange card."""
    L0, a0, b0 = (float(v) for v in ref)
    chroma = math.hypot(a0, b0)
    if chroma >= 12.0:
        rho = (lab[..., 0] + 16.0) / (L0 + 16.0)
        rr = 1.0 / np.maximum(rho, 0.05)
        dc = np.hypot(lab[..., 1] * rr - a0, lab[..., 2] * rr - b0)
        dl = 100.0 * np.maximum(0.0, np.maximum(0.55 - rho, rho - 1.25))
        return np.hypot(dc, dl).astype(np.float32), "chroma"
    d = np.sqrt(((lab - np.array([L0, a0, b0], np.float32)) ** 2).sum(-1))
    return d.astype(np.float32), "lightness"


def contour_normals(pts: np.ndarray, k: int = 3) -> np.ndarray:
    t = np.roll(pts, -k, 0) - np.roll(pts, k, 0)
    n = np.c_[t[:, 1], -t[:, 0]]
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)


EDGE_METHOD = "gradient"


def refine_contour(lin: np.ndarray, mask: np.ndarray, pts: np.ndarray, reach: float = 4.0,
                   method: str | None = None):
    """Move each contour point along its normal to the sub-pixel edge, in linear light
    (where optical blur mixes colours linearly). Returns points and normals (pointing
    from the object into the background).

    "gradient" (default): centroid of the colour-gradient magnitude around the peak
    nearest the pixel contour. A blurred step's gradient is symmetric about the edge
    whatever the two colours are, and a slow shading change next to the edge (a shadow's
    penumbra) only adds a small baseline, which is subtracted.
    "crossing": 50 % point between the local inside and outside colours; biased outwards
    by ~0.05 mm when a shadow gradient lies beside the edge (kept for comparison)."""
    method = method or EDGE_METHOD
    n = contour_normals(pts)
    probe = np.round(pts + 2.5 * n).astype(int)
    h, w = mask.shape
    probe[:, 0] = np.clip(probe[:, 0], 0, w - 1)
    probe[:, 1] = np.clip(probe[:, 1], 0, h - 1)
    flip = mask[probe[:, 1], probe[:, 0]] > 0
    n[flip] *= -1
    ds = 0.25
    s = np.arange(-reach, reach + 1e-9, ds)
    P = pts[:, None, :] + s[None, :, None] * n[:, None, :]
    prof = cv2.remap(lin, P[..., 0].astype(np.float32), P[..., 1].astype(np.float32), cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE)
    if method == "gradient":
        g = np.linalg.norm(np.gradient(prof, ds, axis=1), axis=-1)            # (N, K)
        g = cv2.GaussianBlur(g.astype(np.float32), (5, 1), 0.6)                 # smooth along s only
        K = len(s)
        gmax = g.max(1, keepdims=True)
        loc = np.zeros_like(g, bool)
        loc[:, 1:-1] = (g[:, 1:-1] >= g[:, :-2]) & (g[:, 1:-1] > g[:, 2:]) & (g[:, 1:-1] > 0.35 * gmax)
        score = np.where(loc, np.abs(s)[None, :], np.inf)
        k = np.argmin(score, 1)
        ok = np.isfinite(score[np.arange(len(k)), k]) & (gmax[:, 0] > 0.01)
        half = int(round(1.75 / ds))                                            # +/- 1.75 px window
        idx = np.clip(k[:, None] + np.arange(-half, half + 1)[None, :], 0, K - 1)
        gw = np.take_along_axis(g, idx, 1)
        gw = np.maximum(gw - gw.min(1, keepdims=True), 0)
        shift = (gw * s[idx]).sum(1) / np.maximum(gw.sum(1), 1e-12)
        shift = np.where(ok & (np.abs(shift) < reach - 1.0), shift, 0.0)
        return pts + shift[:, None] * n, n
    c_in = prof[:, :4].mean(1)
    c_out = prof[:, -4:].mean(1)
    e = c_out - c_in
    e2 = (e * e).sum(1)
    alpha = ((prof - c_in[:, None]) * e[:, None]).sum(-1) / np.maximum(e2, 1e-12)[:, None]
    a0, a1 = alpha[:, :-1] - 0.5, alpha[:, 1:] - 0.5
    cross = (a0 <= 0) & (a1 > 0)
    smid = 0.5 * (s[:-1] + s[1:])
    score = np.where(cross, np.abs(smid)[None, :], np.inf)
    k = np.argmin(score, 1)
    ok = np.isfinite(score[np.arange(len(k)), k]) & (np.sqrt(e2) > 0.015)
    fa0, fa1 = a0[np.arange(len(k)), k], a1[np.arange(len(k)), k]
    frac = np.where(np.abs(fa1 - fa0) > 1e-9, -fa0 / (fa1 - fa0), 0.5)
    shift = s[k] + frac * (s[1] - s[0])
    shift = np.where(ok & (np.abs(shift) < reach - 0.75), shift, 0.0)
    return pts + shift[:, None] * n, n


def _inside(poly: np.ndarray, pts: np.ndarray, tol: float) -> np.ndarray:
    c = poly.astype(np.float32).reshape(-1, 1, 2)
    return np.array([cv2.pointPolygonTest(c, (float(x), float(y)), True) >= -tol for x, y in pts])


def _strictly_inside(poly: np.ndarray, pts: np.ndarray, tol: float) -> np.ndarray:
    c = poly.astype(np.float32).reshape(-1, 1, 2)
    return np.array([cv2.pointPolygonTest(c, (float(x), float(y)), True) > tol for x, y in pts])


def polygon_area(p: np.ndarray) -> float:
    x, y = p[:, 0], p[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def fit_circle(p: np.ndarray):
    """Least-squares circle (algebraic fit, then a few Gauss-Newton steps on distances)."""
    x, y = p[:, 0], p[:, 1]
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    sol = np.linalg.lstsq(A, x * x + y * y, rcond=None)[0]
    cx, cy = sol[0], sol[1]
    r = math.sqrt(max(sol[2] + cx * cx + cy * cy, 1e-12))
    for _ in range(10):
        dx, dy = x - cx, y - cy
        d = np.hypot(dx, dy)
        res = d - r
        J = np.c_[-dx / d, -dy / d, -np.ones(len(d))]
        step = np.linalg.lstsq(J, -res, rcond=None)[0]
        cx, cy, r = cx + step[0], cy + step[1], r + step[2]
        if np.abs(step).max() < 1e-9:
            break
    res = np.hypot(x - cx, y - cy) - r
    return cx, cy, r, float(np.sqrt(np.mean(res ** 2)))


def rect_measures(p: np.ndarray) -> dict:
    """Min-area (enclosing) rectangle and an edge-fitted rectangle (median of the points
    along each side: less sensitive to edge noise, for straight-sided parts)."""
    (cx, cy), (w, h), _ = cv2.minAreaRect(p.astype(np.float32))
    box = cv2.boxPoints(((cx, cy), (w, h), _)).astype(float)
    e = [box[(i + 1) % 4] - box[i] for i in range(4)]
    long_e = max(e, key=lambda v: np.hypot(*v))
    ang = math.degrees(math.atan2(long_e[1], long_e[0]))
    ang = (ang + 90) % 180 - 90
    th = math.radians(ang)
    u = (p[:, 0] - cx) * math.cos(th) + (p[:, 1] - cy) * math.sin(th)
    v = -(p[:, 0] - cx) * math.sin(th) + (p[:, 1] - cy) * math.cos(th)
    L, Wd = max(w, h), min(w, h)
    fitted = None
    band = 0.6
    sel = lambda m: (m.sum() >= 5)
    mr = (u > L / 2 - band) & (np.abs(v) < 0.35 * Wd)
    ml = (u < -L / 2 + band) & (np.abs(v) < 0.35 * Wd)
    mt = (v > Wd / 2 - band) & (np.abs(u) < 0.35 * L)
    mb = (v < -Wd / 2 + band) & (np.abs(u) < 0.35 * L)
    if all(sel(m) for m in (mr, ml, mt, mb)):
        fitted = {"length_mm": round(float(np.median(u[mr]) - np.median(u[ml])), 3),
                  "width_mm": round(float(np.median(v[mt]) - np.median(v[mb])), 3)}
    return {"min_area_rect": {"centre_mm": [round(cx, 3), round(cy, 3)], "length_mm": round(L, 3),
                              "width_mm": round(Wd, 3), "angle_deg": round(ang, 3),
                              "corners_mm": [[round(a, 3), round(b, 3)] for a, b in box]},
            "edge_fit_rect": fitted}


def measure_photo(pp: PhotoPose, target: Target, z_top: float = 0.0, prism: bool = False, base_z: float = 0.0,
                  threshold: float | None = None, min_area: float = 4.0, min_hole: float = 0.8,
                  margin: float = 1.0) -> dict:
    """Segment objects on the card and measure their outlines in T (see README)."""
    n_close = len({d.id for d in pp.dets if d.id in target.markers and target.markers[d.id].body == "closeup_card"})
    if n_close >= 2:
        raise FBError("the close-up code card is in the window: outlines need a plain card (orange, charcoal or ice "
                      "blue). The close-up card is for posing close-ups; pick feature points and use `triangulate` "
                      "or `height`, or `rectify` the plane.")
    if pp.plate is None:
        raise FBError("measure needs the frame's codes (the card's position comes from them)")
    pose, cam, photo, warnings = pp.plate, pp.cam, pp.photo, pp.warnings
    R, t = pose.R, pose.t
    img = photo.image
    H, W = img.shape[:2]
    x0, y0, x1, y1 = target.card
    poly = project(rect_polygon(x0 + margin, y0 + margin, x1 - margin, y1 - margin, 0.0), R, t, cam)
    if not np.all(np.isfinite(poly)):
        raise FBError("the card is not in front of the camera")
    bx0, by0 = np.floor(poly.min(0)).astype(int) - 8
    bx1, by1 = np.ceil(poly.max(0)).astype(int) + 8
    bx0, by0, bx1, by1 = max(0, bx0), max(0, by0), min(W, bx1), min(H, by1)
    if bx1 - bx0 < 20 or by1 - by0 < 20:
        raise FBError("the card is outside the photo")
    roi = img[by0:by1, bx0:bx1]
    off = np.array([bx0, by0], float)
    card_mask = np.zeros(roi.shape[:2], np.uint8)
    cv2.fillPoly(card_mask, [np.round((poly - off) * 16).astype(np.int32)], 255, cv2.LINE_8, 4)
    if (poly[:, 0].min() < 0) or (poly[:, 1].min() < 0) or (poly[:, 0].max() > W - 1) or (poly[:, 1].max() > H - 1):
        warn(warnings, "part of the card is outside the photo")
    lab = cv2.cvtColor(roi.astype(np.float32) / 255.0, cv2.COLOR_BGR2Lab)
    # card colour: median of a strip 2-7 mm inside the card edge, then again without outliers
    ring = np.zeros_like(card_mask)
    outer = project(rect_polygon(x0 + 2, y0 + 2, x1 - 2, y1 - 2, 0.0), R, t, cam) - off
    inner = project(rect_polygon(x0 + 7, y0 + 7, x1 - 7, y1 - 7, 0.0), R, t, cam) - off
    cv2.fillPoly(ring, [np.round(outer * 16).astype(np.int32)], 255, cv2.LINE_8, 4)
    cv2.fillPoly(ring, [np.round(inner * 16).astype(np.int32)], 0, cv2.LINE_8, 4)
    samples = lab[ring > 0]
    ref = np.median(samples, 0)
    d_s, _ = colour_distance(samples[None], ref)
    d_s = d_s.ravel()
    good = d_s < max(8.0, 3 * float(np.median(d_s)) + 4)
    frac_card = float(good.mean())
    ref = np.median(samples[good], 0)
    if frac_card < 0.5:
        warn(warnings, f"only {100 * frac_card:.0f}% of the card's border strip looks like card: objects near the "
                       "card edge may have spoiled the card colour estimate")
    d, mode = colour_distance(lab, ref)
    d_ring = d[ring > 0]
    med = float(np.median(d_ring))
    mad = float(np.median(np.abs(d_ring - med))) * 1.4826
    chroma = math.hypot(float(ref[1]), float(ref[2]))
    tau_noise = med + 6 * mad + 2.0
    tau = threshold if threshold else max(tau_noise, 0.35 * chroma if mode == "chroma" else 12.0)
    fg = ((d > tau) & (card_mask > 0)).astype(np.uint8) * 255
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, ker)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, ker, iterations=2)
    fg &= card_mask
    contours, hier = cv2.findContours(fg, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    lin = srgb_to_linear(roi)
    edge_zone = cv2.erode(card_mask, ker, iterations=3)
    C = pose.C
    top_n = (np.array([0, 0, 1.0]), z_top)
    base_n = (np.array([0, 0, 1.0]), base_z)

    def to_T(pts_img, plane):
        return backproject_plane(pts_img, R, t, cam, plane[0], plane[1])

    raw = []
    hier = hier[0] if hier is not None else np.zeros((0, 4), int)
    for i, c in enumerate(contours):
        if hier[i][3] != -1 or len(c) < 8:
            continue
        holes = [contours[j] for j in range(len(contours)) if hier[j][3] == i and len(contours[j]) >= 8]
        raw.append((c, holes))

    objects = []
    for c, holes in raw:
        rings = [c] + holes
        pix, nrm = [], []
        for ring_c in rings:
            p = ring_c.reshape(-1, 2).astype(np.float64)
            q, n = refine_contour(lin, fg, p)
            pix.append(q + off)
            nrm.append(n)
        touches = bool(np.any(edge_zone[c[:, 0, 1], c[:, 0, 0]] == 0))
        if prism:
            # Vertical-walled object of height (z_top - base_z) standing on the base plane.
            # A silhouette edge whose material->background normal points away from the
            # camera's foot is the top edge (far side); one pointing towards it is the bottom
            # edge (near side, where the wall is visible). Back-project each onto its plane,
            # then drop points that fall outside either plane's silhouette: those are images
            # of vertical edges ("spurs"), which belong to no single plane.
            P0s = [to_T(q, base_n) for q in pix]
            Pts = [to_T(q, top_n) for q in pix]
            chosen = []
            for q, n, P0, Pt in zip(pix, nrm, P0s, Pts):
                Pn = to_T(q + n, base_n)
                nT = Pn[:, :2] - P0[:, :2]
                use_top = (nT * (P0[:, :2] - C[:2])).sum(1) > 0
                chosen.append(np.where(use_top[:, None], Pt, P0))

            def region(polys, pts, tol=0.05):
                ok = _inside(polys[0][:, :2], pts, tol)
                for hp in polys[1:]:
                    ok &= ~_strictly_inside(hp[:, :2], pts, tol)
                return ok
            final = []
            for ch in chosen:
                keep = region(P0s, ch[:, :2]) & region(Pts, ch[:, :2])
                final.append(ch[keep])
            plane_desc = (f"prism footprint between z = {base_z:g} and z = {z_top:g} mm: far-side edges measured on "
                          f"z = {z_top:g}, near-side edges on z = {base_z:g}")
        else:
            final = [to_T(q, top_n) for q in pix]
            plane_desc = f"z = {z_top:g} mm (whole outline back-projected onto this plane)"
        outer_T = final[0][:, :2]
        if len(outer_T) < 8 or not np.all(np.isfinite(outer_T)):
            continue
        area = polygon_area(outer_T)
        if area < min_area:
            continue
        hole_out = []
        for hp in final[1:]:
            hp = hp[:, :2]
            if len(hp) < 8 or polygon_area(hp) < min_hole:
                continue
            cx, cy, r, rms = fit_circle(hp)
            ell = cv2.fitEllipse(hp.astype(np.float32)) if len(hp) >= 5 else None
            ha = polygon_area(hp)
            hole_out.append({"centre_mm": [round(cx, 3), round(cy, 3)], "diameter_mm": round(2 * r, 3),
                             "roundness_rms_mm": round(rms, 3), "area_mm2": round(ha, 3),
                             "area_equiv_diameter_mm": round(2 * math.sqrt(ha / math.pi), 3),
                             "ellipse_axes_mm": [round(float(a), 3) for a in sorted(ell[1], reverse=True)] if ell else None,
                             "outline_mm": np.round(hp, 3).tolist()})
            area -= ha
        bb = outer_T.min(0), outer_T.max(0)
        obj = {"area_mm2": round(area, 2), "bbox_mm": {"x": [round(bb[0][0], 3), round(bb[1][0], 3)],
                                                        "y": [round(bb[0][1], 3), round(bb[1][1], 3)],
                                                        "size": [round(bb[1][0] - bb[0][0], 3), round(bb[1][1] - bb[0][1], 3)]},
               **rect_measures(outer_T), "holes": hole_out, "touches_card_edge": touches,
               "outline_plane": plane_desc, "outline_mm": np.round(outer_T, 3).tolist(),
               "_pix": pix, "_final": final}
        if touches:
            obj["note"] = "touches the card edge: the outline is clipped there"
        objects.append(obj)
    objects.sort(key=lambda o: -o["area_mm2"])
    for k, o in enumerate(objects):
        o["label"] = chr(ord("A") + k) if k < 26 else f"O{k}"
    return {"card": {"lab": [round(float(v), 2) for v in ref], "mode": mode, "threshold": round(float(tau), 2),
                     "border_fraction_card_like": round(frac_card, 3)},
            "plane": plane_desc if objects else (f"z = {z_top:g}" if not prism else f"prism {base_z:g}..{z_top:g}"),
            "objects": objects}


def draw_measure_overlays(pp: PhotoPose, target: Target, res: dict, z_top: float, prism: bool, base_z: float,
                          max_side: int = 2400):
    """Camera-view overlay (what was segmented) and a rectified top view (what was measured)."""
    pose, cam, photo = pp.plate, pp.cam, pp.photo
    img = photo.image
    s = min(1.0, max_side / max(img.shape[:2]))
    view = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img.copy()
    sc = lambda p: np.round((np.asarray(p) + 0.5) * s - 0.5).astype(np.int32)
    x0, y0, x1, y1 = target.card
    card = project(rect_polygon(x0, y0, x1, y1, 0), pose.R, pose.t, cam)
    cv2.polylines(view, [sc(card)], True, (255, 160, 0), 1, cv2.LINE_AA)
    for d in pp.dets:
        col = (0, 200, 0) if d.id in pose.used else (0, 0, 255)
        cv2.polylines(view, [sc(d.corners)], True, col, 1, cv2.LINE_AA)
    for o in res["objects"]:
        for q in o["_pix"]:
            cv2.polylines(view, [sc(q)], True, (0, 230, 255), 1, cv2.LINE_AA)
        for k, P in enumerate(o["_final"]):
            uv = project(P, pose.R, pose.t, cam)
            uv = uv[np.all(np.isfinite(uv), 1)]
            if len(uv):
                cv2.polylines(view, [sc(uv)], True, (0, 255, 0) if k == 0 else (255, 255, 0), 1, cv2.LINE_AA)
    view = photo.upright(view)
    # text after rotation, so it reads upright
    fs = max(0.5, view.shape[1] / 2400)
    for o in res["objects"]:
        cen = np.mean(o["_final"][0], 0)
        uv = project(cen[None], pose.R, pose.t, cam)
        if np.all(np.isfinite(uv)):
            up = photo.to_upright((uv + 0.5) * s - 0.5)[0]
            r = o["edge_fit_rect"] or o["min_area_rect"]
            put_text(view, f"{o['label']} {r['length_mm']:.2f} x {r['width_mm']:.2f}", up, fs, (0, 255, 0), 1)
    put_text(view, "yellow: segmented edge; green: measured outline reprojected; blue: card", (10, 30 * fs), fs)

    # rectified top view of the outline plane
    ppmm = max(4.0, min(12.0, 1800.0 / (target.opening[3] - target.opening[1] + 10)))
    ox0, oy0, ox1, oy1 = target.opening
    ox0, oy0, ox1, oy1 = ox0 - 5, oy0 - 5, ox1 + 5, oy1 + 5
    wpx, hpx = int(round((ox1 - ox0) * ppmm)), int(round((oy1 - oy0) * ppmm))
    top = rectify_plane(img, pose.R, pose.t, cam, (ox0, oy1, z_top), (1, 0, 0), (0, 1, 0), ppmm, wpx, hpx)
    plane = f"prism footprint z={base_z:g}..{z_top:g}" if prism else f"z={z_top:g}"
    top = annotate_rectified(top, ox0, oy1, ppmm, title=f"rectified at z={z_top:g} mm; outlines on {plane}; "
                                                       f"estimates until checked against a caliper")
    to_px = lambda P: np.round(np.c_[(P[:, 0] - ox0) * ppmm - 0.5, (oy1 - P[:, 1]) * ppmm - 0.5] * 16).astype(np.int32)
    fs2 = max(0.45, wpx / 2400)
    for o in res["objects"]:
        cv2.polylines(top, [to_px(np.asarray(o["outline_mm"]))], True, (0, 255, 0), 1, cv2.LINE_AA, 4)
        box = np.asarray(o["min_area_rect"]["corners_mm"])
        cv2.polylines(top, [to_px(box)], True, (255, 0, 255), 1, cv2.LINE_AA, 4)
        for h in o["holes"]:
            c = np.asarray(h["centre_mm"])[None]
            cp = to_px(c)[0] / 16
            cv2.circle(top, (int(cp[0] * 16), int(cp[1] * 16)), int(h["diameter_mm"] / 2 * ppmm * 16),
                       (255, 255, 0), 1, cv2.LINE_AA, 4)
            put_text(top, f"d{h['diameter_mm']:.2f}", cp + [h["diameter_mm"] / 2 * ppmm + 3, 0], fs2, (255, 255, 0))
        r = o["edge_fit_rect"] or o["min_area_rect"]
        cen = np.asarray(o["min_area_rect"]["centre_mm"])[None]
        put_text(top, f"{o['label']}: {r['length_mm']:.2f} x {r['width_mm']:.2f} mm", to_px(cen)[0] / 16 + [-60, 0],
                 fs2, (0, 255, 0))
    return view, top


# =========================================================================================
# Triangulation and single-view height
# =========================================================================================

def triangulate_point(obs: list[tuple[np.ndarray, np.ndarray, Camera, np.ndarray]]):
    """obs: [(R, t, cam, uv)]. Linear (DLT) estimate on undistorted coordinates, then
    Levenberg-Marquardt on pixel reprojection error. Returns X, per-view residual (px)
    and the largest distance between a view's ray and X (mm)."""
    A = []
    for R, t, cam, uv in obs:
        x, y = undistort_norm(uv[None], cam)[0]
        P = np.c_[R, t]
        A += [x * P[2] - P[0], y * P[2] - P[1]]
    X = np.linalg.svd(np.array(A))[2][-1]
    X = X[:3] / X[3]

    def fun(Xp):
        r = np.concatenate([project(Xp[None], R, t, cam)[0] - uv for R, t, cam, uv in obs])
        J = np.zeros((len(r), 3))
        for k in range(3):
            dX = np.zeros(3)
            dX[k] = 1e-5
            rp = np.concatenate([project((Xp + dX)[None], R, t, cam)[0] - uv for R, t, cam, uv in obs])
            J[:, k] = (rp - r) / 1e-5
        return r, J
    X, r, _ = _lm(fun, X)
    res = np.hypot(r[0::2], r[1::2])
    miss = []
    for R, t, cam, uv in obs:
        C, d = rays(uv[None], R, t, cam)
        d = d[0] / np.linalg.norm(d[0])
        v = X - C
        miss.append(float(np.linalg.norm(v - (v @ d) * d)))
    return X, res, miss


def height_from_pair(R, t, cam, uv_base, uv_top, base_z=0.0):
    """Base pixel on the plane z = base_z; top pixel somewhere on the vertical line above
    it. Returns base point, top point (closest point on the vertical to the top pixel's
    ray), height and the ray's miss distance from that vertical (mm)."""
    B = backproject_plane(np.asarray(uv_base, float)[None], R, t, cam, (0, 0, 1), base_z)[0]
    C, d = rays(np.asarray(uv_top, float)[None], R, t, cam)
    d = d[0]
    e = np.array([0, 0, 1.0])
    # closest points between line B + h e and ray C + s d
    w0 = B - C
    a, b, c = e @ e, e @ d, d @ d
    dd, ee = e @ w0, d @ w0
    den = a * c - b * b
    if abs(den) < 1e-12:
        raise FBError("the top pixel's ray is parallel to the vertical (camera straight above the point)")
    h = (b * ee - c * dd) / den
    s = (a * ee - b * dd) / den
    top = B + h * e
    miss = float(np.linalg.norm(top - (C + s * d)))
    return B, top, float(h), miss


# =========================================================================================
# Calibration
# =========================================================================================

def calibrate_from_detections(views: list[dict], size, target: Target, fix_k3=True, min_markers=8,
                              warnings: list | None = None, log=print) -> dict:
    """views: [{"name", "dets", optional "saddles": (indices, pixels)}]. Planar (Zhang)
    calibration, with outlier rejection, edge-line refits and a print-bleed pass.

    Each photo uses one flat body: the frame's codes when 8+ are seen, otherwise the
    close-up card's codes plus its saddles (for close-focus lenses, where the frame does
    not fit in the shot)."""
    warnings = [] if warnings is None else warnings
    flags = cv2.CALIB_FIX_K3 if fix_k3 else 0
    crit = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 200, 1e-12)
    data = []
    for v in views:
        by_body: dict[str, dict] = {"plate": {}, "closeup_card": {}}
        for d in v["dets"]:
            m = target.markers.get(d.id)
            if m is not None and m.body in by_body and d.id not in by_body[m.body]:
                by_body[m.body][d.id] = d
        si, suv = v.get("saddles") or (np.zeros(0, int), np.zeros((0, 2)))
        if len(by_body["plate"]) >= min_markers:
            body, ds, sX, suv = "plate", by_body["plate"], np.zeros((0, 3)), np.zeros((0, 2))
        elif len(by_body["closeup_card"]) >= max(4, min_markers // 2) and len(si) >= 6:
            body, ds, sX = "closeup_card", by_body["closeup_card"], target.saddles[si]
        else:
            warn(warnings, f"{v['name']}: only {len(by_body['plate'])} frame / {len(by_body['closeup_card'])} "
                           f"close-up markers, skipped (need {min_markers} frame codes, or the close-up card)")
            continue
        data.append({"name": v["name"], "body": body, "dets": list(ds.values()),
                     "markers": [target.markers[i] for i in ds], "sX": sX, "suv": np.asarray(suv, float)})
    if len(data) < 4:
        raise FBError(f"only {len(data)} usable calibration photos; take about 15 at varied tilts")
    bleed = 0.0
    dropped = {}
    for rnd in range(8):
        # Each round: calibrate; drop outlying photos/markers; refit the marker edge lines on
        # undistorted coordinates with the new intrinsics; re-estimate print bleed (which moves
        # the corners' 3D positions). Stop when nothing changes.
        objp = [np.vstack([m.corners(bleed) for m in v["markers"]] + [v["sX"]]).astype(np.float32) for v in data]
        imgp = [np.vstack([d.corners for d in v["dets"]] + [v["suv"]]).astype(np.float32) for v in data]
        rms, K, dist, rv, tv, sdi, _, pve = cv2.calibrateCameraExtended(objp, imgp, tuple(size), None, None,
                                                                         flags=flags, criteria=crit)
        pve = pve.ravel()
        med = float(np.median(pve))
        bad = [i for i, e in enumerate(pve) if e > max(1.0, 3 * med)]
        if bad and len(data) - len(bad) >= 5 and rnd < 3:
            for i in sorted(bad, reverse=True):
                dropped[data[i]["name"]] = f"rms {pve[i]:.2f} px (median {med:.2f})"
                log(f"  dropping {data[i]['name']}: rms {pve[i]:.2f} px")
                data.pop(i)
            continue
        changed = False
        for vi, v in enumerate(data):            # per-marker outliers within each photo
            nm = 4 * len(v["markers"])
            proj = cv2.projectPoints(objp[vi][:nm], rv[vi], tv[vi], K, dist)[0].reshape(-1, 4, 2)
            e = np.sqrt(((proj - imgp[vi][:nm].reshape(-1, 4, 2)) ** 2).sum(-1).mean(-1))
            badm = np.where(e > max(2.0, 5 * med))[0]
            if len(badm) and len(v["dets"]) - len(badm) >= min_markers:
                for k in sorted(badm, reverse=True):
                    v["dets"].pop(k)
                    v["markers"].pop(k)
                changed = True
        cam = Camera(K, dist.ravel()[:5], tuple(size), "calibration", True)
        moved = 0.0
        for v in data:
            new = [refit_corners(d, cam) for d in v["dets"]]
            moved = max([moved] + [float(np.abs(a.corners - b.corners).max()) for a, b in zip(new, v["dets"])])
            v["dets"] = new
        bl = []
        for vi, v in enumerate(data):            # bleed: per photo, pose + bleed with intrinsics fixed
            img = np.vstack([d.corners for d in v["dets"]] + [v["suv"]])
            p, _, _ = _lm(_pose_problem(v["markers"], img, cam, "bleed", v["sX"]),
                          np.r_[rv[vi].ravel(), tv[vi].ravel(), 0.0])
            bl.append(p[6])
        new_bleed = float(np.median(bl))
        done = not changed and moved < 0.01 and abs(new_bleed - bleed) < 0.002
        bleed = new_bleed
        if done:
            break
    K, dist = K, dist.ravel()[:5]
    per_view = []
    for vi, v in enumerate(data):
        R = rodrigues(rv[vi])
        Cc = -R.T @ tv[vi].ravel()
        per_view.append({"photo": v["name"], "body": v["body"], "markers": len(v["dets"]), "saddles": len(v["sX"]),
                         "rms_px": round(float(pve[vi]), 3),
                         "tilt_deg": round(float(np.degrees(np.arccos(np.clip(-R[2, 2], -1, 1)))), 1),
                         "camera_height_mm": round(float(Cc[2]), 1)})
    tilts = np.array([p["tilt_deg"] for p in per_view])
    if (tilts > 20).sum() < 3:
        warn(warnings, "fewer than 3 photos tilted more than 20 degrees: the focal length is poorly constrained")
    cover = np.zeros((6, 8), bool)
    for v in data:
        for u, w in np.vstack([d.corners for d in v["dets"]] + [v["suv"]]):
            cover[min(5, max(0, int(w / size[1] * 6))), min(7, max(0, int(u / size[0] * 8)))] = True
    if cover.mean() < 0.75:
        warn(warnings, f"marker corners cover only {100 * cover.mean():.0f}% of the frame: also shoot with the "
                       "plate near the frame's edges and corners, or distortion at the edges is a guess")
    sdi = sdi.ravel()
    return {"K": K, "dist": dist, "rms_px": float(rms), "per_view": per_view, "dropped": dropped,
            "bleed_mm": bleed, "std_fx_fy_cx_cy": [float(v) for v in sdi[:4]],
            "std_dist": [float(v) for v in sdi[4:9]], "coverage": float(cover.mean())}


# =========================================================================================
# Commands
# =========================================================================================

def _out_path(args, photo_path: str, suffix: str, explicit=None) -> Path:
    if explicit:
        return Path(explicit)
    p = Path(photo_path)
    d = Path(args.out) if getattr(args, "out", None) else p.parent
    return d / f"{p.stem}{suffix}"


def _check_output_paths(args, outputs, *inputs) -> None:
    """Reject collisions before writing, including aliases of existing files."""
    def keys(path):
        try:
            resolved = Path(path).resolve()
            try:
                info = resolved.stat()
            except FileNotFoundError:
                return (resolved,)
        except (OSError, RuntimeError) as error:
            raise FBError(f"could not resolve {path}: {error}") from error
        return resolved, (info.st_dev, info.st_ino)

    sources = (DEFAULT_TARGET, *(getattr(args, name, None) for name in ("target", "plate", "camera")), *inputs)
    source_keys = {key: path for path in sources if path is not None for key in keys(path)}
    output_keys = {}
    for path in outputs:
        path_keys = keys(path)
        for key in path_keys:
            if key in source_keys:
                raise FBError(f"output {path} would overwrite input {source_keys[key]}; choose a different output path")
            if key in output_keys:
                raise FBError(f"output {path} aliases another output {output_keys[key]}; choose a different output path")
        output_keys.update(dict.fromkeys(path_keys, path))


def _clean(o):
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items() if not str(k).startswith("_")}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.integer):
        return int(o)
    return o


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_clean(obj), indent=1) + "\n")


def _header(cmd: str) -> dict:
    return {"fbmeasure": cmd, "tool_version": VERSION, "created": now_iso()}


def _load_and_pose(args, photo_path, need_plate=True):
    warnings: list = []
    target = load_target(args.target, args.plate)
    if not args.plate:
        warnings.append("no --plate plate.json: nominal target size used (PLA shrink, typically 0.2-0.5 %, "
                        "is not corrected)")
    photo = load_photo(photo_path)
    cam = get_camera(args, photo, warnings)
    pp = solve_photo(photo, cam, target, args.method, args.min_markers, warnings, need_plate, args.card_method)
    return target, pp


def _print_pose(pp: PhotoPose):
    for name, p in (("frame", pp.plate), ("panel", pp.panel), ("close-up card", pp.card)):
        if p is None:
            continue
        if p.saddles_used:
            name += f" ({len(p.saddles_used)} saddles, rms {p.saddle_rms_px:.2f} px)"
        C, sg = p.C, p.sigma_C
        print(f"{name}: {len(p.used)} markers used, rms {p.rms_px:.2f} px, bleed {p.bleed_mm:+.3f} mm"
              + (f", rejected {sorted(p.rejected)}" if p.rejected else ""))
        print(f"  camera at x {C[0]:.2f}  y {C[1]:.2f}  z {C[2]:.2f} mm (sigma {sg[0]:.2f}/{sg[1]:.2f}/{sg[2]:.2f}); "
              f"optical axis {p.looking_down_deg():.1f} deg below horizontal")
    if pp.panel_in_T is not None:
        print(f"  panel x offset {pp.panel_in_T[1][0]:+.2f} mm relative to nominal")
    if pp.card_in_T is not None:
        c = pp.card_in_T
        print(f"  close-up card offset in the window: dx {c['dx_mm']:+.3f} dy {c['dy_mm']:+.3f} mm, "
              f"rotation {c['rotation_deg']:+.3f} deg")
    print(f"coordinates: {pp.main.body} frame")


def cmd_pose(args):
    out = _out_path(args, args.photo, ".pose.json", args.output)
    po = out.with_suffix(".png") if args.overlay else None
    _check_output_paths(args, (out, po) if po is not None else (out,), args.photo)
    target, pp = _load_and_pose(args, args.photo, need_plate=False)
    res = {**_header("pose"), "target": target.source, "plate_scale": target.scale, **pp.summary()}
    write_json(out, res)
    print(f"camera: {pp.cam.source}")
    _print_pose(pp)
    if po is not None:
        p = pp.main
        s = min(1.0, 2400 / max(pp.photo.size))
        view = cv2.resize(pp.photo.image, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        sc = lambda q: np.round((np.asarray(q) + 0.5) * s - 0.5).astype(np.int32)
        for d in pp.dets:
            m = target.markers.get(d.id)
            body_pose = {"plate": pp.plate, "panel": pp.panel, "closeup_card": pp.card}.get(m.body) if m else None
            ok = body_pose is not None and d.id in body_pose.used
            cv2.polylines(view, [sc(d.corners)], True, (0, 200, 0) if ok else (0, 0, 255), 2, cv2.LINE_AA)
            if body_pose is not None and m is not None:
                pr = project(m.corners(body_pose.bleed_mm), body_pose.R, body_pose.t, pp.cam)
                for q in sc(pr):
                    cv2.drawMarker(view, tuple(int(v) for v in q), (255, 0, 255), cv2.MARKER_CROSS, 8, 1)
        if pp.card is not None and pp.card.saddles_used:
            sp = project(target.saddles[pp.card.saddles_used], pp.card.R, pp.card.t, pp.cam)
            for q in sc(sp):
                cv2.circle(view, tuple(int(v) for v in q), 4, (0, 220, 255), 1, cv2.LINE_AA)
        if pp.plate is not None:
            plate = project(rect_polygon(0, 0, target.plate_w * target.scale[0], target.plate_d * target.scale[1], 0),
                            p.R, p.t, pp.cam)
            cv2.polylines(view, [sc(plate[np.all(np.isfinite(plate), 1)])], True, (255, 160, 0), 1, cv2.LINE_AA)
        view = pp.photo.upright(view)
        save_png(po, view)
        print(f"wrote {po}")
    print(f"wrote {out}")
    return res


def cmd_rectify(args):
    out = _out_path(args, args.photo, f".rect_{'panel' if args.panel else 'z' + format(float(args.z), 'g')}.png",
                    args.output)
    js = out.with_suffix(".json")
    _check_output_paths(args, (out, js), args.photo)
    target, pp = _load_and_pose(args, args.photo, need_plate=not args.panel)
    ppmm = float(args.px_per_mm)
    img = pp.photo.image
    side = {}
    if args.panel:
        if pp.panel is None:
            raise FBError("--panel needs at least 4 of the back panel's markers (ids 36-49) in the photo")
        pose = pp.panel
        face_y = float(np.mean([target.markers[i].centre[1] for i in target.ids("panel")]))
        y_plane = args.y if args.y is not None else face_y - args.offset
        if args.crop and args.crop not in ("plate", "panel"):
            x0, z0, x1, z1 = parse_crop(args.crop, target, 0)
        else:
            pw = target.panel.get("width", target.plate_w) * target.scale[0]
            x0, x1 = -2.0, pw + 2
            z0, z1 = -target.plate_t - 2, target.panel.get("height", 60) - target.plate_t + 2
        wpx, hpx = int(round((x1 - x0) * ppmm)), int(round((z1 - z0) * ppmm))
        out_img = rectify_plane(img, pose.R, pose.t, pp.cam, (x0, y_plane, z1), (1, 0, 0), (0, 0, 1), ppmm, wpx, hpx)
        plane = {"type": "vertical plane parallel to the back panel", "frame": "P (panel)", "y_mm": y_plane,
                 "offset_from_panel_face_mm": round(face_y - y_plane, 4), "image_right": "+x", "image_up": "+z"}
        corners = {"top_left": [x0, y_plane, z1], "top_right": [x1, y_plane, z1],
                   "bottom_left": [x0, y_plane, z0], "bottom_right": [x1, y_plane, z0]}
        if pp.panel_in_T is not None:
            Rp, tp = pp.panel_in_T
            side["corners_T"] = {k: (Rp @ np.array(v) + tp).round(4).tolist() for k, v in corners.items()}
            side["panel_x_offset_mm"] = round(float(tp[0]), 3)
        origin_px = [(-x0) * ppmm, (z1 - 0.0) * ppmm]
        title = f"panel plane y={y_plane:g} (P frame), {ppmm:g} px/mm"
        xl, yl, ytop = "x", "z", z1
    else:
        if pp.plate is None and pp.card is None:
            raise FBError("rectifying a horizontal plane needs the frame's or the close-up card's codes")
        pose = pp.main
        z = float(args.z)
        x0, y0, x1, y1 = parse_crop(args.crop or ("plate" if pose.body == "plate" else "auto"), target, z, pose,
                                    pp.cam)
        wpx, hpx = int(round((x1 - x0) * ppmm)), int(round((y1 - y0) * ppmm))
        if wpx * hpx > 120e6:
            raise FBError(f"output would be {wpx}x{hpx} px; lower --px-per-mm or --crop")
        out_img = rectify_plane(img, pose.R, pose.t, pp.cam, (x0, y1, z), (1, 0, 0), (0, 1, 0), ppmm, wpx, hpx)
        plane = {"type": "horizontal plane", "z_mm": z, "image_right": "+x", "image_up": "+y",
                 "frame": "T" if pose.body == "plate" else "K (close-up card; T if the card is centred, +/-0.3 mm)"}
        corners = {"top_left": [x0, y1, z], "top_right": [x1, y1, z], "bottom_left": [x0, y0, z],
                   "bottom_right": [x1, y0, z]}
        origin_px = [(-x0) * ppmm, y1 * ppmm]
        title = f"plane z={z:g} mm, {ppmm:g} px/mm"
        xl, yl, ytop = "x", "y", y1
    if args.annotate:
        out_img = annotate_rectified(out_img, x0, ytop, ppmm, xl, yl, title)
    save_png(out, out_img, ppmm)
    w_mm, h_mm = wpx / ppmm, hpx / ppmm
    side = {**_header("rectify"), "photo": args.photo, "image": str(out), "plane": plane, "px_per_mm": ppmm,
            "mm_per_px": 1 / ppmm, "size_px": [wpx, hpx], "size_mm": [round(w_mm, 4), round(h_mm, 4)],
            "image_edge_corners_mm": corners, **side,
            "pixel_to_mm": f"pixel (col j, row i) centre -> ({xl} = {x0:g} + (j + 0.5)/{ppmm:g}, "
                           f"{yl} = {ytop:g} - (i + 0.5)/{ppmm:g})",
            "origin_px": [round(v, 2) for v in origin_px],
            "fusion360": f"Insert > Canvas on the matching plane, then Calibrate the canvas: the image is "
                         f"{w_mm:.2f} mm wide ({wpx} px at {ppmm:g} px/mm); the image's top-left corner is at "
                         f"{xl}={x0:g}, {yl}={ytop:g}.",
            "pose": pp.summary(), "warnings": pp.warnings}
    write_json(js, side)
    print(f"wrote {out} ({wpx}x{hpx} px, {ppmm:g} px/mm) and {js}")
    return side


def cmd_measure(args):
    out = _out_path(args, args.photo, ".measure.png", args.output)
    top_p = out.with_name(out.stem + "_top.png")
    js = out.with_suffix(".json")
    _check_output_paths(args, (out, top_p, js), args.photo)
    target, pp = _load_and_pose(args, args.photo)
    prism = args.height is not None
    z_top = float(args.height if prism else args.z)
    if prism and z_top <= 0:
        raise FBError("--height must be positive")
    res = measure_photo(pp, target, z_top, prism, 0.0, args.threshold, args.min_area)
    view, top = draw_measure_overlays(pp, target, res, z_top, prism, 0.0)
    save_png(out, view)
    save_png(top_p, top)
    full = {**_header("measure"), "photo": args.photo, "target": target.source, "plate_scale": target.scale,
            "outline_plane": res["plane"], "mode": "prism" if prism else "plane", **res,
            "pose": pp.summary(), "warnings": pp.warnings,
            "note": "Estimates until validated against a known part. Outlines are measured on the stated plane: "
                    "anything not at that height is scaled by perspective."}
    write_json(js, full)
    print(f"camera: {pp.cam.source}")
    _print_pose(pp)
    print(f"card: Lab {res['card']['lab']}, {res['card']['mode']} distance, threshold {res['card']['threshold']}")
    print(f"outline plane: {res['plane']}")
    for o in res["objects"]:
        r = o["edge_fit_rect"] or o["min_area_rect"]
        mr = o["min_area_rect"]
        print(f"{o['label']}: {r['length_mm']:.2f} x {r['width_mm']:.2f} mm (edge fit) | min-area rect "
              f"{mr['length_mm']:.2f} x {mr['width_mm']:.2f} at {mr['angle_deg']:.1f} deg, centre {mr['centre_mm']} | "
              f"area {o['area_mm2']:.1f} mm2" + ("  [touches card edge]" if o["touches_card_edge"] else ""))
        for h in o["holes"]:
            print(f"   hole d {h['diameter_mm']:.3f} mm at {h['centre_mm']} (roundness rms {h['roundness_rms_mm']:.3f})")
    print(f"wrote {out}, {top_p}, {js}")
    return full


def _pose_for_points(args, cache: dict, photo_path: str, base: Path, target: Target):
    key = str((base / photo_path).resolve()) if not Path(photo_path).is_absolute() else photo_path
    if key not in cache:
        warnings: list = []
        photo = load_photo(key)
        cam = get_camera(args, photo, warnings)
        cache[key] = solve_photo(photo, cam, target, args.method, args.min_markers, warnings, need_plate=False,
                                 card_method=args.card_method)
    return cache[key]


def cmd_triangulate(args):
    src = Path(args.points)
    data = json.loads(src.read_text())
    pts = data["points"] if isinstance(data, dict) else data
    out = Path(args.output) if args.output else src.with_name(src.stem + ".triangulated.json")
    _check_output_paths(args, (out,), src, *(src.parent / p["photo"] for p in pts))
    target = load_target(args.target, args.plate)
    cache: dict = {}
    labels: dict[str, list] = {}
    for p in pts:
        labels.setdefault(str(p["label"]), []).append(p)
    out_pts = {}
    for o in pts:
        _pose_for_points(args, cache, o["photo"], src.parent, target)
    # One frame for the whole set: close-up photos are posed in the card's frame K; if any
    # photo shows frame and card together, its card offset converts them into T.
    frames = {k: pp.main.body for k, pp in cache.items()}
    card_T = next((pp.card_in_T for pp in cache.values() if pp.card_in_T), None)
    notes = []
    if "closeup_card" in frames.values() and "plate" in frames.values():
        if card_T is None:
            notes.append("photos are posed in different frames (frame codes vs close-up card, up to +/-0.3 mm apart) "
                         "and none shows both to relate them")
        else:
            notes.append(f"close-up card poses converted to T with the card offset dx {card_T['dx_mm']:+.3f} "
                         f"dy {card_T['dy_mm']:+.3f} mm, {card_T['rotation_deg']:+.3f} deg")
    for n in notes:
        print(f"note: {n}")

    def pose_rt(pp):
        pose = pp.main
        if pose.body == "closeup_card" and card_T is not None and "plate" in frames.values():
            R2 = np.eye(3)
            R2[:2, :2] = np.array(card_T["R2"])
            t2 = np.r_[card_T["t2"], 0.0]
            return pose.R @ R2.T, pose.t - pose.R @ R2.T @ t2       # X_K = R2^T (X_T - t2)
        return pose.R, pose.t

    for label, obs in labels.items():
        rows = []
        plane = None
        for o in obs:
            pp = _pose_for_points(args, cache, o["photo"], src.parent, target)
            R_, t_ = pose_rt(pp)
            uv = pp.photo.to_stored([[float(o["u"]), float(o["v"])]])[0]
            rows.append((R_, t_, pp.cam, uv))
            for k in ("x", "y", "z"):
                if k in o:
                    plane = (k, float(o[k]))
        if len(rows) >= 2:
            X, res, miss = triangulate_point(rows)
            out_pts[label] = {"xyz_mm": np.round(X, 4).tolist(), "height_above_code_face_mm": round(float(X[2]), 4),
                              "views": len(rows), "reprojection_px": np.round(res, 3).tolist(),
                              "ray_miss_mm": np.round(miss, 4).tolist()}
        elif plane is not None:
            n = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}[plane[0]]
            R, t, cam, uv = rows[0]
            X = backproject_plane(uv[None], R, t, cam, n, plane[1])[0]
            out_pts[label] = {"xyz_mm": np.round(X, 4).tolist(), "height_above_code_face_mm": round(float(X[2]), 4),
                              "views": 1, "constraint": f"{plane[0]} = {plane[1]:g}"}
        else:
            out_pts[label] = {"error": "one view only: add a second photo or a plane constraint (x, y or z)"}
    res = {**_header("triangulate"), "points_file": str(src), "points": out_pts, "notes": notes,
           "frames": frames, "poses": {k: v.summary() for k, v in cache.items()}}
    if isinstance(data, dict) and data.get("distances"):
        res["distances"] = {}
        for a, b in data["distances"]:
            if "xyz_mm" in out_pts.get(a, {}) and "xyz_mm" in out_pts.get(b, {}):
                res["distances"][f"{a}-{b}"] = round(float(np.linalg.norm(np.subtract(out_pts[a]["xyz_mm"],
                                                                                       out_pts[b]["xyz_mm"]))), 4)
    write_json(out, res)
    for k, v in out_pts.items():
        if "xyz_mm" in v:
            extra = f", reprojection {v['reprojection_px']} px" if "reprojection_px" in v else f", {v.get('constraint')}"
            print(f"{k}: x {v['xyz_mm'][0]:.3f}  y {v['xyz_mm'][1]:.3f}  z {v['xyz_mm'][2]:.3f} mm ({v['views']} views{extra})")
        else:
            print(f"{k}: {v['error']}")
    for k, v in res.get("distances", {}).items():
        print(f"distance {k}: {v:.3f} mm")
    print(f"wrote {out}")
    return res


def cmd_height(args):
    out = _out_path(args, args.photo, ".height.json", args.output)
    _check_output_paths(args, (out,), args.photo)
    target, pp = _load_and_pose(args, args.photo)
    pose = pp.main
    out_rows = []
    for k, (ub, vb, ut, vt) in enumerate(args.pair):
        uvb = pp.photo.to_stored([[ub, vb]])[0]
        uvt = pp.photo.to_stored([[ut, vt]])[0]
        B, T, h, miss = height_from_pair(pose.R, pose.t, pp.cam, uvb, uvt, args.base_z)
        out_rows.append({"pair": k, "base_px": [ub, vb], "top_px": [ut, vt], "base_mm": np.round(B, 3).tolist(),
                         "top_mm": np.round(T, 3).tolist(), "height_above_base_mm": round(h, 4),
                         "top_z_mm": round(float(T[2]), 4), "ray_miss_mm": round(miss, 4)})
        print(f"pair {k}: base at ({B[0]:.2f}, {B[1]:.2f}, {B[2]:.2f}); height {h:.3f} mm above z={args.base_z:g} "
              f"(top ray misses the vertical by {miss:.3f} mm)")
    res = {**_header("height"), "photo": args.photo, "base_z_mm": args.base_z, "pairs": out_rows,
           "pose": pp.summary(), "warnings": pp.warnings,
           "note": "single-view height: the base pixel must be on the plane z=base_z and the top pixel exactly "
                   "above it; the ray miss distance shows how far that assumption is off"}
    write_json(out, res)
    print(f"wrote {out}")
    return res


def cmd_target_sheet(args):
    output = Path(args.output)
    _check_output_paths(args, (output,))
    target = load_target()
    dictionary = aruco_dictionary(target.dictionary)
    page_w, page_h = 210, 297
    left = (page_w - target.plate_w) / 2
    bottom = (page_h + target.plate_d) / 2
    xmin, ymin, xmax, ymax = target.opening
    x1, x2 = left + xmin, left + xmax
    y1, y2 = bottom - ymax, bottom - ymin

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{page_w}mm" height="{page_h}mm" '
        f'viewBox="0 0 {page_w} {page_h}">',
        '<title>fbmeasure planar target</title>',
        f'<rect width="{page_w}" height="{page_h}" fill="white"/>',
        f'<rect id="opening" x="{x1:g}" y="{y1:g}" width="{x2 - x1:g}" height="{y2 - y1:g}" fill="#ebaa70"/>',
        '<g fill="#111" font-family="sans-serif" font-size="3.5">',
        f'<text x="{left:g}" y="40" font-size="5">fbmeasure planar target</text>',
        f'<text x="{left:g}" y="48">A4 portrait · actual size (100%) · lay flat</text>',
        f'<text x="{(x1 + x2) / 2:g}" y="259" text-anchor="middle">{x2 - x1:g} mm across</text>',
        f'<text x="8" y="{(y1 + y2) / 2:g}" text-anchor="middle" '
        f'transform="rotate(-90 8 {(y1 + y2) / 2:g})">{y2 - y1:g} mm along</text>',
        '</g>',
        '<g stroke="#111" stroke-width="0.2">',
        f'<line id="scale-x" x1="{x1:g}" y1="251" x2="{x2:g}" y2="251"/>',
        f'<line id="scale-y" x1="13" y1="{y1:g}" x2="13" y2="{y2:g}"/>',
        f'<path d="M{x1:g} 249v4 M{x2:g} 249v4 M11 {y1:g}h4 M11 {y2:g}h4"/>',
        '</g>',
    ]
    grid_size = dictionary.markerSize + 2
    for marker_id in target.ids("plate"):
        marker = target.markers[marker_id]
        # The standard plate's markers are axis-aligned. SVG y runs down the page.
        x, y, _ = marker.corners()[0]
        step_x, step_y = 2 * marker.half_r / grid_size, 2 * marker.half_u / grid_size
        cells = ARUCO.generateImageMarker(dictionary, marker_id, grid_size)
        svg.append(f'<g data-marker-id="{marker_id}" fill="black" shape-rendering="crispEdges">')
        for row, column in np.argwhere(cells == 0):
            svg.append(f'<rect x="{left + x + column * step_x:.4f}" y="{bottom - y + row * step_y:.4f}" '
                       f'width="{step_x:g}" height="{step_y:g}"/>')
        svg.append('</g>')
    svg.append('</svg>')

    try:
        output.write_text("\n".join(svg) + "\n", encoding="utf-8")
    except OSError as error:
        raise FBError(f"could not write target sheet {output}: {error.strerror}") from error
    print(f"wrote {output}; print on A4 at actual size and measure both scale bars")


def cmd_scale(args):
    out = Path(args.output)
    _check_output_paths(args, (out,))
    target = load_target(args.target, None)
    nx, ny = target.nominal_opening
    sx, sy = args.opening_x / nx, args.opening_y / ny
    for s, n, v in ((sx, "x", args.opening_x), (sy, "y", args.opening_y)):
        if abs(s - 1) > 0.03:
            raise FBError(f"opening {n} = {v} mm is {100 * (s - 1):+.1f}% from nominal: check the measurement "
                          "(inside jaws across the opening, card removed)")
    res = {**_header("plate"), "fbmeasure": "plate", "target_version": target.data["target_version"],
           "opening_nominal_mm": [nx, ny], "opening_measured_mm": [args.opening_x, args.opening_y],
           "scale": [sx, sy],
           "note": "x' = sx x, y' = sy y about T's origin; caliper inside-jaw readings across the opening"}
    if (args.closeup_card_x is None) != (args.closeup_card_y is None):
        raise FBError("give both --closeup-card-x and --closeup-card-y, or neither")
    if args.closeup_card_x is not None:
        cw, cd = target.data["card"]["width"], target.data["card"]["depth"]
        csx, csy = args.closeup_card_x / cw, args.closeup_card_y / cd
        for s_, v in ((csx, args.closeup_card_x), (csy, args.closeup_card_y)):
            if abs(s_ - 1) > 0.03:
                raise FBError(f"close-up card reading {v} mm is {100 * (s_ - 1):+.1f}% from nominal ({cw} x {cd}): "
                              "outside jaws across the card's edges")
        res["closeup_card_nominal_mm"] = [cw, cd]
        res["closeup_card_measured_mm"] = [args.closeup_card_x, args.closeup_card_y]
        res["closeup_scale"] = [csx, csy]
    write_json(out, res)
    print(f"scale x {sx:.5f} ({100 * (sx - 1):+.3f}%), y {sy:.5f} ({100 * (sy - 1):+.3f}%)"
          + (f"; close-up card x {res['closeup_scale'][0]:.5f}, y {res['closeup_scale'][1]:.5f}"
             if "closeup_scale" in res else "") + f"; wrote {out}")
    return res


def cmd_calibrate(args):
    out = Path(args.output)
    _check_output_paths(args, (out,), *args.photos)
    target = load_target(args.target, args.plate)
    warnings: list = []
    views, size, exif = [], None, None
    blur_log: dict = {}
    for p in args.photos:
        try:
            ph = load_photo(p)
        except FBError as e:
            warn(warnings, str(e))
            continue
        if size is None:
            size, exif = ph.size, ph.exif
        elif ph.size != size:
            warn(warnings, f"{p}: {ph.size[0]}x{ph.size[1]} differs from {size[0]}x{size[1]}, skipped "
                           "(calibrate one resolution/lens at a time)")
            continue
        gray = ph.gray
        dets = detect_markers(gray, dictionary=target.dictionary)
        # saddles need a rough camera for their prediction only (cornerSubPix refines in pixels)
        f0 = (ph.exif.get("focal_35mm") or 26.0) / FULL_FRAME_DIAG_MM * math.hypot(*ph.size)
        rough = Camera(np.array([[f0, 0, (ph.size[0] - 1) / 2], [0, f0, (ph.size[1] - 1) / 2], [0, 0, 1]]),
                       np.zeros(5), ph.size, "rough", False)
        lin = _SRGB_LUT[gray]
        sad = detect_saddles(lin, dets, target, rough)
        usable = [d for d in dets if d.id in target.markers and target.markers[d.id].body in ("plate", "closeup_card")]
        kept, excluded, ref = blur_gate(usable, [marker_edge_width(lin, d) for d in usable], args.blur_factor)
        note = ""
        if excluded:
            note = (f" ({len(excluded)} too blurred, edges over {args.blur_factor:g} x {ref:.1f} px: ids "
                    f"{sorted(d.id for d, _ in excluded)})")
            blur_log[str(p)] = {"reference_edge_px": round(ref, 2),
                                "excluded": {str(d.id): round(w, 2) for d, w in excluded}}
        print(f"{p}: {len(dets)} markers{note}, {len(sad[0])} close-up saddles")
        views.append({"name": str(p), "dets": kept, "saddles": sad})
    if size is None:
        raise FBError("no readable photos")
    res = calibrate_from_detections(views, size, target, not args.k3, args.min_markers, warnings)
    cam_info = {"created": now_iso(), "tool_version": VERSION, "rms_px": round(res["rms_px"], 4),
                "n_photos": len(res["per_view"]), "per_photo": res["per_view"], "dropped": res["dropped"],
                "bleed_mm": round(res["bleed_mm"], 4), "std_fx_fy_cx_cy_px": res["std_fx_fy_cx_cy"],
                "std_dist": res["std_dist"], "frame_coverage": round(res["coverage"], 3),
                "make": exif.get("make"), "model": exif.get("model"), "lens": exif.get("lens"),
                "focal_35mm_exif": exif.get("focal_35mm"), "plate_scale": target.scale,
                "blur_gate": {"factor": args.blur_factor,
                              "rule": "per photo, codes with edges wider than factor x the 25th-percentile "
                                      "edge width are left out",
                              "photos": blur_log},
                "warnings": warnings,
                "note": "valid for this phone, this lens and this zoom only (use the 1x main camera, macro "
                        "switching off, or calibrate the close-up lens/mode separately); focus/OIS change it "
                        "slightly"}
    cam = Camera(res["K"], res["dist"], tuple(size), args.output, True, cam_info)
    write_json(out, cam.to_json())
    K = res["K"]
    print(f"rms {res['rms_px']:.3f} px over {len(res['per_view'])} photos; fx {K[0, 0]:.1f} fy {K[1, 1]:.1f} "
          f"cx {K[0, 2]:.1f} cy {K[1, 2]:.1f}; dist {np.round(res['dist'], 5).tolist()}; bleed {res['bleed_mm']:+.3f} mm")
    for v in res["per_view"]:
        print(f"  {v['photo']}: {v['markers']} markers, rms {v['rms_px']:.3f} px, tilt {v['tilt_deg']:.0f} deg")
    print(f"wrote {args.output}")
    return cam_info


# =========================================================================================
# Synthetic photos (selftest and tests)
# =========================================================================================

SYN_SIZE = (5712, 4284)       # iPhone main camera, 24 MP, 4:3
SYN_F = 3962.0                # 24 mm equivalent on that frame
SYN_DIST = np.array([0.04, -0.03, 0.0005, -0.0003, 0.0])


def synth_camera(scale: float = 1.0) -> Camera:
    W, H = int(round(SYN_SIZE[0] * scale)), int(round(SYN_SIZE[1] * scale))
    s = W / SYN_SIZE[0]
    K = np.array([[SYN_F * s, 0, (W - 1) / 2 + 11.3 * s], [0, SYN_F * s, (H - 1) / 2 - 7.9 * s], [0, 0, 1]])
    return Camera(K, SYN_DIST.copy(), (W, H), "synthetic truth", True)


def look_at(C, P, up=(0, 0, 1), roll_deg=0.0):
    C, P, up = (np.asarray(v, float) for v in (C, P, up))
    fwd = (P - C) / np.linalg.norm(P - C)
    right = np.cross(fwd, up)
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    R = np.array([right, down, fwd])
    if roll_deg:
        a = math.radians(roll_deg)
        Rz = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
        R = Rz @ R
    return R, -R @ C


def orbit(P, elev_deg, az_deg, dist):
    e, a = math.radians(elev_deg), math.radians(az_deg)
    return np.asarray(P, float) + dist * np.array([math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e)])


def _hex(c):
    return np.array([int(c[i:i + 2], 16) for i in (1, 3, 5)], float)


def default_scene(target_data: dict, **kw) -> dict:
    sc = {"plate_scale": (0.9970, 0.9965), "bleed": 0.08,
          "plate_rgb": (226, 226, 220), "black_rgb": (32, 32, 35), "card_rgb": tuple(_hex("#F99963")),
          "gap_rgb": (60, 52, 45), "table_rgb": (128, 116, 102), "bg_rgb": (40, 40, 40),
          "panel_rgb": tuple(_hex("#F99963")), "light": (-0.35, -0.55, 1.0),
          "boxes": [{"centre": (70.0, 104.0), "size": (40.0, 25.0, 10.0), "angle": 20.0, "rgb": (62, 64, 68),
                     "hole": {"at": (10.0, 0.0), "d": 8.0}}],
          "panel": None, "target": target_data, "card": "plain", "card_offset": (0.0, 0.0, 0.0),
          "closeup_rgb": (232, 228, 214)}
    sc.update(kw)
    return sc


class _Tex:
    """Marker lookups for the renderer, built from OpenCV's own marker images."""

    def __init__(self, target_data: dict, bleed: float):
        dic = aruco_dictionary(target_data.get("dictionary", "DICT_4X4_50"))
        self.bleed = bleed
        self.ms = {}
        for body in BODIES:
            ms = [m for m in target_data["markers"] if m["on"] == body]
            if not ms:
                continue
            cells = np.array([ARUCO.generateImageMarker(dic, m["id"], 6, borderBits=1) > 127 for m in ms])
            ax = (0, 2) if body == "panel" else (0, 1)
            cen = np.array([[m["centre"][ax[0]], m["centre"][ax[1]]] for m in ms])
            half = ms[0]["size"] / 2
            lo = cen.min(0) - half - 2
            hi = cen.max(0) + half + 2
            res = 0.5
            shape = (int(math.ceil((hi[1] - lo[1]) / res)) + 1, int(math.ceil((hi[0] - lo[0]) / res)) + 1)
            raster = np.full(shape, -1, np.int16)
            m_ = abs(bleed) + 0.6
            for k, (cx, cy) in enumerate(cen):
                i0, i1 = int((cy - half - m_ - lo[1]) / res), int((cy + half + m_ - lo[1]) / res) + 1
                j0, j1 = int((cx - half - m_ - lo[0]) / res), int((cx + half + m_ - lo[0]) / res) + 1
                raster[max(0, i0):i1 + 1, max(0, j0):j1 + 1] = k
            self.ms[body] = (cells, cen, half, lo, res, raster)
        self.board = target_data.get("closeup_card")

    def chess_black(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """Black squares of the close-up card's chessboard (back-left square black)."""
        cu = self.board
        n, sq = cu["squares"], cu["square"]
        ox, oy = cu["origin_back_left"][:2]

        def blk(u, v):
            c, r = np.floor((u - ox) / sq).astype(np.int32), np.floor((oy - v) / sq).astype(np.int32)
            return (c >= 0) & (c < n) & (r >= 0) & (r < n) & ((c + r) % 2 == 0)
        b = self.bleed
        if b == 0:
            return blk(x, y)
        offs = (-abs(b), 0.0, abs(b))
        vals = [blk(x + du, y + dv) for du in offs for dv in offs]
        return np.logical_or.reduce(vals) if b > 0 else np.logical_and.reduce(vals)

    def black(self, body: str, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        """a, b: in-plane coordinates (x, y for the plate; x, z for the panel), nominal mm."""
        if body not in self.ms:
            return np.zeros(a.shape, bool)
        cells, cen, half, lo, res, raster = self.ms[body]
        i = np.clip(((b - lo[1]) / res).astype(np.int32), 0, raster.shape[0] - 1)
        j = np.clip(((a - lo[0]) / res).astype(np.int32), 0, raster.shape[1] - 1)
        k = raster[i, j]
        has = k >= 0
        if not has.any():
            return np.zeros(a.shape, bool)
        kk = k[has]
        la = a[has] - (cen[kk, 0] - half)          # from the marker's left edge
        lb = (cen[kk, 1] + half) - b[has]          # from its top edge, downwards
        cell = 2 * half / 6

        def blk(u, v):
            c, r = np.floor(u / cell).astype(np.int32), np.floor(v / cell).astype(np.int32)
            inside = (c >= 0) & (c < 6) & (r >= 0) & (r < 6)
            white = cells[kk, np.clip(r, 0, 5), np.clip(c, 0, 5)]
            return inside & ~white
        bl = self.bleed
        if bl == 0:
            out = blk(la, lb)
        else:
            offs = (-abs(bl), 0.0, abs(bl))
            vals = [blk(la + du, lb + dv) for du in offs for dv in offs]
            out = np.logical_or.reduce(vals) if bl > 0 else np.logical_and.reduce(vals)
        res_ = np.zeros(a.shape, bool)
        res_[has] = out
        return res_


def _slab(o, d, lo, hi):
    """Vectorised ray / axis-aligned box intersection. Returns entry distance (inf = miss),
    entry axis and side (+1 = the box's high face)."""
    tn = tf = axis = None
    for k in range(3):
        with np.errstate(divide="ignore", invalid="ignore"):
            inv = 1.0 / d[k]
            t1 = (lo[k] - o[k]) * inv
            t2 = (hi[k] - o[k]) * inv
        a, b = np.fmin(t1, t2), np.fmax(t1, t2)
        if tn is None:
            tn, tf, axis = a, b, np.zeros(np.shape(a), np.int8)
        else:
            axis = np.where(a > tn, k, axis).astype(np.int8)
            tn, tf = np.fmax(tn, a), np.fmin(tf, b)
    hit = (tf >= tn) & (tn > 1e-6)
    t = np.where(hit, tn, np.inf)
    dk = np.choose(axis, [np.broadcast_to(v, np.shape(t)) for v in d])
    return t, axis, np.where(dk < 0, 1, -1)


def _box_local(box, o, d):
    cx, cy = box["centre"]
    a = math.radians(box.get("angle", 0.0))
    ca, sa = math.cos(a), math.sin(a)
    ox, oy = o[0] - cx, o[1] - cy
    return (ox * ca + oy * sa, -ox * sa + oy * ca, o[2]), (d[0] * ca + d[1] * sa, -d[0] * sa + d[1] * ca, d[2])


def _box_hit(box, o, d, solid_only=False):
    """Oriented box standing on z = base, optionally with a vertical through-hole.
    Rays are first culled with the box's bounding sphere; only candidates are traced."""
    shape = np.broadcast(*o, *d).shape
    L, Wd, Hh = box["size"]
    z0 = box.get("base", 0.0)
    cen = (box["centre"][0], box["centre"][1], z0 + Hh / 2)
    rad = 0.5 * math.sqrt(L * L + Wd * Wd + Hh * Hh) + 0.01
    w = [cen[i] - o[i] for i in range(3)]
    dd = d[0] * d[0] + d[1] * d[1] + d[2] * d[2]
    wd = w[0] * d[0] + w[1] * d[1] + w[2] * d[2]
    ww = w[0] * w[0] + w[1] * w[1] + w[2] * w[2]
    cand = np.broadcast_to((ww - wd * wd / dd < rad * rad) & (wd > -rad * np.sqrt(dd)), shape)
    t_full = np.full(shape, np.inf, np.float32)
    f_full = np.full(shape, -1, np.int8)
    if not cand.any():
        return t_full, f_full, None
    o_c = tuple(np.broadcast_to(v, shape)[cand] for v in o)
    d_c = tuple(np.broadcast_to(v, shape)[cand] for v in d)
    t, face, wn = _box_hit_dense(box, o_c, d_c, solid_only)
    t_full[cand] = t
    f_full[cand] = face
    wall_n = None
    if wn is not None:
        inh = np.zeros(shape, bool)
        idx = np.flatnonzero(cand.ravel())[wn[0]]
        inh.flat[idx] = True
        wall_n = (inh, wn[1], wn[2])
    return t_full, f_full, wall_n


def _box_hit_dense(box, o, d, solid_only=False):
    L, Wd, Hh = box["size"]
    z0 = box.get("base", 0.0)
    lo_, ld = _box_local(box, o, d)
    t, axis, side = _slab(lo_, ld, (-L / 2, -Wd / 2, z0), (L / 2, Wd / 2, z0 + Hh))
    face = np.where(np.isfinite(t), axis * 2 + (side > 0), -1).astype(np.int8)    # 5 = top
    wall_n = None
    hole = box.get("hole")
    if hole and not solid_only:
        hx, hy = hole["at"]
        r = hole["d"] / 2
        with np.errstate(invalid="ignore"):
            px = lo_[0] + t * ld[0] - hx
            py = lo_[1] + t * ld[1] - hy
        inh = (face == 5) & (px * px + py * py < r * r)
        if inh.any():
            ox_, oy_ = lo_[0] - hx, lo_[1] - hy
            dx_, dy_ = np.broadcast_to(ld[0], t.shape)[inh], np.broadcast_to(ld[1], t.shape)[inh]
            oxa = np.broadcast_to(ox_, t.shape)[inh]
            oya = np.broadcast_to(oy_, t.shape)[inh]
            A = dx_ * dx_ + dy_ * dy_
            B = 2 * (oxa * dx_ + oya * dy_)
            Cq = oxa * oxa + oya * oya - r * r
            t2 = (-B + np.sqrt(np.maximum(B * B - 4 * A * Cq, 0))) / (2 * np.maximum(A, 1e-12))
            z2 = np.broadcast_to(lo_[2], t.shape)[inh] + t2 * np.broadcast_to(ld[2], t.shape)[inh]
            wall = z2 > z0
            tt = t[inh]
            ff = face[inh]
            tt = np.where(wall, t2, np.inf)
            ff = np.where(wall, 6, -1)
            t = t.copy()
            face = face.copy()
            t[inh] = tt
            face[inh] = ff
            wx = oxa + t2 * dx_
            wy = oya + t2 * dy_
            wall_n = (inh, -wx / r, -wy / r)
    return t, face, wall_n


def _face_normal(box, face, wall_n, m):
    a = math.radians(box.get("angle", 0.0))
    ca, sa = math.cos(a), math.sin(a)
    f = face[m]
    nl = np.zeros((len(f), 3), np.float32)
    for k in range(6):
        sel = f == k
        nl[sel, k // 2] = 1 if k % 2 else -1
    if wall_n is not None:
        inh, wx, wy = wall_n
        full_x = np.zeros(face.shape, np.float32)
        full_y = np.zeros(face.shape, np.float32)
        full_x[inh], full_y[inh] = wx, wy
        sel = f == 6
        nl[sel, 0] = full_x[m][sel]
        nl[sel, 1] = full_y[m][sel]
    return np.c_[nl[:, 0] * ca - nl[:, 1] * sa, nl[:, 0] * sa + nl[:, 1] * ca, nl[:, 2]]


AMB, DIF = 0.45, 0.55
_LIGHT_DISC = np.array([[0, 0], [1, 0], [0.5, 0.87], [-0.5, 0.87], [-1, 0], [-0.5, -0.87], [0.5, -0.87]]) * 0.07


def _lin(rgb) -> np.ndarray:
    return srgb_to_linear(np.array(rgb, np.uint8).reshape(1, 1, 3)).reshape(3)


def _trace(scene, tex: _Tex, C, d):
    """Linear-RGB colour and a surface label for every ray. Rays are any-shaped arrays.
    The label changes wherever the colour can jump (object, face, code cell, card...),
    so the renderer knows which pixels need anti-aliasing."""
    shape = d[0].shape
    sx, sy = scene["plate_scale"]
    tdat = scene["target"]["plate"]
    PW, PD, PT = tdat["width"] * sx, tdat["depth"] * sy, tdat["thickness"]
    prims = []
    with np.errstate(divide="ignore", invalid="ignore"):
        t_tab = (-PT - C[2]) / d[2]
    prims.append(("table", np.where(t_tab > 0, t_tab, np.inf), None))
    t_pl, ax_pl, sd_pl = _slab(C, d, (0, 0, -PT), (PW, PD, 0))
    prims.append(("plate", t_pl, (ax_pl, sd_pl)))
    pan = scene.get("panel")
    if pan:
        pdat = scene["target"]["panel"]
        t_pn, ax_pn, sd_pn = _slab(C, d, (pan["x"], pan["y"], -PT),
                                   (pan["x"] + pdat["width"] * sx, pan["y"] + pdat["thickness"], pdat["height"] - PT))
        prims.append(("panel", t_pn, (ax_pn, sd_pn)))
    for b in scene["boxes"]:
        t_b, f_b, wn = _box_hit(b, C, d)
        prims.append(("box", t_b, (b, f_b, wn)))
    T = np.stack([p[1] for p in prims])
    win = np.argmin(T, 0)
    tmin = np.min(T, 0)
    out = np.empty(shape + (3,), np.float32)
    out[:] = _lin(scene["bg_rgb"])
    label = np.full(shape, -1, np.int16)
    L = np.asarray(scene["light"], float)
    L /= np.linalg.norm(L)
    # a small disc of light directions gives soft-edged shadows (a 7-step penumbra)
    e1 = np.cross(L, [0, 0, 1.0]) if abs(L[2]) < 0.99 else np.array([1.0, 0, 0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(L, e1)
    lights = [L + a * e1 + b * e2 for a, b in _LIGHT_DISC]
    lights = [v / np.linalg.norm(v) for v in lights]
    top_shade = AMB + DIF * max(0.0, L[2])
    for k, (kind, t, info) in enumerate(prims):
        m = (win == k) & np.isfinite(tmin)
        if not m.any():
            continue
        tm = t[m]
        P = [C[i] + tm * d[i][m] for i in range(3)]
        lab = np.zeros(len(tm), np.int16)
        if kind == "table":
            out[m] = _lin(scene["table_rgb"]) * top_shade
        elif kind == "plate":
            ax, sd = info[0][m], info[1][m]
            top = (ax == 2) & (sd > 0)
            col = np.empty((len(tm), 3), np.float32)
            col[:] = _lin(scene["plate_rgb"]) * (AMB + DIF * 0.5)    # side walls
            X, Y = P[0][top], P[1][top]
            Xn, Yn = X / sx, Y / sy                                   # nominal coordinates on the plate
            ox0, oy0, ox1, oy1 = tdat["opening"]
            cw, cd = scene["target"]["card"]["width"], scene["target"]["card"]["depth"]
            gx, gy = ((ox1 - ox0) - cw) / 2, ((oy1 - oy0) - cd) / 2
            in_open = (Xn > ox0) & (Xn < ox1) & (Yn > oy0) & (Yn < oy1)
            in_card = (Xn > ox0 + gx) & (Xn < ox1 - gx) & (Yn > oy0 + gy) & (Yn < oy1 - gy)
            blk = tex.black("plate", Xn, Yn) & ~in_open
            c2 = np.empty((len(X), 3), np.float32)
            c2[:] = _lin(scene["plate_rgb"])
            c2[blk] = _lin(scene["black_rgb"])
            c2[in_open] = _lin(scene["gap_rgb"])
            c2[in_card] = _lin(scene["card_rgb"])
            lt = 1 + blk.astype(np.int16) + 2 * in_open + in_card
            if scene.get("card") == "closeup":
                # card frame K: undo the card's offset/rotation in the window and its shrink
                dx, dy, rot = scene.get("card_offset", (0.0, 0.0, 0.0))
                cb = np.array(scene["target"]["closeup_card"]["origin_back_left"][:2], float)
                nsq = scene["target"]["closeup_card"]["squares"] * scene["target"]["closeup_card"]["square"]
                cc = cb + np.array([nsq / 2, -nsq / 2])
                ca, sa = math.cos(math.radians(rot)), math.sin(math.radians(rot))
                u0, v0 = X[in_card] - cc[0] - dx, Y[in_card] - cc[1] - dy
                ku = (ca * u0 + sa * v0) / sx + cc[0]
                kv = (-sa * u0 + ca * v0) / sy + cc[1]
                kb = tex.black("closeup_card", ku, kv) | tex.chess_black(ku, kv)
                cc2 = np.empty((len(ku), 3), np.float32)
                cc2[:] = _lin(scene["closeup_rgb"])
                cc2[kb] = _lin(scene["black_rgb"])
                c2[in_card] = cc2
                lt[in_card] += 4 * kb
            lit = np.zeros(len(X), np.float32)
            foot = []
            for b in scene["boxes"]:                                  # each box's shadow footprint (bbox)
                cs = box_truth(b)["corners"]
                z0b, z1b = b.get("base", 0.0), b.get("base", 0.0) + b["size"][2]
                pts = [cs]
                for Ld in lights:
                    pts.append(cs - (z1b / Ld[2]) * Ld[:2])
                    pts.append(cs - (z0b / Ld[2]) * Ld[:2])
                pts = np.vstack(pts)
                lo_b, hi_b = pts.min(0) - 0.5, pts.max(0) + 0.5
                foot.append((X > lo_b[0]) & (X < hi_b[0]) & (Y > lo_b[1]) & (Y < hi_b[1]))
            for Ld in lights:                                         # shadows of the boxes
                blocked = np.zeros(len(X), bool)
                for b, fm in zip(scene["boxes"], foot):
                    if not fm.any():
                        continue
                    n_ = int(fm.sum())
                    tb, _, _ = _box_hit(b, (X[fm], Y[fm], np.zeros(n_, np.float32)),
                                        tuple(np.full(n_, v, np.float32) for v in Ld), solid_only=True)
                    blocked[fm] |= np.isfinite(tb)
                lit += ~blocked
            lit /= len(lights)
            c2 *= (AMB + (top_shade - AMB) * lit)[:, None]
            col[top] = c2
            lab[top] = lt
            out[m] = col
        elif kind == "panel":
            ax, sd = info[0][m], info[1][m]
            front = (ax == 1) & (sd < 0)
            col = np.empty((len(tm), 3), np.float32)
            col[:] = _lin(scene["panel_rgb"]) * (AMB + DIF * 0.6)
            X, Z = P[0][front] - scene["panel"]["x"], P[2][front]
            sz = 0.5 * (sx + sy)                       # same shrink model as Target: heights about the table
            blk = tex.black("panel", X / sx, -PT + (Z + PT) / sz)
            c2 = np.empty((len(X), 3), np.float32)
            c2[:] = _lin(scene["panel_rgb"])
            c2[blk] = _lin(scene["black_rgb"])
            col[front] = c2 * (AMB + DIF * max(0.0, -L[1]))
            lab[front] = 1 + blk
            out[m] = col
        else:
            b, f, wn = info
            nrm = _face_normal(b, f, wn, m)
            shade = AMB + DIF * np.clip(nrm @ L, 0, None)
            shade = np.where(f[m] == 6, shade * 0.7, shade)
            out[m] = _lin(b["rgb"])[None, :] * shade[:, None]
            lab = f[m].astype(np.int16)
        label[m] = k * 16 + lab
    return out, label


def render_photo(scene: dict, cam: Camera, R, t, ss: int = 8, blur_px: float = 0.8, noise: float = 1.5,
                 seed: int = 0, jpeg_quality: int | None = None) -> np.ndarray:
    """Ray-trace a synthetic photo (BGR uint8) of the kit through the camera model.

    One ray per pixel first; every pixel whose surface label differs from a neighbour's
    (code cells, object and card edges) is then re-rendered with ss x ss rays, so edges
    are anti-aliased to ~1/ss px. Optical blur and noise are applied in linear light,
    then the image is sRGB-encoded (and optionally JPEG-compressed)."""
    W, H = cam.size
    C = -np.asarray(R).T @ np.asarray(t, float).ravel()
    tex = _Tex(scene["target"], scene["bleed"])
    step = 8
    gx = np.arange(-2 * step, W + 3 * step, step, dtype=np.float64)
    gy = np.arange(-2 * step, H + 3 * step, step, dtype=np.float64)
    grid = np.stack(np.meshgrid(gx, gy), -1).reshape(-1, 2)
    und = undistort_norm(grid, cam).reshape(len(gy), len(gx), 2)
    Rm = np.asarray(R)

    def ray_dirs(u, v):
        """Ray directions in T for pixel positions (exact bilinear interpolation of an
        undistortion grid: distortion is smooth, the error is < 0.001 px)."""
        fx, fy = (u - gx[0]) / step, (v - gy[0]) / step
        jx, iy = np.floor(fx).astype(np.int32), np.floor(fy).astype(np.int32)
        wx, wy = fx - jx, fy - iy
        xy = []
        for ch in range(2):
            g = und[..., ch]
            xy.append(((g[iy, jx] * (1 - wx) + g[iy, jx + 1] * wx) * (1 - wy)
                       + (g[iy + 1, jx] * (1 - wx) + g[iy + 1, jx + 1] * wx) * wy).astype(np.float32))
        return tuple((Rm[0, i] * xy[0] + Rm[1, i] * xy[1] + Rm[2, i]).astype(np.float32) for i in range(3))

    lin = np.empty((H, W, 3), np.float32)
    lab = np.empty((H, W), np.int16)
    tile = max(8, 2_000_000 // W)
    us = np.arange(W, dtype=np.float64)
    for y0 in range(0, H, tile):
        y1 = min(H, y0 + tile)
        U, V = np.meshgrid(us, np.arange(y0, y1, dtype=np.float64))
        lin[y0:y1], lab[y0:y1] = _trace(scene, tex, C, ray_dirs(U, V))
    edge = np.zeros((H, W), bool)
    edge[:, 1:] |= lab[:, 1:] != lab[:, :-1]
    edge[1:, :] |= lab[1:, :] != lab[:-1, :]
    edge = cv2.dilate(edge.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    ys, xs = np.nonzero(edge)
    sub = (np.arange(ss) + 0.5) / ss - 0.5
    su, sv = [a.ravel() for a in np.meshgrid(sub, sub)]
    chunk = max(1, 3_000_000 // (ss * ss))
    for k0 in range(0, len(ys), chunk):
        yy, xx = ys[k0:k0 + chunk], xs[k0:k0 + chunk]
        U = xx[:, None] + su[None, :]
        V = yy[:, None] + sv[None, :]
        col, _ = _trace(scene, tex, C, ray_dirs(U, V))
        lin[yy, xx] = col.mean(1)
    if blur_px > 0:
        lin = cv2.GaussianBlur(lin, (0, 0), blur_px)
    img = linear_to_srgb_u8(lin).astype(np.float32)
    rng = np.random.default_rng(seed)
    if noise > 0:
        img += rng.normal(0, noise, img.shape).astype(np.float32)
    rgb = np.clip(img + 0.5, 0, 255).astype(np.uint8)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    if jpeg_quality:
        ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)])
        bgr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    return bgr


def box_truth(box) -> dict:
    """Ground-truth footprint corners and hole centre of a synthetic box, in T."""
    cx, cy = box["centre"]
    L, Wd, Hh = box["size"]
    a = math.radians(box.get("angle", 0.0))
    ca, sa = math.cos(a), math.sin(a)
    loc = np.array([[-L / 2, -Wd / 2], [L / 2, -Wd / 2], [L / 2, Wd / 2], [-L / 2, Wd / 2]])
    corners = np.c_[cx + loc[:, 0] * ca - loc[:, 1] * sa, cy + loc[:, 0] * sa + loc[:, 1] * ca]
    out = {"corners": corners, "L": L, "W": Wd, "H": Hh, "angle": box.get("angle", 0.0)}
    if box.get("hole"):
        hx, hy = box["hole"]["at"]
        out["hole_centre"] = np.array([cx + hx * ca - hy * sa, cy + hx * sa + hy * ca])
        out["hole_d"] = box["hole"]["d"]
    return out


def _synthetic_plate_target(target: Target, scene: dict, use_scale: bool) -> Target:
    return Target(target.data, scene["plate_scale"] if use_scale else (1.0, 1.0), target.source)


_RENDER_CACHE: dict = {}


def run_case_topdown(target_data: dict, scale=1.0, ss=8, method="bleed", seed=1, cam_override=None,
                     scene_kw=None, prism=True, measure=True, log=None) -> dict:
    """Top-down at ~205 mm, as in the rig: pose and box footprint against the truth."""
    cam = synth_camera(scale)
    scene = default_scene(target_data, **(scene_kw or {}))
    R, t = look_at((84.0, 92.0, 205.0), (89.5, 87.0, 0.0), up=(0, 1, 0), roll_deg=1.0)
    key = (scale, repr(scene_kw), seed, ss)
    if key not in _RENDER_CACHE:
        _RENDER_CACHE[key] = render_photo(scene, cam, R, t, ss=ss, seed=seed, jpeg_quality=92)
    img = _RENDER_CACHE[key]
    photo = Photo("synthetic-topdown", img, 1, {"focal_35mm": 24.0})
    target = Target(target_data, scene["plate_scale"], "synthetic")
    warnings: list = []
    use_cam = cam if cam_override is None else cam_override.for_size(photo.size, warnings)
    pp = solve_photo(photo, use_cam, target, method, 4, warnings)
    C_true = -R.T @ t
    out = {"camera_error_mm": (pp.plate.C - C_true).tolist(), "height_error_mm": float(pp.plate.C[2] - C_true[2]),
           "markers_used": len(pp.plate.used), "rms_px": pp.plate.rms_px, "bleed_mm": pp.plate.bleed_mm,
           "photo": photo, "pp": pp, "target": target}
    if measure:
        b = scene["boxes"][0]
        truth = box_truth(b)
        res = measure_photo(pp, target, b["size"][2], prism=prism)
        out.update(_score_box(res, truth))
        out["measure"] = res
    return out


def _score_box(res, truth) -> dict:
    if not res["objects"]:
        return {"found": False}
    o = res["objects"][0]
    r = o["edge_fit_rect"] or o["min_area_rect"]
    mr = o["min_area_rect"]
    sc = {"found": True, "n_objects": len(res["objects"]),
          "length_error_mm": r["length_mm"] - truth["L"], "width_error_mm": r["width_mm"] - truth["W"],
          "minrect_length_error_mm": mr["length_mm"] - truth["L"], "minrect_width_error_mm": mr["width_mm"] - truth["W"],
          "centre_error_mm": float(np.linalg.norm(np.array(mr["centre_mm"]) - truth["corners"].mean(0))),
          "angle_error_deg": ((mr["angle_deg"] - truth["angle"] + 90) % 180) - 90}
    if "hole_centre" in truth:
        if o["holes"]:
            h = o["holes"][0]
            sc["hole_d_error_mm"] = h["diameter_mm"] - truth["hole_d"]
            sc["hole_centre_error_mm"] = float(np.linalg.norm(np.array(h["centre_mm"]) - truth["hole_centre"]))
        else:
            sc["hole_d_error_mm"] = float("nan")
            sc["hole_centre_error_mm"] = float("nan")
    return sc


OBLIQUE_VIEWS = ((30.0, -100.0, 330.0, 2.0), (45.0, -30.0, 300.0, -4.0), (60.0, -150.0, 290.0, 6.0),
                 (45.0, 150.0, 310.0, 0.0))


def run_case_obliques(target_data: dict, scale=1.0, ss=8, method="bleed", noise_px=0.3, seed=2,
                      views=OBLIQUE_VIEWS) -> dict:
    """Oblique views at 30-60 deg: pose, triangulated box-top corners, single-view height."""
    cam = synth_camera(scale)
    scene = default_scene(target_data)
    target = Target(target_data, scene["plate_scale"], "synthetic")
    b = scene["boxes"][0]
    truth = box_truth(b)
    tops = np.c_[truth["corners"], np.full(4, b["size"][2])]
    bottoms = np.c_[truth["corners"], np.zeros(4)]
    rng = np.random.default_rng(seed)
    poses, cam_err = [], []
    for k, (el, az, dist, roll) in enumerate(views):
        Cc = orbit((86.5, 89.0, 0.0), el, az, dist)
        R, t = look_at(Cc, (86.5, 92.0, 0.0), roll_deg=roll)
        img = render_photo(scene, cam, R, t, ss=ss, seed=seed + k)
        photo = Photo(f"synthetic-oblique-{el:.0f}-{az:.0f}", img, 1, {})
        pp = solve_photo(photo, cam, target, method, 4, [])
        poses.append((R, t, pp))
        cam_err.append(float(np.linalg.norm(pp.plate.C - Cc)))

    tri_err, tri_xy = [], []
    for k in range(4):                     # box-top corners are seen from any camera above the box
        obs = []
        for R, t, pp in poses:
            uv = project(tops[k][None], R, t, cam)[0] + rng.normal(0, noise_px, 2)
            obs.append((pp.plate.R, pp.plate.t, pp.cam, uv))
        X, res, miss = triangulate_point(obs)
        tri_err.append(float(X[2] - tops[k][2]))
        tri_xy.append(float(np.linalg.norm(X[:2] - tops[k][:2])))
    # single-view heights: every vertical edge whose foot is seen in a view
    hv = []
    a = math.radians(b["angle"])
    ex, ey = np.array([math.cos(a), math.sin(a)]), np.array([-math.sin(a), math.cos(a)])
    signs = [(-1, -1), (1, -1), (1, 1), (-1, 1)]          # box_truth corner order
    for R, t, pp in poses:
        Cc = -R.T @ t
        for k in range(4):
            to_c = Cc[:2] - truth["corners"][k]
            n1, n2 = signs[k][0] * ex, signs[k][1] * ey      # the two side faces meeting at this edge
            if np.dot(n1, to_c) <= 0 and np.dot(n2, to_c) <= 0:
                continue          # both faces turned away: the vertical edge and its foot are hidden
            ub = project(bottoms[k][None], R, t, cam)[0] + rng.normal(0, noise_px, 2)
            ut = project(tops[k][None], R, t, cam)[0] + rng.normal(0, noise_px, 2)
            _, _, h, miss = height_from_pair(pp.plate.R, pp.plate.t, pp.cam, ub, ut)
            hv.append(h - b["size"][2])
    return {"camera_error_mm": cam_err, "tri_height_error_mm": tri_err, "tri_xy_error_mm": tri_xy,
            "single_view_height_error_mm": hv, "markers_used": [len(p[2].plate.used) for p in poses],
            "rms_px": [p[2].plate.rms_px for p in poses], "poses": poses}


def run_case_panel(target_data: dict, scale=1.0, ss=8, method="bleed", seed=5, noise_px=0.3) -> dict:
    """Back panel 6 mm off-centre: offset from a 20 deg view; level view from the panel alone."""
    cam = synth_camera(scale)
    sx, sy = 0.9970, 0.9965
    box = {"centre": (86.5, 120.0), "size": (40.0, 25.0, 10.0), "angle": 0.0, "rgb": (62, 64, 68)}
    scene = default_scene(target_data, boxes=[box], panel={"x": 6.0, "y": 178.0 * sy + 0.4})
    target = Target(target_data, (sx, sy), "synthetic")
    out = {}
    R, t = look_at(orbit((86.5, 120.0, 15.0), 20.0, -90.0, 330.0), (86.5, 130.0, 15.0))
    img = render_photo(scene, cam, R, t, ss=ss, seed=seed)
    pp = solve_photo(Photo("synthetic-panel-20deg", img, 1, {}), cam, target, method, 4, [])
    out["offset_view_plate_markers"] = len(pp.plate.used) if pp.plate else 0
    out["offset_view_panel_markers"] = len(pp.panel.used) if pp.panel else 0
    if pp.panel_in_T is not None:
        out["panel_x_offset_error_mm"] = float(pp.panel_in_T[1][0] - 6.0)
        Rp, tp = pp.panel_in_T
        face_T = Rp @ np.array([0, 178.0 * sy, 0]) + tp
        out["panel_face_y_error_mm"] = float(face_T[1] - scene["panel"]["y"])
    # level view: the plate codes are edge-on, so only the panel gives the pose
    Cl = np.array([86.5, -260.0, 8.0])
    R2, t2 = look_at(Cl, (86.5, 178.0, 8.0))
    img2 = render_photo(scene, cam, R2, t2, ss=ss, seed=seed + 1)
    pp2 = solve_photo(Photo("synthetic-panel-level", img2, 1, {}), cam, target, method, 4, [], need_plate=False)
    out["level_view_plate_markers"] = len(pp2.plate.used) if pp2.plate else 0
    out["level_view_panel_markers"] = len(pp2.panel.used) if pp2.panel else 0
    rng = np.random.default_rng(seed)
    yf = box["centre"][1] - box["size"][1] / 2
    errs = []
    pose = pp2.main
    for x in (box["centre"][0] - 20, box["centre"][0] + 20):
        for z in (0.0, 10.0):
            uv = project(np.array([[x, yf, z]]), R2, t2, cam)[0] + rng.normal(0, noise_px, 2)
            # the panel frame is the plate frame shifted by the panel offset (x) and its y position
            X = backproject_plane(uv[None], pose.R, pose.t, cam, (0, 1, 0), yf)[0]
            errs.append(float(X[2] - z))
    out["level_view_edge_z_error_mm"] = errs
    out["pp_offset"], out["pp_level"], out["scene"], out["cam"] = pp, pp2, scene, cam
    return out


CLOSEUP_OFFSET = (0.21, -0.17, 0.08)     # the card's (dx, dy) mm and rotation (deg) in the window


def _closeup_scene(target_data: dict, offset=CLOSEUP_OFFSET):
    box = {"centre": (92.0, 84.0), "size": (12.0, 8.0, 4.0), "angle": 15.0, "rgb": (50, 52, 55)}
    return default_scene(target_data, boxes=[box], card="closeup", card_offset=offset), box


def _to_card_frame(P, target: Target, offset):
    """True T coordinates -> the close-up card's frame K (undo its offset and rotation)."""
    P = np.atleast_2d(np.asarray(P, float)).copy()
    c = target.board_centre[:2]
    dx, dy, rot = offset
    a = math.radians(-rot)
    Rm = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    P[:, :2] = (P[:, :2] - c - [dx, dy]) @ Rm.T + c
    return P


CLOSEUP_VIEWS = (("top-down 90 mm", (88.5, 86.0, 90.0), (86.5, 89.0, 0.0), (0, 1, 0), 3.0),
                 ("oblique 60 deg 90 mm", None, (88.0, 88.0, 0.0), (0, 0, 1), -2.0))


def run_case_closeup(target_data: dict, scale=1.0, ss=8, seed=11, noise_px=0.3) -> dict:
    """Close-ups with only the close-up card's codes in view: card pose, card-plane points,
    triangulated and single-view heights of a 12 x 8 x 4 mm part, pose-method comparison."""
    cam = synth_camera(scale)
    scene, box = _closeup_scene(target_data)
    target = Target(target_data, scene["plate_scale"], "synthetic")
    off = scene["card_offset"]
    rng = np.random.default_rng(seed)
    truth = box_truth(box)
    tops = np.c_[truth["corners"], np.full(4, box["size"][2])]
    out = {"views": []}
    poses = []
    for k, (name, C, P, up, roll) in enumerate(CLOSEUP_VIEWS):
        C = orbit(P, 60.0, -115.0, 90.0) if C is None else C
        R, t = look_at(C, P, up=up, roll_deg=roll)
        img = render_photo(scene, cam, R, t, ss=ss, blur_px=1.2, seed=seed + k, jpeg_quality=92)
        photo = Photo(f"synthetic-closeup-{k}", img, 1, {})
        pp = solve_photo(photo, cam, target, "bleed", 4, [], need_plate=False)
        C_K = _to_card_frame(-R.T @ t, target, off)[0]
        v = {"name": name, "frame_markers": len(pp.plate.used) if pp.plate else 0,
             "card_markers": len(pp.card.used), "saddles": len(pp.card.saddles_used),
             "main_body": pp.main.body, "camera_error_mm": (pp.card.C - C_K).tolist(),
             "camera_height_mm": float(C_K[2]), "rms_px": pp.card.rms_px, "saddle_rms_px": pp.card.saddle_rms_px}
        # pose methods compared on the same detections
        gray = photo.gray
        si, suv = detect_saddles(_SRGB_LUT[gray], pp.dets, target, cam)
        cmp_ = {}
        for label, meth, sad in (("markers+bleed", "bleed", False), ("saddles only", "saddles", True),
                                 ("markers+bleed+saddles", "bleed", True)):
            q = solve_pose(pp.dets, target, cam, "closeup_card", meth, 4, (si, suv) if sad else None)
            cmp_[label] = float(np.linalg.norm(q.C - C_K))
        v["method_camera_error_mm"] = cmp_
        # points on the card plane, away from the part: picked pixels with noise -> plane z = 0
        pts = []
        while len(pts) < 8:
            q = np.array([rng.uniform(40, 133), rng.uniform(45, 133), 0.0])
            if np.abs(q[:2] - box["centre"]).max() < 12:
                continue
            uv = project(q[None], R, t, cam)[0]
            if np.all(np.isfinite(uv)) and 10 < uv[0] < cam.size[0] - 10 and 10 < uv[1] < cam.size[1] - 10:
                pts.append(q)
        pts = np.array(pts)
        uv = project(pts, R, t, cam) + rng.normal(0, noise_px, (len(pts), 2))
        got = backproject_plane(uv, pp.card.R, pp.card.t, cam, (0, 0, 1), 0.0)
        v["card_plane_point_error_mm"] = np.linalg.norm(got[:, :2] - _to_card_frame(pts, target, off)[:, :2],
                                                        axis=1).tolist()
        out["views"].append(v)
        poses.append((R, t, pp))
    tri = []
    for k in range(4):
        obs = [(pp.card.R, pp.card.t, cam, project(tops[k][None], R, t, cam)[0] + rng.normal(0, noise_px, 2))
               for R, t, pp in poses]
        X, _, _ = triangulate_point(obs)
        tri.append((X - _to_card_frame(tops[k], target, off)[0]).tolist())
    out["triangulated_top_error_mm"] = tri
    hv = []
    R, t, pp = poses[1]
    Cc = -R.T @ t
    a = math.radians(box["angle"])
    ex, ey = np.array([math.cos(a), math.sin(a)]), np.array([-math.sin(a), math.cos(a)])
    for k, (sx_, sy_) in enumerate([(-1, -1), (1, -1), (1, 1), (-1, 1)]):
        to_c = Cc[:2] - truth["corners"][k]
        if np.dot(sx_ * ex, to_c) <= 0 and np.dot(sy_ * ey, to_c) <= 0:
            continue
        ub = project(np.r_[truth["corners"][k], 0.0][None], R, t, cam)[0] + rng.normal(0, noise_px, 2)
        ut = project(tops[k][None], R, t, cam)[0] + rng.normal(0, noise_px, 2)
        hv.append(height_from_pair(pp.card.R, pp.card.t, cam, ub, ut)[2] - box["size"][2])
    out["single_view_height_error_mm"] = hv
    out["poses"] = poses
    return out


def run_case_card_offset(target_data: dict, scale=1.0, ss=8, seed=13) -> dict:
    """Frame-level top-down with the close-up card in the window, offset in its play."""
    cam = synth_camera(scale)
    scene, _ = _closeup_scene(target_data)
    target = Target(target_data, scene["plate_scale"], "synthetic")
    R, t = look_at((84.0, 92.0, 205.0), (89.5, 87.0, 0.0), up=(0, 1, 0), roll_deg=1.0)
    img = render_photo(scene, cam, R, t, ss=ss, seed=seed, jpeg_quality=92)
    pp = solve_photo(Photo("synthetic-closeup-in-frame", img, 1, {}), cam, target, "bleed", 4, [])
    ct = pp.card_in_T or {}
    dx, dy, rot = scene["card_offset"]
    refused = False
    try:
        measure_photo(pp, target, 0.0)
    except FBError:
        refused = True
    return {"dx_error_mm": ct.get("dx_mm", float("nan")) - dx, "dy_error_mm": ct.get("dy_mm", float("nan")) - dy,
            "rotation_error_deg": ct.get("rotation_deg", float("nan")) - rot, "fit_rms_mm": ct.get("fit_rms_mm"),
            "points": ct.get("points"), "measure_refused": refused, "pp": pp}


def run_case_calibration(target_data: dict, scale=0.5, ss=8, n_views=12, seed=7, log=None, closeup=False) -> dict:
    """Calibrate from synthetic views of the frame (or, closeup=True, of the close-up card
    only, 80-130 mm away, as for a close-focus lens) and compare with the true camera."""
    cam = synth_camera(scale)
    scene = _closeup_scene(target_data, (0.0, 0.0, 0.0))[0] if closeup else default_scene(target_data)
    scene["boxes"] = []
    target = Target(target_data, scene["plate_scale"], "synthetic")
    rng = np.random.default_rng(seed)
    views = []
    rough = Camera(np.array([[0.55 * math.hypot(*cam.size), 0, (cam.size[0] - 1) / 2],
                             [0, 0.55 * math.hypot(*cam.size), (cam.size[1] - 1) / 2], [0, 0, 1]]),
                   np.zeros(5), cam.size, "rough", False)
    for k in range(n_views):
        el = 40 + 45 * (k % 6) / 5
        az = -90 + 360 * k / n_views + rng.uniform(-15, 15)
        dist = rng.uniform(80, 130) if closeup else rng.uniform(210, 300)
        spread = 15 if closeup else 25
        look = (86.5 + rng.uniform(-spread, spread), 89 + rng.uniform(-spread, spread), 0)
        R, t = look_at(orbit(look, el, az, dist), look, up=(0, 1, 0) if el > 80 else (0, 0, 1),
                       roll_deg=rng.uniform(-30, 30))
        img = render_photo(scene, cam, R, t, ss=ss, seed=seed + k)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        dets = detect_markers(gray, dictionary=target.dictionary)
        views.append({"name": f"cal{k:02d}", "dets": dets, "saddles": detect_saddles(_SRGB_LUT[gray], dets, target, rough)})
    res = calibrate_from_detections(views, cam.size, target, True, 8, [], log=log or (lambda *a: None))
    K = res["K"]
    return {"fx_rel_error": float(K[0, 0] / cam.K[0, 0] - 1), "fy_rel_error": float(K[1, 1] / cam.K[1, 1] - 1),
            "cx_error_px": float(K[0, 2] - cam.K[0, 2]), "cy_error_px": float(K[1, 2] - cam.K[1, 2]),
            "k1_error": float(res["dist"][0] - cam.dist[0]), "k2_error": float(res["dist"][1] - cam.dist[1]),
            "rms_px": res["rms_px"], "bleed_mm": res["bleed_mm"], "size": cam.size,
            "bodies": sorted({v["body"] for v in res["per_view"]}), "n_views": len(res["per_view"]),
            "camera": Camera(K, res["dist"], cam.size, "synthetic calibration", True), "true": cam}


def check_dictionary(target_data: dict, photo_target_path: Path | None = None) -> dict:
    """(a) The target JSON is self-consistent (corners, ids, close-up saddles); OpenCV's
    DICT_4X4_100 starts with DICT_4X4_50 byte for byte (the frame and panel were designed
    with the 50-id set); photo_target.py's bit table and black cells (what is printed)
    equal OpenCV's markers; and the JSON equals photo_target.layout()."""
    out = {"dictionary": target_data.get("dictionary"), "json_corner_max_error_mm": 0.0, "ids_unique": True,
           "bits_checked": 0, "bits_mismatched": [], "photo_target": None, "json_matches_module": None}
    ids = [m["id"] for m in target_data["markers"]]
    out["ids_unique"] = len(ids) == len(set(ids))
    for m in target_data["markers"]:
        c, up, n = (np.array(m[k], float) for k in ("centre", "up", "normal"))
        right = np.cross(up, n)
        h = m["size"] / 2
        exp = [c - right * h + up * h, c + right * h + up * h, c + right * h - up * h, c - right * h - up * h]
        out["json_corner_max_error_mm"] = max(out["json_corner_max_error_mm"],
                                              float(np.abs(np.array(exp) - np.array(m["corners"])).max()))
    d50 = ARUCO.getPredefinedDictionary(ARUCO.DICT_4X4_50)
    d100 = ARUCO.getPredefinedDictionary(ARUCO.DICT_4X4_100)
    out["dict100_prefix_is_dict50"] = bool(np.array_equal(d100.bytesList[:50], d50.bytesList))
    dic = aruco_dictionary(target_data.get("dictionary", "DICT_4X4_50"))
    out["max_id_in_dictionary"] = bool(max(ids) < dic.bytesList.shape[0])
    cu = target_data.get("closeup_card")
    if cu:
        n, sq = cu["squares"], cu["square"]
        ox, oy = cu["origin_back_left"][:2]
        exp = np.array([[ox + c * sq, oy - r * sq] for r in range(1, n) for c in range(1, n)])
        out["closeup_saddle_max_error_mm"] = float(np.abs(exp - np.array(cu["saddle_points"])[:, :2]).max())
        # every close-up marker sits centred in a white square
        cm = [m for m in target_data["markers"] if m["on"] == "closeup_card"]
        worst = 0.0
        for m in cm:
            cx, cy = m["centre"][:2]
            c_, r_ = (cx - ox) / sq - 0.5, (oy - cy) / sq - 0.5
            worst = max(worst, abs(c_ - round(c_)), abs(r_ - round(r_)))
            if (round(c_) + round(r_)) % 2 == 0:
                worst = max(worst, 1.0)
        out["closeup_markers_in_white_squares"] = worst < 1e-6
    if photo_target_path is not None and Path(photo_target_path).exists():
        spec = importlib.util.spec_from_file_location("photo_target", photo_target_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        table = getattr(mod, "ARUCO_4X4_100", None) or mod.ARUCO_4X4_50
        for i, bits in enumerate(table):
            img = ARUCO.generateImageMarker(dic, i, 6, borderBits=1)
            cv_bits = "".join("1" if img[r, c] > 127 else "0" for r in range(1, 5) for c in range(1, 5))
            out["bits_checked"] += 1
            if cv_bits != bits:
                out["bits_mismatched"].append(i)
            if i in ids:              # the module's printed black cells equal OpenCV's
                blk = {(r, c) for r in range(6) for c in range(6) if img[r, c] < 128}
                if set(map(tuple, mod.black_cells(i))) != blk:
                    out["bits_mismatched"].append(i)
        out["bits_needed"] = max(ids) + 1
        out["json_matches_module"] = bool(json.loads(json.dumps(mod.layout())) == target_data)
        out["photo_target"] = str(photo_target_path)
    return out


def _fmt(v, nd=3):
    return "n/a" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f"{v:+.{nd}f}"


def cmd_selftest(args):
    t0 = time.time()
    photo_target = Path(args.photo_target) if args.photo_target else None
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        photo_out = out_dir / "synthetic_topdown.jpg"
        overlay_out = out_dir / "synthetic_topdown.measure.png"
        top_out = out_dir / "synthetic_topdown.measure_top.png"
        report_out = out_dir / "selftest_report.json"
        _check_output_paths(args, (photo_out, overlay_out, top_out, report_out), photo_target)
    target = load_target(args.target, None)
    td = target.data
    quick = args.quick
    scale = 1 / 3 if quick else 1.0
    tolf = 3.0 if quick else 1.0          # quick mode works at 1/3 resolution: looser by 3x
    checks = []

    def check(name, value, tol, note=""):
        vals = np.atleast_1d(np.asarray(value, float))
        worst = float(np.nanmax(np.abs(vals))) if vals.size and np.isfinite(vals).any() else float("nan")
        ok = bool(np.isfinite(worst) and worst <= tol)
        checks.append({"check": name, "worst_abs": worst, "tolerance": tol, "pass": ok, "values": vals.tolist(),
                       "note": note})
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: worst {worst:.4f} (tolerance {tol:g}) {note}")
        return ok

    print("(a) dictionary and target geometry")
    dic = check_dictionary(td, photo_target)
    check("JSON corners from centre/up/normal/size", dic["json_corner_max_error_mm"], 1e-3, "mm")
    checks.append({"check": "marker ids unique", "pass": dic["ids_unique"]})
    print(f"  [{'PASS' if dic['ids_unique'] else 'FAIL'}] marker ids unique")
    for name, key in (("DICT_4X4_100 ids 0-49 identical to DICT_4X4_50", "dict100_prefix_is_dict50"),
                      (f"all marker ids exist in {dic['dictionary']}", "max_id_in_dictionary"),
                      ("close-up markers centred in white squares", "closeup_markers_in_white_squares")):
        if key in dic:
            checks.append({"check": name, "pass": bool(dic[key])})
            print(f"  [{'PASS' if dic[key] else 'FAIL'}] {name}")
    if "closeup_saddle_max_error_mm" in dic:
        check("close-up saddle points from origin/square", dic["closeup_saddle_max_error_mm"], 1e-3, "mm")
    if dic["photo_target"]:
        ok = not dic["bits_mismatched"] and dic["bits_checked"] >= dic["bits_needed"]
        checks.append({"check": f"photo_target bit table == OpenCV {dic['dictionary']}", "pass": ok,
                       "mismatched": dic["bits_mismatched"]})
        print(f"  [{'PASS' if ok else 'FAIL'}] photo_target bit table and black_cells match OpenCV {dic['dictionary']} "
              f"({dic['bits_checked']} ids, mismatched {dic['bits_mismatched']})")
        checks.append({"check": "target JSON == photo_target.layout()", "pass": dic["json_matches_module"]})
        print(f"  [{'PASS' if dic['json_matches_module'] else 'FAIL'}] target JSON equals photo_target.layout()")
    else:
        print("  [SKIP] source-generator comparison (provide a trusted script with --photo-target)")
        checks.append({"check": "photo_target bit table", "pass": None, "note": "not found"})

    print(f"(b) synthetic photos at {synth_camera(scale).size[0]}x{synth_camera(scale).size[1]}"
          f" ({'quick, 1/3 resolution' if quick else 'full iPhone resolution'})")
    report = {"dictionary": dic}
    # pose methods compared on the top-down view (with 0.08 mm print bleed)
    print("  top-down, 205 mm, print bleed +0.08 mm, PLA shrink 0.30/0.35 %:")
    td_res = {}
    for m in FRAME_METHODS:
        r = run_case_topdown(td, scale, method=m, measure=(m == "bleed"))
        td_res[m] = r
        print(f"    pose method {m:8s}: camera error {np.round(r['camera_error_mm'], 3).tolist()} mm, "
              f"rms {r['rms_px']:.3f} px, {r['markers_used']} markers, bleed {r['bleed_mm']:+.3f}")
    r = td_res["bleed"]
    report["topdown"] = {m: {k: v for k, v in x.items() if k not in ("photo", "pp", "target", "measure")}
                         for m, x in td_res.items()}
    check("top-down camera height error (bleed method)", r["height_error_mm"], 0.5 * tolf, "mm")
    check("top-down camera position error", r["camera_error_mm"], 1.0 * tolf, "mm")
    check("top-down box length/width (prism --height 10, edge fit)",
          [r["length_error_mm"], r["width_error_mm"]], 0.1 * tolf, "mm")
    check("top-down box min-area rect", [r["minrect_length_error_mm"], r["minrect_width_error_mm"]], 0.15 * tolf, "mm")
    check("top-down box centre", r["centre_error_mm"], 0.1 * tolf, "mm")
    check("top-down hole diameter (8 mm)", r["hole_d_error_mm"], 0.15 * tolf, "mm")
    check("top-down hole centre", r["hole_centre_error_mm"], 0.15 * tolf, "mm")
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(photo_out), r["photo"].image, [cv2.IMWRITE_JPEG_QUALITY, 92])
        view, top = draw_measure_overlays(r["pp"], r["target"], r["measure"], 10.0, True, 0.0)
        save_png(overlay_out, view)
        save_png(top_out, top)
    # the same photo measured on the single top plane (to show why prism mode exists)
    rp = run_case_topdown(td, scale, prism=False)
    print(f"    same photo, --z 10 (single plane, near-side walls included): length {_fmt(rp['length_error_mm'])}, "
          f"width {_fmt(rp['width_error_mm'])} mm")
    report["topdown_single_plane"] = {k: v for k, v in rp.items() if k not in ("photo", "pp", "target", "measure")}
    # rectified image check: markers found in the rectified z=0 image sit where T says
    rr = rectify_check(r["pp"], r["target"], 10.0)
    check("rectified z=0 image: marker corners vs T", rr, 0.1 * tolf, "mm")
    report["rectify_marker_error_mm"] = rr
    # occlusion: a flat board covering part of the right-hand code column
    occ = {"centre": (160.0, 75.0), "size": (34.0, 110.0, 2.0), "angle": 4.0, "rgb": (30, 110, 60)}
    b0 = default_scene(td)["boxes"][0]
    ro = run_case_topdown(td, scale, scene_kw={"boxes": [b0, occ]}, seed=3)
    print(f"    occluded right column: {ro['markers_used']} markers used, camera error "
          f"{np.round(ro['camera_error_mm'], 3).tolist()} mm, {ro.get('n_objects')} objects")
    check("occluded: camera height error", ro["height_error_mm"], 0.5 * tolf, "mm")
    check("occluded: box length/width", [ro["length_error_mm"], ro["width_error_mm"]], 0.1 * tolf, "mm")
    edge_flag = any(o["touches_card_edge"] for o in ro["measure"]["objects"])
    checks.append({"check": "occluder flagged as touching the card edge", "pass": edge_flag})
    print(f"  [{'PASS' if edge_flag else 'FAIL'}] occluder flagged as touching the card edge")
    report["occluded"] = {k: v for k, v in ro.items() if k not in ("photo", "pp", "target", "measure")}
    # EXIF fallback (no calibration): informative
    fw: list = []
    fb_cam = camera_from_exif(Photo("x", np.zeros((synth_camera(scale).size[1], synth_camera(scale).size[0], 3),
                                                  np.uint8), 1, {"focal_35mm": 24.0}), None, fw)
    rf = run_case_topdown(td, scale, cam_override=fb_cam)
    print(f"    EXIF fallback (24 mm equiv., no distortion model): height {rf['height_error_mm']:+.2f} mm, "
          f"length {_fmt(rf.get('length_error_mm'))}, width {_fmt(rf.get('width_error_mm'))} mm (informative)")
    report["exif_fallback"] = {k: v for k, v in rf.items() if k not in ("photo", "pp", "target", "measure")}

    print("  obliques (30/45/60/45 deg), corner pixels with 0.3 px noise:")
    ob = run_case_obliques(td, scale)
    print(f"    camera errors {np.round(ob['camera_error_mm'], 3).tolist()} mm, markers {ob['markers_used']}")
    check("oblique camera position error", ob["camera_error_mm"], 1.0 * tolf, "mm")
    check("triangulated box-top height (4 views)", ob["tri_height_error_mm"], 0.2 * tolf, "mm")
    check("triangulated box-top x/y", ob["tri_xy_error_mm"], 0.2 * tolf, "mm")
    check("single-view height (vertical edge, base on card)", ob["single_view_height_error_mm"], 0.3 * tolf, "mm")
    report["obliques"] = {k: v for k, v in ob.items() if k != "poses"}

    print("  back panel, offset 6 mm in x and 0.4 mm off the plate:")
    pn = run_case_panel(td, scale)
    print(f"    20 deg view: {pn['offset_view_plate_markers']} plate + {pn['offset_view_panel_markers']} panel markers; "
          f"level view: {pn['level_view_plate_markers']} plate + {pn['level_view_panel_markers']} panel markers")
    check("panel x offset (20 deg view)", pn.get("panel_x_offset_error_mm", float("nan")), 0.3 * tolf, "mm")
    check("panel face y (20 deg view)", pn.get("panel_face_y_error_mm", float("nan")), 0.5 * tolf, "mm")
    check("level side view: box front edge z on plane y (panel pose only)", pn["level_view_edge_z_error_mm"],
          0.2 * tolf, "mm")
    rpn = rectify_check(pn["pp_level"], Target(td, (0.997, 0.9965)), 10.0, body="panel")
    check("rectified panel plane: marker corners vs P", rpn, 0.15 * tolf, "mm")
    report["panel"] = {k: v for k, v in pn.items() if not k.startswith("pp_") and k not in ("scene", "cam")}
    report["panel"]["rectify_marker_error_mm"] = rpn

    print("  close-up card, ~90 mm away, only its codes in view (picked pixels with 0.3 px noise):")
    cu = run_case_closeup(td, scale)
    for v in cu["views"]:
        print(f"    {v['name']}: {v['card_markers']} card markers + {v['saddles']} saddles, {v['frame_markers']} frame "
              f"markers; camera error {np.round(v['camera_error_mm'], 4).tolist()} mm; pose method camera errors "
              + ", ".join(f"{k} {e:.4f}" for k, e in v["method_camera_error_mm"].items()))
    top_only = cu["views"][0]["frame_markers"] == 0
    checks.append({"check": "close-up top-down view sees no frame codes", "pass": top_only})
    print(f"  [{'PASS' if top_only else 'FAIL'}] close-up top-down view sees no frame codes")
    check("close-up camera position (card frame)", [np.linalg.norm(v["camera_error_mm"]) for v in cu["views"]],
          0.05 * tolf, "mm")
    check("close-up points on the card plane", sum((v["card_plane_point_error_mm"] for v in cu["views"]), []),
          0.03 * tolf, "mm")
    check("close-up triangulated part-top corners (2 views)",
          [np.linalg.norm(e) for e in cu["triangulated_top_error_mm"]], 0.05 * tolf, "mm")
    check("close-up single-view height (4 mm part)", cu["single_view_height_error_mm"], 0.1 * tolf, "mm")
    report["closeup"] = {k: v for k, v in cu.items() if k != "poses"}
    co = run_case_card_offset(td, scale)
    print(f"    frame view with the close-up card in the window: offset error dx {co['dx_error_mm']:+.4f}, "
          f"dy {co['dy_error_mm']:+.4f} mm, rotation {co['rotation_error_deg']:+.4f} deg ({co['points']} points)")
    check("close-up card offset in the window (dx, dy)", [co["dx_error_mm"], co["dy_error_mm"]], 0.03 * tolf, "mm")
    check("close-up card rotation in the window", co["rotation_error_deg"], 0.02 * tolf, "deg")
    checks.append({"check": "measure refuses the close-up card as a background", "pass": co["measure_refused"]})
    print(f"  [{'PASS' if co['measure_refused'] else 'FAIL'}] measure refuses the close-up card as a background")
    report["card_offset"] = {k: v for k, v in co.items() if k != "pp"}

    print("  calibration from 12 synthetic views (half resolution):")
    cal = run_case_calibration(td, 0.5 if not quick else 1 / 3, n_views=12)
    print(f"    fx {100 * cal['fx_rel_error']:+.3f}%, fy {100 * cal['fy_rel_error']:+.3f}%, cx {cal['cx_error_px']:+.2f} px,"
          f" cy {cal['cy_error_px']:+.2f} px, k1 {cal['k1_error']:+.4f}, rms {cal['rms_px']:.3f} px,"
          f" bleed {cal['bleed_mm']:+.3f} mm")
    check("calibrated fx, fy (relative)", [cal["fx_rel_error"], cal["fy_rel_error"]], 0.003 * tolf)
    check("calibrated principal point (px at calibration size)", [cal["cx_error_px"], cal["cy_error_px"]],
          0.004 * cal["size"][0] * tolf)
    check("calibrated k1", cal["k1_error"], 0.01 * tolf)
    rc = run_case_topdown(td, scale, cam_override=cal["camera"])
    print(f"    top-down with that calibration (scaled to the photo): height {rc['height_error_mm']:+.3f} mm, "
          f"length {_fmt(rc.get('length_error_mm'))}, width {_fmt(rc.get('width_error_mm'))} mm")
    check("top-down with the synthetic calibration: box length/width", [rc["length_error_mm"], rc["width_error_mm"]],
          0.15 * tolf, "mm")
    check("top-down with the synthetic calibration: camera height", rc["height_error_mm"], 1.5 * tolf, "mm")
    report["calibration"] = {k: v for k, v in cal.items() if k not in ("camera", "true")}
    print("  calibration from 10 close-up card views only (80-130 mm, as for a close-focus lens):")
    calc = run_case_calibration(td, 0.5 if not quick else 1 / 3, n_views=10, seed=21, closeup=True)
    print(f"    {calc['n_views']} views ({', '.join(calc['bodies'])}): fx {100 * calc['fx_rel_error']:+.3f}%, "
          f"fy {100 * calc['fy_rel_error']:+.3f}%, cx {calc['cx_error_px']:+.2f} px, cy {calc['cy_error_px']:+.2f} px, "
          f"k1 {calc['k1_error']:+.4f}, rms {calc['rms_px']:.3f} px")
    check("close-up calibration fx, fy (relative)", [calc["fx_rel_error"], calc["fy_rel_error"]], 0.003 * tolf)
    check("close-up calibration principal point", [calc["cx_error_px"], calc["cy_error_px"]],
          0.004 * calc["size"][0] * tolf, "px")
    check("close-up calibration k1", calc["k1_error"], 0.01 * tolf)
    report["calibration_closeup"] = {k: v for k, v in calc.items() if k not in ("camera", "true")}
    report["calibrated_topdown"] = {k: v for k, v in rc.items() if k not in ("photo", "pp", "target", "measure")}

    n_fail = sum(1 for c in checks if c.get("pass") is False)
    n_skip = sum(1 for c in checks if c.get("pass") is None)
    dt = time.time() - t0
    print(f"selftest: {len(checks) - n_fail - n_skip} passed, {n_fail} failed, {n_skip} skipped in {dt:.0f} s")
    if out_dir:
        write_json(report_out, {**_header("selftest"), "quick": quick, "checks": checks, "report": report})
        print(f"wrote {report_out}")
    return 1 if n_fail else 0


def rectify_check(pp: PhotoPose, target: Target, ppmm: float, body: str = "plate"):
    """Rectify the code plane and detect markers in that image: their corners must land
    where the target geometry says (errors in mm)."""
    pose = pp.plate if body == "plate" else pp.panel
    if body == "plate":
        x0, y1 = -2.0, target.plate_d * target.scale[1] + 2
        w, h = target.plate_w * target.scale[0] + 4, target.plate_d * target.scale[1] + 4
        origin, ey = (x0, y1, 0.0), (0, 1, 0)
        pick = lambda c: c[:2]
    else:
        face_y = float(np.mean([target.markers[i].centre[1] for i in target.ids("panel")]))
        x0, y1 = -2.0, 59.0
        w, h = 177.0, 64.0
        origin, ey = (x0, face_y, y1), (0, 0, 1)
        pick = lambda c: c[[0, 2]]
    wpx, hpx = int(w * ppmm), int(h * ppmm)
    img = rectify_plane(pp.photo.image, pose.R, pose.t, pp.cam, origin, (1, 0, 0), ey, ppmm, wpx, hpx)
    dets = detect_markers(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), dictionary=target.dictionary)
    errs = []
    for d in dets:
        m = target.markers.get(d.id)
        if m is None or m.body != body:
            continue
        exp = np.array([pick(c) for c in m.corners(pose.bleed_mm)])
        got = np.c_[x0 + (d.corners[:, 0] + 0.5) / ppmm, y1 - (d.corners[:, 1] + 0.5) / ppmm]
        errs.append(float(np.abs(got - exp).max()))
    return errs if errs else [float("nan")]


# =========================================================================================
# CLI
# =========================================================================================

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fbmeasure.py", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Commands write JSON and PNG next to the photo unless --out/-o is given. "
                                        "See README.md.")
    ap.add_argument("--version", action="version", version=f"{TOOL} {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, photo=True):
        p.add_argument("--target", help="target geometry JSON (default: target_v1.json next to this script)")
        p.add_argument("--plate", help="plate.json from `scale` (printed size of your plate)")
        if photo:
            p.add_argument("--camera", help="camera.json from `calibrate` (strongly recommended)")
            p.add_argument("--focal-35mm", type=float, help="35 mm-equivalent focal length if EXIF lacks it "
                                                           "(no-calibration fallback only)")
            p.add_argument("--method", choices=FRAME_METHODS, default="bleed",
                           help="pose fit: marker corners with a print-bleed term (default), plain corners, "
                                "or diagonal centres only (close-up card saddles are added to any of them)")
            p.add_argument("--card-method", choices=("bleed", "saddles"), default="bleed",
                           help="close-up card: marker corners + bleed + saddles (default) or saddles only")
            p.add_argument("--min-markers", type=int, default=4, help="minimum plate markers for a pose (default 4)")
            p.add_argument("--out", help="directory for outputs (default: next to the photo)")

    p = sub.add_parser("selftest", help="check dictionary/geometry and run the pipeline on synthetic photos")
    p.add_argument("--quick", action="store_true", help="1/3 resolution (about 3x looser tolerances), faster")
    p.add_argument("--out", help="keep synthetic photos, overlays and selftest_report.json here")
    p.add_argument("--target")
    p.add_argument("--photo-target", help="execute an optional trusted Python target generator for comparison")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("target-sheet", help="write a 1:1 A4 SVG of the planar marker target")
    p.add_argument("-o", "--output", required=True, help="SVG file to write")
    p.set_defaults(func=cmd_target_sheet)

    p = sub.add_parser("calibrate", help="camera intrinsics from ~15 photos of the plate at varied tilts")
    p.add_argument("photos", nargs="+")
    p.add_argument("-o", "--output", required=True, help="camera.json to write")
    p.add_argument("--k3", action="store_true", help="also fit the k3 radial term (needs many edge-to-edge views)")
    p.add_argument("--min-markers", type=int, default=8)
    p.add_argument("--blur-factor", type=float, default=BLUR_FACTOR,
                   help=f"leave out codes whose edges are more than this many times wider than the photo's "
                        f"sharp codes (default {BLUR_FACTOR:g}; 0 keeps every code)")
    common(p, photo=False)
    p.set_defaults(func=cmd_calibrate)

    p = sub.add_parser("scale", help="store your printed plate's size from caliper readings of the opening")
    p.add_argument("--opening-x", type=float, required=True, help="inside width of the opening, mm (nominal 137.0)")
    p.add_argument("--opening-y", type=float, required=True, help="inside depth of the opening, mm (nominal 142.0)")
    p.add_argument("--closeup-card-x", type=float, help="optional: outside width of the close-up code card, mm "
                                                         "(nominal 136.4); else the plate's scale is used for it")
    p.add_argument("--closeup-card-y", type=float, help="optional: outside depth of the close-up code card, mm "
                                                         "(nominal 141.4)")
    p.add_argument("-o", "--output", required=True, help="plate.json to write")
    p.add_argument("--target")
    p.set_defaults(func=cmd_scale)

    p = sub.add_parser("pose", help="camera position and tilt from the markers")
    p.add_argument("photo")
    p.add_argument("-o", "--output", help="pose JSON (default <photo>.pose.json)")
    p.add_argument("--overlay", action="store_true", help="also write <photo>.pose.png with detections")
    common(p)
    p.set_defaults(func=cmd_pose)

    p = sub.add_parser("rectify", help="true-scale orthographic image of a plane (Fusion 360 canvas)")
    p.add_argument("photo")
    p.add_argument("-o", "--output", help="PNG to write (sidecar JSON alongside)")
    p.add_argument("--z", type=float, default=0.0, help="height of the plane above the card face, mm (default 0)")
    p.add_argument("--px-per-mm", type=float, default=20.0)
    p.add_argument("--crop", help="plate (default with frame codes), opening, auto (the part in view; default for "
                                  "close-ups) or x0,y0,x1,y1 in mm")
    p.add_argument("--annotate", action="store_true", help="draw a mm grid, origin and scale bar")
    p.add_argument("--panel", action="store_true", help="rectify a vertical plane parallel to the back panel")
    p.add_argument("--offset", type=float, default=0.0, help="with --panel: plane this far in front of the panel face")
    p.add_argument("--y", type=float, help="with --panel: plane at this y (panel frame) instead of --offset")
    common(p)
    p.set_defaults(func=cmd_rectify)

    p = sub.add_parser("measure", help="outline, size and holes of objects on the card")
    p.add_argument("photo")
    p.add_argument("-o", "--output", help="overlay PNG (JSON and _top.png alongside)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--z", type=float, default=0.0, help="measure outlines on the plane z (mm above the card)")
    g.add_argument("--height", type=float, help="object is a vertical-walled prism this tall standing on the card: "
                                                "measure its footprint (near/far edges on their own planes)")
    p.add_argument("--threshold", type=float, help="colour distance threshold (default: automatic)")
    p.add_argument("--min-area", type=float, default=4.0, help="ignore blobs smaller than this, mm2")
    common(p)
    p.set_defaults(func=cmd_measure)

    p = sub.add_parser("triangulate", help="3D points from pixel picks in two or more photos")
    p.add_argument("points", help='JSON: {"points": [{"photo", "u", "v", "label"}...], "distances": [[a, b]]}')
    p.add_argument("-o", "--output")
    common(p)
    p.set_defaults(func=cmd_triangulate)

    p = sub.add_parser("height", help="height of a point above a base point in one oblique photo")
    p.add_argument("photo")
    p.add_argument("--pair", type=float, nargs=4, action="append", required=True, metavar=("UB", "VB", "UT", "VT"),
                   help="base pixel (on the plane z=--base-z) and the pixel straight above it (upright photo)")
    p.add_argument("--base-z", type=float, default=0.0, help="z of the base point (0 = card face, -3 = table)")
    p.add_argument("-o", "--output")
    common(p)
    p.set_defaults(func=cmd_height)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        rc = args.func(args)
        return rc if isinstance(rc, int) else 0
    except FBError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
