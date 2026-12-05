"""Render an STL or registered group of millimetre STLs as a studio JPEG."""

from __future__ import annotations

import argparse
import json
from math import isfinite, radians
from pathlib import Path
import re
import sys
import tempfile
import time

import bmesh
import bpy
from mathutils import Matrix, Vector

GPU_BACKENDS = ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL")
DEFAULT_COLOR = "#88aeb4"
DEFAULT_VIEW = (1, -1.6, 1.15)
FINISHES = {"plastic", "metal", "rubber", "glass"}


def positive_integer(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def input_spec(args):
    source = args.source.resolve()
    if source.suffix.lower() == ".stl":
        raw = {"parts": [{"path": str(source), "color": args.color or DEFAULT_COLOR}]}
    elif source.suffix.lower() == ".json":
        if args.color:
            raise ValueError("Put each part's color in the manifest, or use --color with a single STL")
        raw = json.loads(source.read_text(encoding="utf-8"))
    else:
        raise ValueError("Source must be an STL mesh or JSON assembly manifest")
    if not isinstance(raw, dict) or not isinstance(raw.get("parts"), list) or not raw["parts"]:
        raise ValueError("Manifest needs a nonempty parts list")

    parts = []
    for index, part in enumerate(raw["parts"], 1):
        if not isinstance(part, dict) or not isinstance(part.get("path"), str) or not part["path"]:
            raise ValueError(f"Part {index} needs an STL path")
        mesh = (source.parent / part["path"]).resolve()
        if mesh.suffix.lower() != ".stl" or not mesh.is_file():
            raise ValueError(f"Part {index} does not name a readable STL: {mesh}")
        hex_value = part.get("color", DEFAULT_COLOR)
        if not isinstance(hex_value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", hex_value):
            raise ValueError(f"Part {index} color must use #RRGGBB")
        finish = part.get("finish", "plastic")
        if not isinstance(finish, str) or finish not in FINISHES:
            raise ValueError(f"Part {index} finish must be one of {', '.join(sorted(FINISHES))}")
        smooth_faces = part.get("smooth", True)
        if not isinstance(smooth_faces, bool):
            raise ValueError(f"Part {index} smooth must be true or false")
        parts.append(dict(path=mesh, color=hex_value.lower(), finish=finish, smooth=smooth_faces))

    view = args.view or raw.get("view", DEFAULT_VIEW)
    if (
        not isinstance(view, (list, tuple)) or len(view) != 3
        or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not isfinite(x) for x in view)
        or not any(view)
    ):
        raise ValueError("View must be a nonzero vector of three finite numbers")
    margin = raw.get("frame_margin", 1.18)
    if isinstance(margin, bool) or not isinstance(margin, (int, float)) or not isfinite(margin) or margin < 1.05:
        raise ValueError("Frame margin must be a finite number at least 1.05")
    return parts, view, margin


def linear_channel(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def color(hex_value: str) -> tuple[float, float, float, float]:
    value = hex_value.removeprefix("#")
    return (*[linear_channel(int(value[i:i + 2], 16) / 255) for i in (0, 2, 4)], 1.0)


def surface(name: str, hex_value: str, finish: str):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = color(hex_value)
    mat.use_nodes = True
    tree = mat.node_tree
    shader = tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = color(hex_value)
    metallic, roughness = {
        "plastic": (0.0, 0.44), "metal": (0.78, 0.28), "rubber": (0.0, 0.57),
        "glass": (0.0, 0.25), "floor": (0.0, 0.39),
    }[finish]
    shader.inputs["Metallic"].default_value = metallic
    shader.inputs["Roughness"].default_value = roughness
    if finish in {"plastic", "rubber"}:
        shader.inputs["Specular IOR Level"].default_value = 0.26
    if finish == "glass":
        shader.inputs["Coat Weight"].default_value = 0.33
        shader.inputs["Transmission Weight"].default_value = 0.5
        shader.inputs["IOR"].default_value = 1.47
    if finish == "floor":
        return mat

    bevel = tree.nodes.new("ShaderNodeBevel")
    bevel.inputs["Radius"].default_value = 0.0011 if finish == "metal" else 0.0016
    bevel.samples = 4
    if finish in {"plastic", "rubber"}:
        geometry = tree.nodes.new("ShaderNodeNewGeometry")
        noise = tree.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 350.0 if finish == "plastic" else 230.0
        noise.inputs["Detail"].default_value = 2.0
        tree.links.new(geometry.outputs["Position"], noise.inputs["Vector"])
        bump = tree.nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 0.13 if finish == "plastic" else 0.19
        bump.inputs["Distance"].default_value = 0.00028
        tree.links.new(bevel.outputs["Normal"], bump.inputs["Normal"])
        tree.links.new(noise.outputs["Fac"], bump.inputs["Height"])
        tree.links.new(bump.outputs["Normal"], shader.inputs["Normal"])
    else:
        tree.links.new(bevel.outputs["Normal"], shader.inputs["Normal"])
    return mat


def smooth(mesh) -> None:
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=0.00001)
        bm.normal_update()
        limit = radians(38)
        for face in bm.faces:
            face.smooth = True
        for edge in bm.edges:
            edge.smooth = edge.is_manifold and edge.calc_face_angle(0.0) < limit
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()


def load_objects(parts):
    materials = {}
    objects = []
    for part in parts:
        stl = part["path"]
        result = bpy.ops.wm.stl_import(filepath=str(stl), use_facet_normal=False)
        obj = bpy.context.object if "FINISHED" in result else None
        if obj is None or obj in objects or obj.type != "MESH" or not obj.data.polygons:
            raise ValueError(f"Could not import a mesh from {stl.name}")
        obj.name = stl.stem
        key = (part["color"], part["finish"])
        if key not in materials:
            materials[key] = surface(f"{key[1]} {key[0]}", *key)
        if part["smooth"]:
            smooth(obj.data)
        if not obj.data.polygons:
            raise ValueError(f"No faces remain after smoothing {stl.name}")
        obj.data.materials.clear()
        obj.data.materials.append(materials[key])
        objects.append(obj)
    return objects


def bounds(objects):
    bpy.context.view_layer.update()
    points = [obj.matrix_world @ Vector(corner) for obj in objects for corner in obj.bound_box]
    low = Vector(min(point[axis] for point in points) for axis in range(3))
    high = Vector(max(point[axis] for point in points) for axis in range(3))
    return low, high, points


def area(scene, name, position, at, power, width, height, tint):
    light = bpy.data.lights.new(name, type="AREA")
    light.energy = power
    light.shape = "RECTANGLE"
    light.size = width
    light.size_y = height
    light.color = tint
    obj = bpy.data.objects.new(name, light)
    scene.collection.objects.link(obj)
    obj.location = position
    obj.rotation_euler = (Vector(at) - obj.location).to_track_quat("-Z", "Y").to_euler()


def setup_camera(scene, direction, corners, frame_margin):
    direction = Vector(direction).normalized()
    rotation = (-direction).to_track_quat("-Z", "Y")
    right, up = rotation @ Vector((1, 0, 0)), rotation @ Vector((0, 1, 0))
    spans = [[point.dot(axis) for point in corners] for axis in (right, up, direction)]
    mids = [(max(values) + min(values)) / 2 for values in spans]
    w, h = [max(values) - min(values) for values in spans[:2]]
    target = right * mids[0] + up * (mids[1] - h * 0.013) + direction * mids[2]
    aspect = scene.render.resolution_x / scene.render.resolution_y
    cam = bpy.data.cameras.new("Studio camera")
    cam.type = "ORTHO"
    cam.ortho_scale = max(w, h * aspect) * frame_margin
    obj = bpy.data.objects.new("Studio camera", cam)
    scene.collection.objects.link(obj)
    obj.location = target + direction * 4.5
    obj.rotation_euler = rotation.to_euler()
    scene.camera = obj
    return direction, right


def configure_device(scene, requested):
    preferences = bpy.context.preferences.addons["cycles"].preferences
    candidates = GPU_BACKENDS if requested == "AUTO" else (requested,)
    for backend in candidates:
        if backend == "CPU":
            break
        try:
            preferences.compute_device_type = backend
            preferences.refresh_devices()
        except (RuntimeError, TypeError, ValueError):
            continue
        targets = [device for device in preferences.devices if device.type == backend]
        if targets:
            for device in preferences.devices:
                device.use = device in targets
            scene.cycles.device = "GPU"
            scene.cycles.denoiser = "OPTIX" if backend == "OPTIX" else "OPENIMAGEDENOISE"
            print(f"Cycles {backend}: {', '.join(device.name for device in targets)}", flush=True)
            return backend

    if requested not in {"AUTO", "CPU"}:
        raise RuntimeError(f"No Cycles {requested} render device is available")
    scene.cycles.device = "CPU"
    scene.cycles.denoiser = "OPENIMAGEDENOISE"
    print("Cycles CPU", flush=True)
    return "CPU"


def renderer(scene, args):
    scene.render.engine = "CYCLES"
    backend = configure_device(scene, args.backend)
    scene.cycles.samples = args.samples
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.014 if args.samples > 64 else 0.036
    scene.cycles.use_denoising = True
    scene.cycles.max_bounces = 8
    scene.cycles.transparent_max_bounces = 4
    scene.render.resolution_x = args.width
    scene.render.resolution_y = args.height
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.quality = 95
    scene.render.image_settings.color_mode = "RGB"
    scene.render.film_transparent = False
    scene.render.use_file_extension = False
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.view_settings.exposure = -0.12
    return backend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="STL in mm or JSON assembly manifest")
    parser.add_argument("output", type=Path, help="output JPEG (.jpg or .jpeg)")
    parser.add_argument("--samples", type=positive_integer, default=192)
    parser.add_argument("--width", type=positive_integer, default=2080)
    parser.add_argument("--height", type=positive_integer, default=1360)
    parser.add_argument("--backend", type=str.upper, choices=("AUTO", "CPU", *GPU_BACKENDS), default="AUTO")
    parser.add_argument("--color", help="single STL color in #RRGGBB format")
    parser.add_argument("--view", nargs=3, type=float, metavar=("X", "Y", "Z"), help="camera direction from subject")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    if args.output.suffix.lower() not in {".jpg", ".jpeg"}:
        parser.error("Output path must end in .jpg or .jpeg")
    if min(args.width, args.height) < 4:
        parser.error("Width and height must each be at least four pixels")
    try:
        parts, view, margin = input_spec(args)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    backend = renderer(scene, args)
    objects = load_objects(parts)
    low, high, _ = bounds(objects)
    if not all(isfinite(coordinate) for coordinate in (*low, *high)) or max(high - low) <= 0:
        raise ValueError("Assembly must have finite, nonzero bounds")
    print("CAD bounds in mm:", tuple(round(n, 2) for n in low), tuple(round(n, 2) for n in high), flush=True)
    shift = (low + high) * 0.5
    shift.z = low.z
    scale = 1.75 / max(high - low)
    normalize = Matrix.Scale(scale, 4) @ Matrix.Translation(-shift)
    for obj in objects:
        obj.matrix_world = normalize @ obj.matrix_world
    _, high, corners = bounds(objects)
    bpy.ops.mesh.primitive_plane_add(size=80, location=(0, 0, -0.003))
    bpy.context.object.name = "Studio sweep"
    bpy.context.object.data.materials.append(surface("Soft grey studio floor", "#a6afb7", "floor"))

    direction, right = setup_camera(scene, view, corners, margin)
    across = Vector((right.x, right.y, 0)).normalized()
    forward = Vector((direction.x, direction.y, 0)).normalized()
    if not forward.length:
        forward = Vector((-across.y, across.x, 0))
    subject = Vector((0, 0, max(0.12, high.z * 0.4)))
    key = forward * 2.25 - across * 2.80 + Vector((0, 0, 2.95))
    fill = forward * 1.6 + across * 2.65 + Vector((0, 0, 1.95))
    rim = -forward * 2.55 + across * 0.4 + Vector((0, 0, 3.05))
    area(scene, "Key softbox", key, subject, 460, 3.8, 2.6, (1.0, 0.955, 0.89))
    area(scene, "Front fill", fill, subject, 155, 3.1, 3.1, (0.86, 0.92, 1.0))
    area(scene, "Overhead rim", rim, subject, 610, 4.5, 1.7, (0.91, 0.96, 1.0))
    area(scene, "Reflection strip", -across * 2.8 + Vector((0, 0, 1.4)), subject, 95, 0.7, 2.0, (1.0, 0.99, 0.975))
    scene.world = bpy.data.worlds.new("Studio ambient")
    scene.world.use_nodes = True
    background = scene.world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (0.7, 0.76, 0.88, 1)
    background.inputs["Strength"].default_value = 0.17
    output = args.output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    print(f"Rendering {len(objects)} parts, {sum(len(obj.data.polygons) for obj in objects)} triangles", flush=True)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".studio-render-", dir=output.parent) as directory:
        staged = Path(directory) / "render.jpg"
        scene.render.filepath = str(staged)
        try:
            bpy.ops.render.render(write_still=True)
        except RuntimeError:
            if args.backend != "AUTO" or backend == "CPU":
                raise
            print(f"Cycles {backend} failed during rendering. Retrying on CPU.", flush=True)
            configure_device(scene, "CPU")
            bpy.ops.render.render(write_still=True)
        if not staged.is_file() or not staged.stat().st_size:
            raise RuntimeError("Blender did not write an image")
        staged.replace(output)
    print(f"Wrote {output} in {time.monotonic() - start:.2f}s", flush=True)


if __name__ == "__main__":
    main()
