"""
Air Cricket player builder.

Builds two rigged, low-poly characters in Blender and exports them as glTF:
  - batsman.glb : batting kit, pads, gloves, helmet, bat, with batting animations
  - fielder.glb : fielding kit and cap, with fielding and bowling animations

Run headless:  python3 tools/players.py            (needs `pip install bpy==4.2.0 pillow`)
Preview only:  python3 tools/players.py preview

Axes (Blender): character faces -Y, its left (.L) is +X, up is +Z.
For the batsman the bowler is at +X (left shoulder toward the bowler, like a
right-hander), the off side is -Y and the stumps are behind at -X.
"""
import json
import math
import os
import struct
import sys

import bpy  # noqa: E402  (must come before addon_utils)
import addon_utils
import bmesh
import numpy as np
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import player_textures as tex  # noqa: E402

OUT = os.path.join(HERE, "build")
PREVIEW = os.path.join(HERE, "preview")
FPS = 30

# --------------------------------------------------------------------------
# scene helpers
# --------------------------------------------------------------------------

def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    _mats.clear()
    sc = bpy.context.scene
    sc.render.fps = FPS
    for a in list(bpy.data.actions):
        bpy.data.actions.remove(a)


def hexcol(h):
    h = h.lstrip("#")
    srgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    return (*lin, 1.0)


_mats = {}


def mat(name, color, rough=0.7, metal=0.0):
    key = name
    if key in _mats:
        return _mats[key]
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes.get("Principled BSDF")
    b.inputs["Base Color"].default_value = hexcol(color)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    _mats[key] = m
    return m


def _finish(ob, material, bone, smooth=True):
    ob.data.materials.append(material)
    vg = ob.vertex_groups.new(name=bone)
    vg.add(list(range(len(ob.data.vertices))), 1.0, "REPLACE")
    if smooth:
        for p in ob.data.polygons:
            p.use_smooth = True
    return ob


def ellipsoid(center, radii, material, bone, seg=16, rings=10, rot=(0, 0, 0)):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=seg, ring_count=rings, radius=1, location=center, rotation=rot)
    ob = bpy.context.active_object
    ob.scale = radii
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    return _finish(ob, material, bone)


def limb(p0, p1, r0, r1, material, bone, overlap=0.12, seg=14):
    """Tapered capsule-like ellipsoid from p0 to p1."""
    p0, p1 = Vector(p0), Vector(p1)
    d = p1 - p0
    L = d.length
    bpy.ops.mesh.primitive_uv_sphere_add(segments=seg, ring_count=10, radius=1)
    ob = bpy.context.active_object
    me = ob.data
    # taper: scale ring radius by height
    for v in me.vertices:
        t = (v.co.z + 1) / 2  # 0 bottom .. 1 top
        r = r0 + (r1 - r0) * t
        v.co.x *= r
        v.co.y *= r
        v.co.z *= L / 2 * (1 + overlap)
    q = Vector((0, 0, 1)).rotation_difference(d.normalized())
    ob.rotation_mode = "QUATERNION"
    ob.rotation_quaternion = q
    ob.location = (p0 + p1) / 2
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    # the sphere was built bottom(-z)=p0? rotation maps +z to d, so top(t=1) is p1: r1 at p1
    return _finish(ob, material, bone)


def rbox(center, size, material, bone, bevel=0.02, rot=(0, 0, 0)):
    bpy.ops.mesh.primitive_cube_add(size=1, location=center, rotation=rot)
    ob = bpy.context.active_object
    ob.scale = size
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    mod = ob.modifiers.new("bev", "BEVEL")
    mod.width = bevel
    mod.segments = 3
    bpy.ops.object.modifier_apply(modifier=mod.name)
    return _finish(ob, material, bone)


def cyl(p0, p1, r, material, bone, verts=10):
    p0, p1 = Vector(p0), Vector(p1)
    d = p1 - p0
    bpy.ops.mesh.primitive_cylinder_add(vertices=verts, radius=r, depth=d.length, location=(p0 + p1) / 2)
    ob = bpy.context.active_object
    ob.rotation_mode = "QUATERNION"
    ob.rotation_quaternion = Vector((0, 0, 1)).rotation_difference(d.normalized())
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return _finish(ob, material, bone)


def cut_below(ob, z):
    """Delete vertices of a mesh object below world height z (for helmet / cap shells)."""
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    mw = ob.matrix_world
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if (mw @ v.co).z < z], context="VERTS")
    bm.to_mesh(ob.data)
    bm.free()
    return ob


def loft(sections, n, mat_for_z, weights_for_z, name="loft"):
    """Smooth tube through elliptical sections [(z, rx, ry, yoff)], capped at both ends.
    mat_for_z(z) -> material, weights_for_z(z) -> {bone: weight}."""
    bm = bmesh.new()
    rings = []
    for z, rx, ry, yo in sections:
        ring = []
        for i in range(n):
            a = 2 * math.pi * i / n
            ring.append(bm.verts.new((math.cos(a) * rx, math.sin(a) * ry + yo, z)))
        rings.append(ring)
    faces = []
    for r0, r1 in zip(rings, rings[1:]):
        for i in range(n):
            j = (i + 1) % n
            faces.append(bm.faces.new((r0[i], r0[j], r1[j], r1[i])))
    for ring, (z, rx, ry, yo), flip in ((rings[0], sections[0], True), (rings[-1], sections[-1], False)):
        c = bm.verts.new((0, yo, z))
        for i in range(n):
            j = (i + 1) % n
            f = (ring[j], ring[i], c) if flip else (ring[i], ring[j], c)
            faces.append(bm.faces.new(f))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(ob)
    mats = []
    for p in me.polygons:
        m = mat_for_z(p.center.z)
        if m.name not in [x.name for x in mats]:
            mats.append(m)
            me.materials.append(m)
        p.material_index = [x.name for x in mats].index(m.name)
        p.use_smooth = True
    groups = {}
    for v in me.vertices:
        for bone, w in weights_for_z(v.co.z).items():
            if w <= 0:
                continue
            if bone not in groups:
                groups[bone] = ob.vertex_groups.new(name=bone)
            groups[bone].add([v.index], w, "REPLACE")
    return ob


def blend(z, z0, z1, a, b):
    t = min(1.0, max(0.0, (z - z0) / (z1 - z0)))
    t = t * t * (3 - 2 * t)
    return {a: 1 - t, b: t}


# --------------------------------------------------------------------------
# skeleton
# --------------------------------------------------------------------------

J = {  # joint positions (Blender coords)
    "root": (0, 0, 0),
    "pelvis": (0, 0, 0.93),
    "spine": (0, 0, 1.05),
    "chest": (0, 0, 1.25),
    "neck": (0, 0, 1.47),
    "head": (0, 0, 1.57),
    "head_top": (0, 0, 1.82),
}
for s, x in (("L", 1), ("R", -1)):
    J["shoulder." + s] = (0.2 * x, 0.0, 1.43)
    J["elbow." + s] = (0.21 * x, 0.025, 1.17)
    J["wrist." + s] = (0.21 * x, -0.01, 0.93)
    J["fingers." + s] = (0.21 * x, -0.02, 0.84)
    J["hip." + s] = (0.1 * x, 0.0, 0.93)
    J["knee." + s] = (0.1 * x, -0.025, 0.51)
    J["ankle." + s] = (0.1 * x, 0.0, 0.09)
    J["toe." + s] = (0.1 * x, -0.15, 0.03)

BAT_TOP = Vector((-0.21, -0.03, 0.9))


def build_armature(name, with_bat):
    arm = bpy.data.armatures.new(name + "_rig")
    ob = bpy.data.objects.new(name, arm)
    bpy.context.collection.objects.link(ob)
    bpy.context.view_layer.objects.active = ob
    bpy.ops.object.mode_set(mode="EDIT")
    eb = arm.edit_bones

    def bone(n, h, t, parent=None, connect=False):
        b = eb.new(n)
        b.head = J[h] if isinstance(h, str) else h
        b.tail = J[t] if isinstance(t, str) else t
        b.roll = 0
        if parent:
            b.parent = eb[parent]
            b.use_connect = connect
        return b

    bone("root", "root", (0, 0.0, 0.15))
    bone("hips", "pelvis", "spine", "root")
    bone("spine", "spine", "chest", "hips", True)
    bone("chest", "chest", "neck", "spine", True)
    bone("neck", "neck", "head", "chest", True)
    bone("head", "head", "head_top", "neck", True)
    for s in ("L", "R"):
        bone("upper_arm." + s, "shoulder." + s, "elbow." + s, "chest")
        bone("forearm." + s, "elbow." + s, "wrist." + s, "upper_arm." + s, True)
        bone("hand." + s, "wrist." + s, "fingers." + s, "forearm." + s, True)
        bone("thigh." + s, "hip." + s, "knee." + s, "hips")
        bone("shin." + s, "knee." + s, "ankle." + s, "thigh." + s, True)
        bone("foot." + s, "ankle." + s, "toe." + s, "shin." + s, True)
    if with_bat:
        bone("bat", tuple(BAT_TOP), tuple(BAT_TOP - Vector((0, 0, 0.86))), "root")
    bpy.ops.object.mode_set(mode="OBJECT")
    for pb in ob.pose.bones:
        pb.rotation_mode = "XYZ"
    return ob


# --------------------------------------------------------------------------
# bodies
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# detailed geometry helpers
#   Everything is built in the rest pose and skinned by name: each vertex gets
#   a small {bone: weight} dict, so joints (shoulders, elbows, knees) bend
#   smoothly instead of being separate rigid pieces.
# --------------------------------------------------------------------------

def mesh_obj(name, verts, faces, face_mats, weights, smooth=True, recalc=True):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], [tuple(f) for f in faces])
    me.update()
    ob = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(ob)
    order = []
    for m in face_mats:
        if m.name not in [o.name for o in order]:
            order.append(m)
    for m in order:
        me.materials.append(m)
    idx = {m.name: i for i, m in enumerate(order)}
    for p, m in zip(me.polygons, face_mats):
        p.material_index = idx[m.name]
        p.use_smooth = smooth
    groups = {}
    for vi, wd in enumerate(weights):
        tot = sum(w for w in wd.values() if w > 0) or 1.0
        for b, w in wd.items():
            if w <= 1e-4:
                continue
            if b not in groups:
                groups[b] = ob.vertex_groups.new(name=b)
            groups[b].add([vi], w / tot, "REPLACE")
    if recalc:
        bm = bmesh.new()
        bm.from_mesh(me)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        bm.to_mesh(me)
        bm.free()
    return ob


def wb(t, a, b):
    """Smooth hand-over from bone a (t <= 0) to bone b (t >= 1)."""
    t = min(1.0, max(0.0, t))
    t = t * t * (3 - 2 * t)
    return {a: 1 - t, b: t}


def tube(name, pts, prof, mat_fn, w_fn, n=16, caps=(True, True), up=(0, -1, 0)):
    """Rings through pts. prof[i] is a radius or (side, up) radii. Ring angle a: 0 = side axis
    (t x up), 90 deg = up axis. mat_fn(i, a) -> material for the band after ring i; w_fn(i) -> weights."""
    pts = [Vector(p) for p in pts]
    upv = Vector(up).normalized()
    verts, faces, fm, ws, rings = [], [], [], [], []
    for i, c in enumerate(pts):
        t = (pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)]).normalized()
        side = t.cross(upv)
        if side.length < 1e-4:
            side = t.cross(Vector((1, 0, 0)))
        side.normalize()
        u = side.cross(t).normalized()
        r = prof[i]
        rs, ru = r if isinstance(r, tuple) else (r, r)
        ring = []
        for k in range(n):
            a = 2 * math.pi * k / n
            verts.append(c + side * (math.cos(a) * rs) + u * (math.sin(a) * ru))
            ws.append(w_fn(i))
            ring.append(len(verts) - 1)
        rings.append(ring)
    for i in range(len(rings) - 1):
        for k in range(n):
            k2 = (k + 1) % n
            faces.append((rings[i][k], rings[i][k2], rings[i + 1][k2], rings[i + 1][k]))
            fm.append(mat_fn(i, 2 * math.pi * (k + 0.5) / n))
    for end in (0, 1):
        if not caps[end]:
            continue
        ring, c, i = (rings[0], pts[0], 0) if end == 0 else (rings[-1], pts[-1], len(pts) - 1)
        verts.append(c.copy())
        ws.append(w_fn(i))
        ci = len(verts) - 1
        for k in range(n):
            k2 = (k + 1) % n
            faces.append((ring[k2], ring[k], ci) if end == 0 else (ring[k], ring[k2], ci))
            fm.append(mat_fn(min(i, len(pts) - 2), 0.0))
    return mesh_obj(name, verts, faces, fm, ws)


def surface(name, fn, nu, nv, mat_fn, w_fn, thickness=0.0):
    """Open grid surface p = fn(u, v), u, v in [0, 1]; optionally given thickness (solidify)."""
    verts, faces, fm, ws = [], [], [], []
    for j in range(nv + 1):
        for i in range(nu + 1):
            u, v = i / nu, j / nv
            verts.append(fn(u, v))
            ws.append(w_fn(u, v))
    for j in range(nv):
        for i in range(nu):
            a = j * (nu + 1) + i
            faces.append((a, a + 1, a + nu + 2, a + nu + 1))
            fm.append(mat_fn((i + 0.5) / nu, (j + 0.5) / nv))
    ob = mesh_obj(name, verts, faces, fm, ws, recalc=False)
    if thickness:
        mod = ob.modifiers.new("solid", "SOLIDIFY")
        mod.thickness = thickness
        mod.offset = 0.0
        mod.use_even_offset = True
        bpy.context.view_layer.objects.active = ob
        bpy.ops.object.modifier_apply(modifier=mod.name)
        bm = bmesh.new()
        bm.from_mesh(ob.data)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        bm.to_mesh(ob.data)
        bm.free()
    return ob


def weighted(ob, wd):
    """Give a whole primitive the same blended weights (replacing its single bone group)."""
    for g in list(ob.vertex_groups):
        ob.vertex_groups.remove(g)
    tot = sum(wd.values())
    for b, w in wd.items():
        g = ob.vertex_groups.new(name=b)
        g.add(list(range(len(ob.data.vertices))), w / tot, "REPLACE")
    return ob


def lerpv(a, b, t):
    return Vector(a).lerp(Vector(b), t)


JP = lambda k: Vector(J[k])


# --------------------------------------------------------------------------
# body
# --------------------------------------------------------------------------

def spread_matrix(bone):
    """How each bone stands while the clothes are tailored: arms and legs held away from the body."""
    part, _, s = bone.partition(".")
    sx = 1 if s == "L" else -1
    if part in ("upper_arm", "forearm", "hand"):
        c, R = JP("shoulder." + s), Matrix.Rotation(-tex.ARM_SPREAD * sx, 4, "Y")
    elif part in ("thigh", "shin", "foot"):
        c, R = JP("hip." + s), Matrix.Rotation(-tex.LEG_SPREAD * sx, 4, "Y")
    else:
        return Matrix.Identity(4)
    return Matrix.Translation(c) @ R @ Matrix.Translation(-c)


def tailor(name, pieces, material, tris, voxel=0.007, soften=6, blend_steps=5):
    """Sew closed tubes into one garment. The pieces are spread apart, fused into a single skin, smoothed where they
    meet and thinned to `tris` triangles; bone weights carry over from the pieces and are blended across the seams, so
    shoulders and hips bend as one cloth. The garment is then folded back into the rest pose."""
    verts, faces, ws = [], [], []
    for ob in pieces:
        names = {g.index: g.name for g in ob.vertex_groups}
        o = len(verts)
        for v in ob.data.vertices:
            w = {names[g.group]: g.weight for g in v.groups}
            top = max(w, key=w.get)
            verts.append(spread_matrix(top) @ v.co)
            ws.append(w)
        faces += [tuple(o + i for i in p.vertices) for p in ob.data.polygons]
        bpy.data.objects.remove(ob, do_unlink=True)
    src = BVHTree.FromPolygons(verts, faces)
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], faces)
    ob = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(ob)
    bpy.context.view_layer.objects.active = ob

    def apply(kind, **kw):
        m = ob.modifiers.new(kind, kind)
        for k, v in kw.items():
            setattr(m, k, v)
        bpy.ops.object.modifier_apply(modifier=m.name)

    apply("REMESH", mode="VOXEL", voxel_size=voxel)
    apply("SMOOTH", factor=0.5, iterations=soften)
    apply("TRIANGULATE")
    apply("DECIMATE", ratio=min(1.0, tris / len(ob.data.polygons)))
    me = ob.data
    n = len(me.vertices)
    bones = sorted({b for w in ws for b in w})
    W = np.zeros((n, len(bones)))
    for v in me.vertices:
        _, _, f, _ = src.find_nearest(v.co)
        k = [(i, 1 / ((verts[i] - v.co).length + 1e-3) ** 2) for i in faces[f]]
        tot = sum(x for _, x in k)
        for i, x in k:
            for b, w in ws[i].items():
                W[v.index, bones.index(b)] += w * x / tot
    E = np.array([e.vertices[:] for e in me.edges])
    deg = np.bincount(E.ravel(), minlength=n)[:, None]
    for _ in range(blend_steps):
        A = np.zeros_like(W)
        np.add.at(A, E[:, 0], W[E[:, 1]])
        np.add.at(A, E[:, 1], W[E[:, 0]])
        W = 0.5 * W + 0.5 * A / deg
    W[W < np.sort(W, 1)[:, -min(4, len(bones))][:, None]] = 0        # at most four bones per vertex
    W[W < 0.02] = 0
    W /= W.sum(1, keepdims=True)
    M = np.array([np.array(spread_matrix(b)) for b in bones])
    co = np.array([v.co[:] for v in me.vertices])
    at = me.attributes.new("P0", "FLOAT_VECTOR", "POINT")
    at.data.foreach_set("vector", co.astype(np.float32).ravel())
    B = np.einsum("vb,bij->vij", W, M)
    rest = np.linalg.solve(B[:, :3, :3], (co - B[:, :3, 3])[..., None])[..., 0]
    me.vertices.foreach_set("co", rest.astype(np.float32).ravel())
    me.materials.append(material)
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    for j, b in enumerate(bones):
        g = ob.vertex_groups.new(name=b)
        for i in np.nonzero(W[:, j])[0]:
            g.add([int(i)], float(W[i, j]), "REPLACE")
    me.update()
    return ob


def shirt_parts(kind, cloth, tris):
    """A loose short-sleeved shirt, bloused over the waistband."""
    secs = [   # z, half-width, half-depth, depth offset (+ is the back)
        (0.985, 0.150, 0.094, 0.004), (1.02, 0.158, 0.101, 0.003), (1.045, 0.172, 0.116, 0.002), (1.075, 0.176, 0.121, 0.0),
        (1.13, 0.171, 0.119, -0.002), (1.21, 0.178, 0.121, -0.005), (1.29, 0.190, 0.126, -0.006), (1.35, 0.198, 0.124, -0.003),
        (1.40, 0.200, 0.117, 0.001), (1.435, 0.194, 0.107, 0.005), (1.468, 0.166, 0.095, 0.007), (1.496, 0.122, 0.082, 0.008),
        (1.514, 0.078, 0.068, 0.008),
    ]

    def w_fn(i):
        z = secs[i][0]
        if z < 1.02:
            return {"hips": 1.0}
        if z < 1.14:
            return wb((z - 1.02) / 0.12, "hips", "spine")
        if z < 1.24:
            return {"spine": 1.0}
        if z < 1.34:
            return wb((z - 1.24) / 0.1, "spine", "chest")
        return {"chest": 1.0}

    pieces = [tube("t", [(0, yo, z) for z, _, _, yo in secs], [(a, b) for _, a, b, _ in secs], lambda i, a: cloth, w_fn, n=28)]
    fill = []
    for s in ("L", "R"):
        S, E = JP("shoulder." + s), JP("elbow." + s)
        rows = [(S + Vector((-0.012 * (1 if s == "L" else -1), 0, 0.038 * math.sin(a) - 0.008)), 0.054 * math.cos(a)) for a in (1.4, 1.1, 0.75, 0.35)]
        L = (E - S).length
        rows += [(lerpv(S, E, t / L), rad) for t, rad in ((0.014, 0.055), (0.05, 0.057), (0.1, 0.061), (0.15, 0.065), (0.2, 0.07))]
        pieces.append(tube("s", [p for p, _ in rows], [(q * 0.97, q * 1.03) for _, q in rows], lambda i, a: cloth,
                           lambda i, s=s: {"upper_arm." + s: 1.0}, n=16))
        # the shoulder muscle inside keeps the shirt filled out when the arm goes up
        fill.append(ellipsoid(S + Vector((0, 0, -0.022)), (0.046, 0.05, 0.056), cloth, "upper_arm." + s, seg=10, rings=7))
    return [tailor(kind + "_shirt", pieces, cloth, tris)] + fill


def trouser_parts(kind, cloth, tris):
    """Loose cricket trousers, breaking over the shoe."""
    secs = [(0.85, 0.120, 0.095, 0.008), (0.885, 0.160, 0.113, 0.008), (0.93, 0.172, 0.119, 0.008), (0.98, 0.169, 0.113, 0.005),
            (1.01, 0.163, 0.107, 0.003), (1.032, 0.161, 0.105, 0.002)]
    pieces = [tube("p", [(0, yo, z) for z, _, _, yo in secs], [(a, b) for _, a, b, _ in secs], lambda i, a: cloth, lambda i: {"hips": 1.0}, n=28)]
    for s in ("L", "R"):
        H, K, A = JP("hip." + s), JP("knee." + s), JP("ankle." + s)
        rows = [(H + Vector((0, 0.002, 0.03)), (0.074, 0.086), {"thigh." + s: 1.0})]
        for u, a, b in ((0.08, 0.090, 0.099), (0.22, 0.092, 0.097), (0.42, 0.087, 0.09), (0.65, 0.079, 0.081), (0.84, 0.073, 0.075), (0.93, 0.071, 0.073)):
            rows.append((lerpv(H, K, u) + Vector((0, 0.004, 0)), (a, b), wb((u - 0.78) / 0.44, "thigh." + s, "shin." + s)))
        for u, a, b, back in ((0.0, 0.0705, 0.073, 0.0), (0.07, 0.07, 0.073, 0.004), (0.2, 0.069, 0.074, 0.009), (0.36, 0.068, 0.074, 0.012),
                              (0.55, 0.066, 0.07, 0.01), (0.75, 0.063, 0.066, 0.006), (0.9, 0.064, 0.069, 0.0), (0.985, 0.066, 0.074, -0.006)):
            rows.append((lerpv(K, A, u) + Vector((0, back, 0)), (a, b), wb((u + 0.22) / 0.44, "thigh." + s, "shin." + s) if u < 0.22 else {"shin." + s: 1.0}))
        pieces.append(tube("l", [x for x, _, _ in rows], [x for _, x, _ in rows], lambda i, a: cloth, lambda i, rows=rows: rows[i][2], n=20))
    return [tailor(kind + "_trousers", pieces, cloth, tris, blend_steps=6)]


def arm(kind, s, sx, skin):
    """The bare arm below the sleeve: elbow, forearm muscle, flat wrist."""
    S, E, W = JP("shoulder." + s), JP("elbow." + s), JP("wrist." + s)
    rows = [(lerpv(S, E, u), r_, wb((u - 0.8) / 0.4, "upper_arm." + s, "forearm." + s)) for u, r_ in
            ((0.5, (0.046, 0.05)), (0.72, (0.045, 0.049)), (0.86, (0.041, 0.045)), (0.96, (0.040, 0.043)))]
    for u, a, b, off in ((0.06, 0.042, 0.045, 0.0), (0.18, 0.045, 0.049, -0.002), (0.32, 0.044, 0.048, -0.003), (0.5, 0.039, 0.041, -0.002),
                         (0.7, 0.032, 0.032, 0.0), (0.88, 0.027, 0.024, 0.0)):
        rows.append((lerpv(E, W, u) + Vector((0.003 * sx, off, 0)), (a, b), wb((u + 0.2) / 0.4, "upper_arm." + s, "forearm." + s) if u < 0.2 else {"forearm." + s: 1.0}))
    rows.append((W + Vector((0, 0, -0.012)), (0.026, 0.022), {"forearm." + s: 0.5, "hand." + s: 0.5}))
    return tube(f"{kind}_arm_{s}", [x[0] for x in rows], [x[1] for x in rows], lambda i, a: skin, lambda i: rows[i][2], n=14)


def shoe(s, sx, upper, sole, accent):
    A = JP("ankle." + s)
    x = A.x
    secs = [   # y (toe is -y), half-width, centre height, half-height
        (0.065, 0.03, 0.055, 0.045), (0.035, 0.04, 0.06, 0.056), (-0.02, 0.045, 0.055, 0.05),
        (-0.08, 0.047, 0.045, 0.04), (-0.14, 0.044, 0.036, 0.031), (-0.185, 0.035, 0.03, 0.025),
        (-0.212, 0.02, 0.027, 0.018),
    ]
    pts = [(x, y, cz) for y, _, cz, _ in secs]
    prof = [(hw, hh) for _, hw, _, hh in secs]

    def mat_fn(i, a):
        y = (secs[i][0] + secs[i + 1][0]) / 2
        if -0.12 < y < 0.03 and abs(math.cos(a)) > 0.8 and math.sin(a) > -0.2:
            return accent
        return upper

    up_ = tube(f"shoe_{s}", pts, prof, mat_fn, lambda i: {"foot." + s: 1.0} if secs[i][0] < 0.02 else {"foot." + s: 0.85, "shin." + s: 0.15},
               n=14, up=(0, 0, 1))
    # sole: a flat slab under the whole foot, with a small heel
    sp = [(x, y, 0.011) for y, _, _, _ in secs]
    sprof = [(hw + 0.004, 0.011) for _, hw, _, _ in secs]
    so = tube(f"sole_{s}", sp, sprof, lambda i, a: sole, lambda i: {"foot." + s: 1.0}, n=10, up=(0, 0, 1))
    return [up_, so]


def head_parts(face, detail):
    """One sculpted head (tex.head_sdf), sampled more finely at the front, plus the ears. The fine shape the mesh
    leaves out, and the eyes, brows and beard, are in the texture maps."""
    nu, nv = detail
    D, faces = [], []
    for j in range(nv + 1):
        el = math.pi * j / nv
        for i in range(nu):
            a = 2 * math.pi * i / nu
            az = a - 0.5 * math.sin(a)                     # a = 0 looks straight ahead
            D.append((math.sin(az) * math.sin(el), -math.cos(az) * math.sin(el), -math.cos(el)))
    for j in range(nv):
        for i in range(nu):
            k = (i + 1) % nu
            faces.append((j * nu + i, j * nu + k, (j + 1) * nu + k, (j + 1) * nu + i))
    D = np.array(D)
    pts = tex.HEAD_C + D * tex.head_radius(D)[:, None]
    ob = mesh_obj("head", [Vector(p) for p in pts], faces, [face] * len(faces), [{"head": 1.0}] * len(pts))
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(ob.data)
    bm.free()
    parts = [ob]
    for x in (0.077, -0.077):
        parts.append(ellipsoid((x, 0.012, 1.682), (0.009, 0.019, 0.03), face, "head", seg=10, rings=8, rot=(-0.2, 0, 0.35 if x > 0 else -0.35)))
    return parts


def neck_and_collar(kind, skin, collar):
    n = tube(kind + "_neck", [(0, 0.012, 1.44), (0, 0.008, 1.52), (0, 0.004, 1.6)], [(0.07, 0.06), (0.061, 0.058), (0.056, 0.055)],
             lambda i, a: skin, lambda i: [{"chest": 0.6, "neck": 0.4}, {"neck": 1.0}, {"neck": 0.6, "head": 0.4}][i], n=14, up=(0, -1, 0))
    bpy.ops.mesh.primitive_torus_add(major_radius=0.07, minor_radius=0.01, major_segments=24, minor_segments=6,
                                     location=(0, 0.004, 1.514), rotation=(-0.28, 0, 0))
    c = bpy.context.active_object
    c.scale = (1.0, 0.92, 1.0)
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    _finish(c, collar, "chest")
    weighted(c, {"chest": 0.75, "neck": 0.25})
    return [n, c]


def fielder_hand(s, sx, skin):
    """Palm, four slightly curled fingers and a thumb, on the hand bone (fingers point down)."""
    W = JP("wrist." + s)
    parts = [ellipsoid(W + Vector((0.004 * sx, -0.008, -0.045)), (0.016, 0.038, 0.045), skin, "hand." + s, seg=12, rings=8)]
    for k, dy in enumerate((-0.03, -0.012, 0.006, 0.022)):
        L = (0.05, 0.056, 0.052, 0.042)[k]
        base = W + Vector((0.002 * sx, dy - 0.008, -0.085))
        mid = base + Vector((-0.006 * sx, -0.004, -L * 0.55))
        tip = mid + Vector((-0.014 * sx, -0.004, -L * 0.42))
        parts.append(tube(f"finger_{s}{k}", [base, mid, tip], [0.0085, 0.008, 0.0068], lambda i, a: skin,
                          lambda i: {"hand." + s: 1.0}, n=7))
    th0 = W + Vector((-0.008 * sx, -0.035, -0.035))
    parts.append(tube(f"thumb_{s}", [th0, th0 + Vector((-0.012 * sx, -0.016, -0.03)), th0 + Vector((-0.02 * sx, -0.02, -0.055))],
                      [0.011, 0.0095, 0.008], lambda i, a: skin, lambda i: {"hand." + s: 1.0}, n=7))
    return parts


def batting_glove(s, sx, glove, rolls, cuff):
    """The hand bone runs along the bat handle, so the glove is a mitt around that line: a cuffed wrist,
    padded finger rolls wrapping round the handle, and a thumb roll."""
    W, F = JP("wrist." + s), JP("fingers." + s)
    d = (F - W).normalized()
    parts = [tube(f"glove_cuff_{s}", [W - d * 0.045, W + d * 0.005], [(0.047, 0.05), (0.046, 0.049)],
                  lambda i, a: cuff, lambda i: [{"forearm." + s: 0.4, "hand." + s: 0.6}, {"hand." + s: 1.0}][i], n=16)]
    parts.append(tube(f"glove_body_{s}", [W, W + d * 0.04, F, F + d * 0.012],
                      [(0.044, 0.047), (0.045, 0.049), (0.04, 0.045), (0.026, 0.03)],
                      lambda i, a: glove, lambda i: {"hand." + s: 1.0}, n=16))
    for k in range(4):   # finger rolls: padded bands round the handle on the back of the glove
        c = W + d * (0.03 + 0.017 * k)
        bpy.ops.mesh.primitive_torus_add(major_radius=0.043 - 0.002 * k, minor_radius=0.0105, major_segments=18,
                                         minor_segments=6, location=c)
        r = bpy.context.active_object
        r.scale = (1.0, 1.1, 0.85)
        bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
        parts.append(_finish(r, rolls, "hand." + s))
    t0 = W + d * 0.02 + Vector((0, -0.045, 0))
    parts.append(tube(f"glove_thumb_{s}", [t0, t0 + d * 0.035 + Vector((0, -0.006, 0)), t0 + d * 0.06 + Vector((0, 0.004, 0))],
                      [0.013, 0.012, 0.009], lambda i, a: rolls, lambda i: {"hand." + s: 1.0}, n=8))
    return parts


def leg_pad(s, sx, pad, strap, buckle, top=0.66, wings=1.85, n_straps=3):
    """A batting pad: a curved shell over the front of the shin with vertical canes, a three-roll knee,
    side wings and a top flap over the thigh, held on by straps round the back of the calf."""
    K, A = JP("knee." + s), JP("ankle." + s)
    z0 = 0.12

    def axis(z):
        t = (z - A.z) / (K.z - A.z)
        return Vector((K.x, A.y + (K.y - A.y) * t - 0.01, z))

    def half_angle(z):
        if z < 0.5:
            return wings
        if z < 0.6:
            return wings - (wings - 1.3) * (z - 0.5) / 0.1
        return 1.3 - 0.35 * (z - 0.6) / max(0.01, top - 0.6)

    def fn(u, v):
        z = z0 + (top - z0) * v
        th = (u * 2 - 1) * half_angle(z)
        R = 0.078 + 0.012 * (th / wings) ** 2
        if 0.46 <= z <= 0.61:                                                  # the knee roll stands out; its ribs and the canes are relief
            R += 0.014 * math.sin(math.pi * (z - 0.46) / 0.15) * max(0.0, math.cos(th * 0.8))
        if z < 0.17:                                                           # instep: curls in at the bottom
            R -= 0.25 * (0.17 - z)
        c = axis(z)
        return c + Vector((math.sin(th) * R * sx, -math.cos(th) * R, 0))

    def w_fn(u, v):
        z = z0 + (top - z0) * v
        if z < 0.56:
            return {"shin." + s: 1.0}
        t = (z - 0.56) / max(0.01, top - 0.56)
        return {"shin." + s: 1 - 0.7 * t, "thigh." + s: 0.7 * t}

    parts = [surface(f"pad_{s}", fn, 18, 16, lambda u, v: pad, w_fn, thickness=0.022)]
    zs = (0.2, 0.32, 0.43)[:n_straps] if n_straps > 2 else (0.22, 0.4)
    for z in zs:   # straps: from wing to wing round the back of the calf
        c = axis(z) + Vector((0, 0.012, 0))
        th0 = wings * 0.92
        pts = []
        for k in range(17):
            th = th0 + (2 * math.pi - 2 * th0) * k / 16
            pts.append(c + Vector((math.sin(th) * 0.083 * sx, -math.cos(th) * 0.088, 0)))
        parts.append(tube(f"strap_{s}{z}", pts, [(0.003, 0.012)] * len(pts), lambda i, a: strap,
                          lambda i: {"shin." + s: 1.0}, n=6, up=(0, 0, 1)))
        bx = pts[3]
        parts.append(rbox(tuple(bx), (0.012, 0.012, 0.022), buckle, "shin." + s, bevel=0.003))
    return parts


def helmet_parts(shell, grille, strap):
    C = Vector((0, 0.006, 1.698))
    parts = []
    bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=20, radius=1, location=C)
    h = bpy.context.active_object
    h.scale = (0.124, 0.136, 0.13)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bm = bmesh.new()
    bm.from_mesh(h.data)
    # the rim drops from the brow at the front to the nape at the back
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.z < 1.655 - 0.42 * v.co.y], context="VERTS")
    bm.to_mesh(h.data)
    bm.free()
    _finish(h, shell, "head")
    mod = h.modifiers.new("solid", "SOLIDIFY")
    mod.thickness = 0.009
    mod.offset = 1.0
    bpy.context.view_layer.objects.active = h
    bpy.ops.object.modifier_apply(modifier=mod.name)
    parts.append(h)
    parts.append(ellipsoid((0, 0.0, 1.828), (0.022, 0.12, 0.012), shell, "head", seg=10, rings=6))          # crest ridge
    for x in (-0.05, 0.05):                                                                              # vents
        parts.append(ellipsoid((x, 0.03, 1.818), (0.012, 0.04, 0.008), mat("vent", "#05080d", 0.6), "head", seg=8, rings=4, rot=(0.0, x * 4, 0)))
    # peak
    bpy.ops.mesh.primitive_uv_sphere_add(segments=28, ring_count=8, radius=1, location=(0, -0.085, 1.722))
    pk = bpy.context.active_object
    pk.scale = (0.122, 0.09, 0.013)
    pk.rotation_euler = (0.16, 0, 0)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bm = bmesh.new()
    bm.from_mesh(pk.data)
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.y > -0.07], context="VERTS")
    bm.to_mesh(pk.data)
    bm.free()
    parts.append(_finish(pk, shell, "head"))
    # ear pieces with a bolt for the grille
    for sx in (1, -1):
        parts.append(ellipsoid((0.114 * sx, -0.014, 1.655), (0.012, 0.046, 0.05), shell, "head", seg=14, rings=10))
        parts.append(cyl((0.12 * sx, -0.03, 1.66), (0.127 * sx, -0.03, 1.66), 0.007, grille, "head", verts=10))
    # grille: three curved bars round the face and three uprights
    def arc(z, rx, ry, a0, a1, yo=0.0, sag=0.0):
        out = []
        for k in range(13):
            a = a0 + (a1 - a0) * k / 12
            out.append(Vector((math.sin(a) * rx, -math.cos(a) * ry + yo, z - sag * math.cos(a) ** 2)))
        return out
    bars = [arc(1.706, 0.123, 0.147, -1.25, 1.25), arc(1.655, 0.122, 0.15, -1.3, 1.3), arc(1.605, 0.11, 0.138, -1.2, 1.2, sag=0.012)]
    for k, pts in enumerate(bars):
        parts.append(tube(f"grille_{k}", pts, [0.0045] * len(pts), lambda i, a: grille, lambda i: {"head": 1.0}, n=6, up=(0, 0, 1)))
    for k, a in enumerate((-0.42, 0.0, 0.42)):
        top_ = Vector((math.sin(a) * 0.123, -math.cos(a) * 0.147, 1.706))
        bot = Vector((math.sin(a) * 0.11, -math.cos(a) * 0.138, 1.605 - 0.012 * math.cos(a) ** 2))
        mid = (top_ + bot) / 2 + Vector((0, -0.006, 0))
        parts.append(tube(f"grille_v{k}", [top_, mid, bot], [0.0042] * 3, lambda i, a: grille, lambda i: {"head": 1.0}, n=6))
    # neck guard at the back, and the chin strap
    # stem guard: two curved plates hanging from the back of the rim, following the neck
    for side in (-1, 1):
        def plate(u, v, side=side):
            a = side * (0.12 + 0.75 * u)                  # radians round from straight behind
            z = 1.6 - 0.075 * v
            r = 0.083 - 0.012 * v
            return Vector((math.sin(a) * r, 0.012 + math.cos(a) * r, z))
        parts.append(surface(f"stem_guard_{side}", plate, 6, 4, lambda u, v: shell, lambda u, v: {"head": 1.0}, thickness=0.01))
    parts.append(tube("chin_strap", [(-0.112, -0.02, 1.625), (-0.06, -0.06, 1.585), (0, -0.07, 1.57), (0.06, -0.06, 1.585), (0.112, -0.02, 1.625)],
                      [(0.006, 0.0025)] * 5, lambda i, a: strap, lambda i: {"head": 1.0}, n=6, up=(0, 0, 1)))
    return parts


def bat_parts(willow, grip):
    top = BAT_TOP
    xf = top.x - 0.02                          # face of the blade (it faces -x)
    zs, zt = top.z - 0.31, top.z - 0.86        # shoulder and toe
    rings, n_side = [], 9
    parts = []

    def section(z):
        t = (z - zt) / (zs - zt)               # 0 at the toe, 1 at the shoulder
        w = 0.054 * (1 - 0.85 * max(0.0, (0.035 - t) / 0.035) ** 2)
        spine = 0.042 + 0.023 * math.sin(math.pi * min(1.0, max(0.0, (t - 0.04) / 0.8)))
        edge = 0.036 - 0.014 * t
        pts = []
        for k in range(n_side + 1):            # the flat face, edge to edge
            y = w - 2 * w * k / n_side
            pts.append(Vector((xf, top.y + y * 0.96, z)))
        for k in range(n_side + 1):            # the back: thick edges rising to the spine
            y = -w + 2 * w * k / n_side
            q = abs(y) / w
            pts.append(Vector((xf + edge + (spine - edge) * (1 - q ** 1.6) ** 0.9 - 0.006 * q ** 6, top.y + y, z)))
        return pts

    verts, faces, fm, ws = [], [], [], []
    nz = 18
    for j in range(nz + 1):
        z = zt + (zs - zt) * j / nz
        ring = section(z)
        rings.append(list(range(len(verts), len(verts) + len(ring))))
        verts += ring
        ws += [{"bat": 1.0}] * len(ring)
    m = len(rings[0])
    for j in range(nz):
        for k in range(m):
            k2 = (k + 1) % m
            faces.append((rings[j][k], rings[j][k2], rings[j + 1][k2], rings[j + 1][k]))
            fm.append(willow)
    for ring, z in ((rings[0], zt), (rings[-1], zs)):
        c = sum((verts[i] for i in ring), Vector()) / len(ring)
        verts.append(c)
        ws.append({"bat": 1.0})
        ci = len(verts) - 1
        for k in range(m):
            faces.append((ring[k], ring[(k + 1) % m], ci))
            fm.append(willow)
    parts.append(mesh_obj("blade", verts, faces, fm, ws))
    # shoulders: blade narrowing into the splice and handle
    sh = []
    for k in range(6):
        u = k / 5
        z = zs + 0.05 * u
        sh.append((Vector((xf + 0.02, top.y, z)), (0.052 * (1 - u) + 0.019 * u, 0.026 * (1 - u) + 0.018 * u)))
    parts.append(tube("shoulders", [p for p, _ in sh], [r for _, r in sh], lambda i, a: willow,
                      lambda i: {"bat": 1.0}, n=14, up=(1, 0, 0)))
    # handle with a ribbed rubber grip and an end cap
    hp, hr = [], []
    for k in range(25):
        z = zs + 0.04 + (top.z + 0.012 - zs - 0.04) * k / 24
        hp.append(Vector((xf + 0.02, top.y, z)))
        hr.append(0.0172 + (0.0011 if k % 2 else 0.0))
    parts.append(tube("handle", hp, hr, lambda i, a: grip, lambda i: {"bat": 1.0}, n=12))
    return parts


def cap_parts(cap, button):
    c = ellipsoid((0, 0.008, 1.722), (0.095, 0.108, 0.114), cap, "head", seg=24, rings=14)
    bm = bmesh.new()
    bm.from_mesh(c.data)
    bmesh.ops.bisect_plane(bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:], plane_co=c.matrix_world.inverted() @ Vector((0, 0, 1.716)),
                           plane_no=(0, 0.22, 1), clear_inner=True)            # brow at the front, lower behind
    bm.to_mesh(c.data)
    bm.free()
    parts = [c, ellipsoid((0, 0.004, 1.835), (0.011, 0.011, 0.007), button, "head", seg=8, rings=4)]
    bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=8, radius=1, location=(0, -0.072, 1.736))
    b = bpy.context.active_object
    b.scale = (0.088, 0.1, 0.011)
    b.rotation_euler = (0.12, 0, 0)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bm = bmesh.new()
    bm.from_mesh(b.data)
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.y > -0.05], context="VERTS")
    bm.to_mesh(b.data)
    bm.free()
    parts.append(_finish(b, cap, "head"))
    return parts


# --------------------------------------------------------------------------
# the two characters
# --------------------------------------------------------------------------

def keeper_gear_parts():
    """Wicket-keeping pads and big gauntlets, skinned to the fielder rig and shown only on the keeper."""
    parts = []
    pad = mat("keeper_pad", "#f1efe6", 0.8)
    strap = mat("keeper_strap", "#16244d", 0.7)
    buckle = mat("buckle", "#c9ccd1", 0.35, 0.8)
    glove = mat("keeper_glove", "#e8dcc2", 0.75)
    web = mat("keeper_web", "#c9b48a", 0.8)
    for s, sx in (("L", 1), ("R", -1)):
        parts += leg_pad(s, sx, pad, strap, buckle, top=0.6, wings=1.55, n_straps=2)
        w = JP("wrist." + s)
        parts.append(limb(w + Vector((0, 0, 0.05)), w + Vector((0, 0, -0.01)), 0.052, 0.058, glove, "hand." + s, overlap=0.0))  # cuff
        parts.append(ellipsoid(w + Vector((0, -0.012, -0.075)), (0.068, 0.058, 0.092), glove, "hand." + s, seg=18, rings=12))  # mitt
        parts.append(ellipsoid(w + Vector((0, -0.052, -0.085)), (0.05, 0.02, 0.07), web, "hand." + s, seg=14, rings=8))   # palm
        for k in range(4):   # finger seams on the back of the mitt
            parts.append(ellipsoid(w + Vector((-0.03 + 0.02 * k, 0.046, -0.09)), (0.008, 0.012, 0.06), glove, "hand." + s, seg=8, rings=6))
    return parts


def build_body(kind):
    """kind: 'batsman' or 'fielder'. Returns list of mesh objects (weighted by bone name)."""
    bat = kind == "batsman"
    k = kind + "_"
    skin = mat("skin", "#a3704b", 0.55)
    face = mat("face", "#a3704b", 0.5)
    shirt = mat(k + "shirt", "#eda02c" if bat else "#2f5bc4", 0.86)
    trousers = mat(k + "trousers", "#1d2c55" if bat else "#1a2849", 0.88)
    trim = mat(k + "trim", "#1c2d59" if bat else "#f0c040", 0.75)
    shoe_up = mat("shoe", "#eeeee9", 0.55)
    sole = mat("sole", "#2a2a2a", 0.85)
    accent = mat(k + "shoe_accent", "#1c2d59" if bat else "#f0c040", 0.5)
    parts = shirt_parts(kind, shirt, 2400 if bat else 1700)
    parts += trouser_parts(kind, trousers, 2400 if bat else 1900)
    parts += neck_and_collar(kind, skin, trim)
    parts += head_parts(face, (30, 24) if bat else (28, 22))
    for s, sx in (("L", 1), ("R", -1)):
        parts.append(arm(kind, s, sx, skin))
        parts += shoe(s, sx, shoe_up, sole, accent)
        if bat:
            parts += batting_glove(s, sx, mat("glove", "#f4f2ec", 0.8), mat("glove_roll", "#e9e6dd", 0.85), trim)
            parts += leg_pad(s, sx, mat("pad", "#f3f1ea", 0.82), mat("pad_strap", "#e4e2db", 0.75), mat("buckle", "#c9ccd1", 0.35, 0.8))
        else:
            parts += fielder_hand(s, sx, skin)
    if bat:
        parts += helmet_parts(mat("helmet", "#17264c", 0.32), mat("grille", "#b7bec6", 0.28, 0.85), mat("strap", "#111111", 0.7))
        parts += bat_parts(mat("willow", "#e2c38b", 0.5), mat("grip", "#1d1d1d", 0.9))
    else:
        parts += cap_parts(mat("cap", "#16244d", 0.85), trim)
    return parts


def join(parts, name):
    """One mesh from many parts; every vertex keeps the position it was tailored in (P0) for the texture painter."""
    for p in parts:
        if "P0" not in p.data.attributes:
            a = p.data.attributes.new("P0", "FLOAT_VECTOR", "POINT")
            mw = p.matrix_world
            a.data.foreach_set("vector", np.array([(mw @ v.co)[:] for v in p.data.vertices], np.float32).ravel())
    bpy.ops.object.select_all(action="DESELECT")
    for p in parts:
        p.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    ob = bpy.context.active_object
    ob.name = ob.data.name = name
    return ob


def build_character(kind):
    rig = build_armature(kind, kind == "batsman")
    obs = [join(build_body(kind), kind + "_mesh")]
    if kind == "fielder":
        obs.append(join(keeper_gear_parts(), "keeper_gear"))       # its own mesh, shown only on the keeper
    for ob in obs:
        ob.parent = rig
        ob.modifiers.new("rig", "ARMATURE").object = rig
    EXTRAS[kind] = obs[1:]
    unwrap(obs)
    texture(kind, rig, obs)
    return rig, obs[0]


EXTRAS = {}
BAKE_AO = True
AO_FLOOR = 0.45     # the darkest crease keeps this much of its light
TEX = 1024
# share of the texture each material gets: faces are looked at, soles and straps are not
TEXEL = {"face": 1.9, "willow": 1.15, "sole": 0.45, "grip": 0.5, "strap": 0.4, "pad_strap": 0.5, "keeper_strap": 0.4, "grille": 0.5,
         "buckle": 0.5, "vent": 0.4, "keeper_pad": 0.75, "keeper_glove": 0.75, "keeper_web": 0.75}
SKIN = ("skin", "face")   # the rest is kit; two materials share one set of maps


def unwrap(obs):
    """Lay every part of the character out on one square."""
    bpy.ops.object.select_all(action="DESELECT")
    for ob in obs:
        ob.select_set(True)
        if not ob.data.uv_layers:
            ob.data.uv_layers.new(name="UVMap")
        while len(ob.data.uv_layers) > 1:
            ob.data.uv_layers.remove(ob.data.uv_layers[-1])
    bpy.context.view_layer.objects.active = obs[0]
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(70), island_margin=0.002)
    bpy.ops.uv.average_islands_scale()
    bpy.ops.object.mode_set(mode="OBJECT")
    for ob in obs:
        me = ob.data
        k = np.array([TEXEL.get(m.name, 1.0) for m in me.materials])
        mi = np.zeros(len(me.polygons), int)
        me.polygons.foreach_get("material_index", mi)
        n = np.zeros(len(me.polygons), int)
        me.polygons.foreach_get("loop_total", n)
        uv = np.zeros(len(me.loops) * 2, np.float32)
        me.uv_layers[0].data.foreach_get("uv", uv)
        uv = uv.reshape(-1, 2) * np.repeat(k[mi], n)[:, None]
        me.uv_layers[0].data.foreach_set("uv", uv.astype(np.float32).ravel())
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.select_all(action="SELECT")
    bpy.ops.uv.pack_islands(rotate=True, scale=True, margin_method="FRACTION", margin=0.004)
    bpy.ops.object.mode_set(mode="OBJECT")


def bake_image(obs, kind_, setup=None, samples=1, name="bake", hide=()):
    """Bake one pass of all the objects into a float image and return it as an array, bottom row first."""
    sc = bpy.context.scene
    img = bpy.data.images.new(name, TEX, TEX, float_buffer=True, alpha=False)
    img.colorspace_settings.name = "Non-Color"
    img.generated_color = (0, 0, 0, 1)
    sc.cycles.samples = samples
    for i, ob in enumerate(obs):
        for m in ob.data.materials:
            nt = m.node_tree
            t = nt.nodes.get("bake_target") or nt.nodes.new("ShaderNodeTexImage")
            t.name, t.image = "bake_target", img
            nt.nodes.active = t
            if setup:
                setup(m)
        bpy.ops.object.select_all(action="DESELECT")
        ob.select_set(True)
        bpy.context.view_layer.objects.active = ob
        for h in (hide if i == 0 else ()):
            h.hide_render = True
        bpy.ops.object.bake(type=kind_, use_clear=False, margin=4, margin_type="EXTEND")
        for h in hide:
            h.hide_render = False
    px = np.zeros(TEX * TEX * 4, np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    return px.reshape(TEX, TEX, 4)[..., :3].astype(float)


def texture(kind, rig, obs):
    """Bake where every texel is, what it is made of and how sheltered it is; paint the maps from that; and give the
    character two materials (skin and kit) that share them."""
    addon_utils.enable("cycles", default_set=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    if sc.world is None:
        sc.world = bpy.data.worlds.new("bake_world")
    sc.world.light_settings.distance = 0.1
    mats = []
    for ob in obs:
        mats += [m for m in ob.data.materials if m not in mats]
    info = []
    for m in mats:
        b = m.node_tree.nodes.get("Principled BSDF")
        c = np.array(b.inputs["Base Color"].default_value[:3])
        srgb = np.where(c <= 0.0031308, c * 12.92, 1.055 * np.maximum(c, 1e-9) ** (1 / 2.4) - 0.055)
        info.append((m.name, srgb, b.inputs["Roughness"].default_value, b.inputs["Metallic"].default_value))

    def emit(m, link):
        nt = m.node_tree
        e = nt.nodes.get("emit") or nt.nodes.new("ShaderNodeEmission")
        e.name = "emit"
        nt.links.new(e.outputs[0], nt.nodes["Material Output"].inputs["Surface"])
        for x in list(e.inputs["Color"].links):
            nt.links.remove(x)
        link(nt, e)

    def where(nt, e):
        a, add = nt.nodes.new("ShaderNodeAttribute"), nt.nodes.new("ShaderNodeVectorMath")
        a.attribute_name = "P0"
        add.inputs[1].default_value = (1, 1, 1)                   # keeps every baked value positive
        nt.links.new(a.outputs["Vector"], add.inputs[0])
        nt.links.new(add.outputs[0], e.inputs["Color"])

    def which(m):
        v = (mats.index(m) + 1) / 64
        emit(m, lambda nt, e: setattr(e.inputs["Color"], "default_value", (v, v, v, 1)))

    pos = bake_image(obs, "EMIT", lambda m: emit(m, where)) - 1
    ids = np.rint(bake_image(obs, "EMIT", which)[..., 0] * 64).astype(int) - 1
    ao = np.ones((TEX, TEX))
    if BAKE_AO:
        # shelter is baked with the limbs spread and the bat held clear, so only creases that stay creases are shaded
        pbs = rig.pose.bones
        for s, sx in (("L", 1), ("R", -1)):
            set_rot(pbs["upper_arm." + s], limb_R(0.15, 0.55, sx=sx))
            set_rot(pbs["thigh." + s], limb_R(0.0, 0.1, sx=sx))
        if "bat" in pbs:
            pbs["bat"].matrix = Matrix.Translation((-0.5, 0.0, 0.0)) @ pbs["bat"].matrix
        bpy.context.view_layer.update()
        ao = AO_FLOOR + (1 - AO_FLOOR) * bake_image(obs, "AO", samples=48, hide=obs[1:])[..., 0]
        for pb in pbs:
            pb.matrix_basis = Matrix.Identity(4)
        bpy.context.view_layer.update()
    print(kind, "texture used:", round(float((ids >= 0).mean()), 2), "triangles:", [sum(len(p.vertices) - 2 for p in ob.data.polygons) for ob in obs])
    os.makedirs(PREVIEW, exist_ok=True)
    files = {}
    for (name, size, q), img in zip((("colour", None, 84), ("normal", None, 78), ("finish", TEX // 2, 78)), tex.paint(kind, pos, ids, ao, info)):
        files[name] = os.path.join(PREVIEW, f"{kind}_{name}.jpg")
        tex.save(img, files[name], size, q)
    maps = {n: bpy.data.images.load(f) for n, f in files.items()}
    out = {}
    for name in ("skin", "kit"):
        m = bpy.data.materials.new(name + "_" + kind)
        m.use_nodes = True
        nt = m.node_tree
        b = nt.nodes.get("Principled BSDF")

        def image(key, data):
            t = nt.nodes.new("ShaderNodeTexImage")
            t.image = maps[key]
            if data:
                t.image.colorspace_settings.name = "Non-Color"
            return t.outputs["Color"]

        nt.links.new(image("colour", False), b.inputs["Base Color"])
        nm, sep = nt.nodes.new("ShaderNodeNormalMap"), nt.nodes.new("ShaderNodeSeparateColor")
        nt.links.new(image("normal", True), nm.inputs["Color"])
        nt.links.new(nm.outputs[0], b.inputs["Normal"])
        nt.links.new(image("finish", True), sep.inputs[0])
        nt.links.new(sep.outputs["Green"], b.inputs["Roughness"])
        nt.links.new(sep.outputs["Blue"], b.inputs["Metallic"])
        out[name] = m
    for ob in obs:
        me = ob.data
        kinds = ["skin" if m.name in SKIN else "kit" for m in me.materials]
        order = sorted(set(kinds))
        idx = [order.index(kinds[p.material_index]) for p in me.polygons]
        me.materials.clear()
        for n in order:
            me.materials.append(out[n])
        me.polygons.foreach_set("material_index", idx)
        me.attributes.remove(me.attributes["P0"])
        me.update()


# --------------------------------------------------------------------------
# posing helpers
#   Rotations are given in world terms and converted into each bone's frame:
#   bend  > 0 : tip tilts toward -Y (the chest side)   [about world X]
#   yaw   > 0 : turns counter-clockwise seen from above [about world Z]
#   lean  > 0 : tip tilts toward +X                     [about world Y]
# --------------------------------------------------------------------------

def Rw(bend=0.0, yaw=0.0, lean=0.0):
    return Matrix.Rotation(yaw, 3, "Z") @ Matrix.Rotation(lean, 3, "Y") @ Matrix.Rotation(bend, 3, "X")


def limb_R(fwd=0.0, out=0.0, sx=1):
    """Swing a downward limb forward (toward -Y) by fwd and outward (away from body) by out."""
    return Matrix.Rotation(-out * sx, 3, "Y") @ Matrix.Rotation(-fwd, 3, "X")


_prev_euler = {}


def set_rot(pb, R):
    M = pb.bone.matrix_local.to_3x3()
    L = M.inverted() @ R @ M
    key = (pb.id_data.name, pb.name)
    prev = _prev_euler.get(key)
    e = L.to_euler("XYZ", prev) if prev is not None else L.to_euler("XYZ")
    pb.rotation_euler = e
    _prev_euler[key] = e.copy()


def set_loc(pb, world_off):
    M = pb.bone.matrix_local.to_3x3()
    pb.location = M.inverted() @ Vector(world_off)


def add_empty(name, parent=None):
    e = bpy.data.objects.new(name, None)
    bpy.context.collection.objects.link(e)
    e.empty_display_size = 0.05
    e.rotation_mode = "XYZ"
    if parent:
        e.parent = parent
    return e


def bone_world(rig, bone):
    return rig.matrix_world @ rig.data.bones[bone].matrix_local


def bone_tail_world(rig, bone):
    return rig.matrix_world @ rig.data.bones[bone].tail_local


def key_all(objs_and_paths, frame):
    for ob, path in objs_and_paths:
        ob.keyframe_insert(data_path=path, frame=frame)


# --------------------------------------------------------------------------
# batsman control rig (IK hands on the bat handle, IK feet)
# --------------------------------------------------------------------------

GRIP_TOP = -0.07   # fingertip target of the top hand, below the top of the handle
GRIP_BOT = -0.18


def setup_batsman_controls(rig):
    vl = bpy.context.view_layer
    C = {}
    bat = add_empty("ctl_bat")
    bat.location = BAT_TOP
    C["bat"] = bat
    vl.update()

    def matched(name, bone, pos, parent):
        e = add_empty(name, parent)
        R = bone_world(rig, bone).to_3x3().to_4x4()
        vl.update()
        e.matrix_world = Matrix.Translation(Vector(pos)) @ R
        return e

    C["tgt_bat"] = matched("tgt_bat", "bat", BAT_TOP, bat)
    C["gripL"] = matched("gripL", "hand.L", BAT_TOP + Vector((0, 0, GRIP_TOP)), bat)
    C["gripR"] = matched("gripR", "hand.R", BAT_TOP + Vector((0, 0, GRIP_BOT)), bat)
    for s in ("L", "R"):
        f = matched("foot" + s, "foot." + s, bone_tail_world(rig, "foot." + s), None)
        C["foot" + s] = f
        C["foot" + s + "_rest"] = f.rotation_euler.copy()
        C["knee" + s] = add_empty("knee" + s)
        C["elbow" + s] = add_empty("elbow" + s)
    vl.update()

    pbs = rig.pose.bones
    c = pbs["bat"].constraints.new("COPY_TRANSFORMS")
    c.target = C["tgt_bat"]
    for s in ("L", "R"):
        ik = pbs["hand." + s].constraints.new("IK")
        ik.target = C["grip" + s]
        ik.chain_count = 3
        ik.use_tail = True
        ik.use_rotation = True
        ik.pole_target = C["elbow" + s]
        ik.pole_angle = math.radians(-90)
        ik = pbs["foot." + s].constraints.new("IK")
        ik.target = C["foot" + s]
        ik.chain_count = 3
        ik.use_tail = True
        ik.use_rotation = True
        ik.pole_target = C["knee" + s]
        ik.pole_angle = math.radians(-90)
    return C


BAT_BASE = {
    "bat": ((0.02, -0.25, 0.94), (0.0, 0.3, 0.0)),        # grip-top position, (twist, swing, yaw)
    "footL": ((0.27, -0.17, 0.03), 0.35),                  # toe position, yaw
    "footR": ((-0.2, -0.16, 0.03), 0.05),
    "kneeL": (0.4, -0.9, 0.5), "kneeR": (-0.25, -0.9, 0.5),
    "elbowL": (0.45, -0.25, 1.05), "elbowR": (-0.35, -0.35, 0.95),
    "hips": ((0.0, 0.0, -0.07), (0.0, 0.0, 0.0)),
    "spine": (0.14, 0.0, 0.0), "chest": (0.12, 0.05, 0.0),
    "neck": (0.02, 0.35, 0.0), "head": (0.06, 1.0, 0.08),
}


def P(base=None, **kw):
    d = dict(base or BAT_BASE)
    d.update(kw)
    return d


def apply_batsman_pose(rig, C, pose, frame):
    b = C["bat"]
    b.location = pose["bat"][0]
    b.rotation_euler = pose["bat"][1]
    b.keyframe_insert("location", frame=frame)
    b.keyframe_insert("rotation_euler", frame=frame)
    for s in ("L", "R"):
        f = C["foot" + s]
        loc, yaw = pose["foot" + s]
        f.location = loc
        r = C["foot" + s + "_rest"].copy()
        r.z += yaw
        f.rotation_euler = r
        f.keyframe_insert("location", frame=frame)
        f.keyframe_insert("rotation_euler", frame=frame)
        for k in ("knee", "elbow"):
            C[k + s].location = pose[k + s]
            C[k + s].keyframe_insert("location", frame=frame)
    pbs = rig.pose.bones
    off, rot = pose["hips"]
    set_loc(pbs["hips"], off)
    set_rot(pbs["hips"], Rw(*rot))
    pbs["hips"].keyframe_insert("location", frame=frame)
    pbs["hips"].keyframe_insert("rotation_euler", frame=frame)
    for n in ("spine", "chest", "neck", "head"):
        set_rot(pbs[n], Rw(*pose[n]))
        pbs[n].keyframe_insert("rotation_euler", frame=frame)


# --------------------------------------------------------------------------
# fielder poses (plain FK)
# --------------------------------------------------------------------------

F_BASE = {
    "hips": ((0, 0, 0), (0, 0, 0)), "spine": (0.02, 0, 0), "chest": (0.02, 0, 0), "neck": (0, 0, 0), "head": (0, 0, 0),
    "uaL": (0.05, 0.12), "uaR": (0.05, 0.12), "faL": 0.25, "faR": 0.25, "hL": 0.0, "hR": 0.0,
    "thL": (0.0, 0.03), "thR": (0.0, 0.03), "shL": 0.05, "shR": 0.05, "ftL": 0.0, "ftR": 0.0,
}


def F(base=None, **kw):
    d = dict(base or F_BASE)
    d.update(kw)
    return d


def apply_fielder_pose(rig, pose, frame):
    pbs = rig.pose.bones
    off, rot = pose["hips"]
    set_loc(pbs["hips"], off)
    set_rot(pbs["hips"], Rw(*rot))
    pbs["hips"].keyframe_insert("location", frame=frame)
    pbs["hips"].keyframe_insert("rotation_euler", frame=frame)
    for n in ("spine", "chest", "neck", "head"):
        set_rot(pbs[n], Rw(*pose[n]))
    for s, sx in (("L", 1), ("R", -1)):
        set_rot(pbs["upper_arm." + s], limb_R(*pose["ua" + s], sx=sx))
        set_rot(pbs["forearm." + s], Matrix.Rotation(-pose["fa" + s], 3, "X"))
        set_rot(pbs["hand." + s], Matrix.Rotation(-pose["h" + s], 3, "X"))
        set_rot(pbs["thigh." + s], limb_R(*pose["th" + s], sx=sx))
        set_rot(pbs["shin." + s], Matrix.Rotation(pose["sh" + s], 3, "X"))
        set_rot(pbs["foot." + s], Matrix.Rotation(pose["ft" + s], 3, "X"))
    for pb in pbs:
        if pb.name not in ("root", "hips", "bat"):
            pb.keyframe_insert("rotation_euler", frame=frame)


def mirror_run(p):
    """Swap left/right limbs of a fielder pose (for the second half of a run cycle)."""
    q = dict(p)
    for a, b in (("uaL", "uaR"), ("faL", "faR"), ("thL", "thR"), ("shL", "shR"), ("ftL", "ftR"), ("hL", "hR")):
        q[a], q[b] = p[b], p[a]
    return q


# --------------------------------------------------------------------------
# preview
# --------------------------------------------------------------------------

def setup_preview_scene():
    addon_utils.enable("cycles", default_set=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 12
    sc.render.resolution_x = 480
    sc.render.resolution_y = 480
    world = bpy.data.worlds.new("w")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs[0].default_value = (0.02, 0.05, 0.06, 1)
    world.node_tree.nodes["Background"].inputs[1].default_value = 0.8
    sc.world = world
    bpy.ops.mesh.primitive_plane_add(size=6)
    g = bpy.context.active_object
    g.data.materials.append(mat("preview_grass", "#3a7e43", 0.9))
    sun = bpy.data.lights.new("sun", "SUN")
    sun.energy = 3.5
    so = bpy.data.objects.new("sun", sun)
    so.rotation_euler = Euler((math.radians(50), math.radians(10), math.radians(-30)))
    sc.collection.objects.link(so)
    cam = bpy.data.cameras.new("cam")
    cam.lens = 50
    co = bpy.data.objects.new("cam", cam)
    sc.collection.objects.link(co)
    sc.camera = co
    return co


def aim(cam, loc, target):
    cam.location = loc
    d = Vector(target) - Vector(loc)
    cam.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def render(path, cam, loc, target=(0, 0, 0.9)):
    aim(cam, loc, target)
    bpy.context.scene.render.filepath = path
    bpy.ops.render.render(write_still=True)


# --------------------------------------------------------------------------
# clips
# --------------------------------------------------------------------------

CONTACT = 5 / FPS          # every batting shot meets the ball at this time
RELEASE = 0.55             # bowler lets go of the ball at this time in "bowl"

# waiting for the ball: hips back and bent forward a little, so the arms hang clear of the shirt while the head,
# feet and pads stay exactly where the hit and LBW checks expect them
STANCE = P(bat=((-0.03, -0.34, 1.0), (0.0, 0.3, 0.0)), hips=((0.0, 0.04, -0.07), (0.0, 0.0, 0.0)),
           spine=(0.19, 0.03, 0.0), chest=(0.16, 0.14, 0.0), neck=(-0.026, 0.29, 0.0), head=(0.014, 0.94, 0.08),
           elbowL=(0.365, -0.23, 0.98), elbowR=(-0.32, -0.02, 0.8))
BACKLIFT = P(
    bat=((-0.04, -0.32, 1.236), (0.0, 1.85, 0.0)), hips=((0.0, 0.046, -0.07), (0.0, 0.0, 0.0)),
    footL=((0.33, -0.17, 0.05), 0.35),
    spine=(0.179, 0.007, 0.0), chest=(0.148, -0.044, 0.0), neck=(-0.034, 0.339, 0.0), head=(0.006, 1.039, 0.08),
    elbowL=(0.3, -0.2, 1.5), elbowR=(-0.891, -0.6, 1.3),
)


def shot(contact, follow, hold=None, extra=None):
    """Standard shot timeline: backlift -> contact at CONTACT -> follow-through -> hold -> stance."""
    keys = [(0.0, BACKLIFT), (CONTACT, contact), (0.45, follow), (0.9, hold or follow), (1.4, STANCE)]
    if extra:
        keys += extra
        keys.sort(key=lambda k: k[0])
    return keys


FRONT = dict(
    footR=((-0.22, -0.15, 0.03), 0.25),
    hips=((0.2, 0.0, -0.14), (0.05, 0.15, 0.12)),
    spine=(0.25, 0.05, 0.05), chest=(0.18, 0.1, 0.0), neck=(0.1, 0.3, 0.0), head=(0.25, 0.8, 0.1),
    kneeL=(0.9, -0.9, 0.5), elbowL=(0.8, -0.2, 1.1), elbowR=(0.0, -0.6, 0.9),
)
THRU = dict(
    footR=((-0.14, -0.2, 0.09), 0.5),
    hips=((0.24, 0.0, -0.1), (0.0, 0.35, 0.1)),
    spine=(0.1, 0.15, 0.0), chest=(0.05, 0.35, 0.0), neck=(0.05, 0.2, 0.0), head=(0.12, 0.55, 0.0),
    elbowL=(0.7, 0.3, 1.7), elbowR=(0.4, -0.5, 1.4),
)
BACKFOOT = dict(
    hips=((-0.08, -0.08, -0.08), (0.02, 0.25, -0.05)),
    spine=(0.08, 0.1, 0.0), chest=(0.02, 0.2, 0.0), neck=(0.0, 0.3, 0.0), head=(0.05, 0.7, 0.0),
    kneeL=(0.5, -0.9, 0.5), kneeR=(-0.3, -1.0, 0.5),
)

BATSMAN_CLIPS = {
    "stance": [(0.0, STANCE), (0.5, P(STANCE, bat=((-0.03, -0.34, 1.02), (0.0, 0.42, 0.0)))), (1.0, STANCE)],
    "backlift": [(0.0, STANCE), (0.35, BACKLIFT), (0.5, BACKLIFT)],
    "straight": shot(
        P(bat=((0.34, -0.3, 0.86), (0.0, -0.12, 0.05)), footL=((0.68, -0.2, 0.03), 0.55), **FRONT),
        P(bat=((0.3, -0.12, 1.4), (0.0, -2.5, 0.1)), footL=((0.68, -0.2, 0.03), 0.55), **THRU),
        P(bat=((0.22, -0.08, 1.45), (0.0, -2.8, 0.1)), footL=((0.68, -0.2, 0.03), 0.55), **THRU)),
    "off": shot(
        P(bat=((0.34, -0.36, 0.86), (0.0, -0.1, -0.35)), footL=((0.62, -0.34, 0.03), 0.15), **FRONT),
        P(bat=((0.22, -0.34, 1.35), (0.0, -2.4, -0.9)), footL=((0.62, -0.34, 0.03), 0.15), **THRU),
        P(bat=((0.16, -0.3, 1.4), (0.0, -2.7, -1.0)), footL=((0.62, -0.34, 0.03), 0.15), **THRU)),
    "leg": shot(
        P(bat=((0.32, -0.22, 0.85), (0.0, -0.15, 0.4)), footL=((0.62, -0.08, 0.03), 0.7), **FRONT),
        P(bat=((0.28, 0.05, 1.15), (0.0, -1.9, 1.3)), footL=((0.62, -0.08, 0.03), 0.7),
          **dict(THRU, hips=((0.2, 0.0, -0.1), (0.0, 0.5, 0.05)), chest=(0.05, 0.6, 0.0), head=(0.12, 0.3, 0.0))),
        None),
    "pull": shot(
        P(bat=((0.12, -0.3, 1.12), (-1.45, 0.0, 0.15)), footL=((0.2, -0.02, 0.03), 1.1), footR=((-0.3, -0.3, 0.03), 0.9),
          elbowL=(0.4, -0.5, 1.3), elbowR=(-0.2, -0.7, 1.1), **BACKFOOT),
        P(bat=((0.1, 0.12, 1.3), (-1.45, 0.0, 2.6)), footL=((0.2, -0.02, 0.03), 1.1), footR=((-0.3, -0.3, 0.06), 1.3),
          elbowL=(0.4, 0.4, 1.4), elbowR=(0.2, -0.5, 1.3),
          **dict(BACKFOOT, hips=((-0.05, -0.05, -0.08), (0.0, 0.7, 0.0)), chest=(0.0, 0.7, 0.0), head=(0.05, 0.2, 0.0))),
        None),
    "cut": shot(
        P(bat=((0.1, -0.4, 1.1), (-1.0, 0.0, 0.3)), footR=((-0.12, -0.42, 0.03), -0.2), footL=((0.26, -0.2, 0.03), 0.2),
          elbowL=(0.4, -0.6, 1.3), elbowR=(-0.3, -0.7, 1.0), **BACKFOOT),
        P(bat=((-0.05, -0.45, 0.95), (-1.0, 0.0, -0.9)), footR=((-0.12, -0.42, 0.03), -0.2), footL=((0.26, -0.2, 0.03), 0.2),
          elbowL=(0.3, -0.8, 1.2), elbowR=(-0.4, -0.7, 1.0),
          **dict(BACKFOOT, chest=(0.05, -0.1, 0.0), head=(0.05, 0.9, 0.0))),
        None),
    "block": shot(
        P(bat=((0.36, -0.25, 0.86), (0.0, 0.12, 0.0)), footL=((0.62, -0.2, 0.03), 0.5),
          **dict(FRONT, head=(0.35, 0.85, 0.12), elbowL=(0.7, -0.2, 1.35))),
        P(bat=((0.36, -0.25, 0.86), (0.0, 0.15, 0.0)), footL=((0.62, -0.2, 0.03), 0.5),
          **dict(FRONT, head=(0.35, 0.85, 0.12), elbowL=(0.7, -0.2, 1.35))),
        None),
    "loft": shot(
        P(bat=((0.3, -0.3, 0.9), (0.0, -0.25, 0.05)), footL=((0.66, -0.2, 0.03), 0.55), **FRONT),
        P(bat=((0.18, -0.05, 1.6), (0.0, -3.0, 0.1)), footL=((0.66, -0.2, 0.03), 0.55),
          **dict(THRU, hips=((0.2, 0.0, -0.04), (-0.05, 0.3, 0.05)), chest=(-0.1, 0.35, 0.0), head=(-0.15, 0.55, 0.0))),
        None),
    "leave": [(0.0, BACKLIFT),
              (0.25, P(bat=((0.0, -0.05, 1.52), (0.0, 1.0, 0.0)), elbowL=(0.4, -0.3, 1.6), elbowR=(-0.3, -0.3, 1.6), head=(0.08, 1.1, 0.1))),
              (0.8, P(bat=((0.0, -0.05, 1.52), (0.0, 1.0, 0.0)), elbowL=(0.4, -0.3, 1.6), elbowR=(-0.3, -0.3, 1.6), head=(0.08, 1.1, 0.1))),
              (1.2, STANCE)],
}

# ---------------- more shots ----------------
# Blender frame for the batsman: bowler at +X, off side at -Y, up +Z.
# bat = (grip-top position, (tilt about X, swing about Y, yaw about Z)).
PUNCH_FEET = dict(footR=((-0.3, -0.3, 0.03), 0.25), footL=((0.18, -0.2, 0.03), 0.3))
BACK_UP = dict(BACKFOOT, hips=((-0.08, -0.08, -0.03), (0.02, 0.2, 0.0)),
               spine=(0.1, 0.1, 0.0), chest=(0.05, 0.15, 0.0), head=(0.12, 0.7, 0.05))
SWEEP_BODY = dict(
    footL=((0.6, -0.32, 0.03), 0.35), footR=((-0.3, -0.06, 0.07), -0.3),
    hips=((0.12, -0.02, -0.4), (0.35, 0.2, 0.1)),
    spine=(0.3, 0.1, 0.0), chest=(0.15, 0.1, 0.0), neck=(0.15, 0.4, 0.0), head=(0.3, 0.8, 0.1),
    kneeL=(0.9, -0.8, 0.6), kneeR=(-0.1, -0.9, 0.1), elbowL=(0.6, -0.5, 0.8), elbowR=(0.1, -0.7, 0.6),
)
SCOOP_BODY = dict(
    footL=((0.55, -0.25, 0.03), 0.3), footR=((-0.22, -0.12, 0.07), 0.1),
    hips=((0.18, -0.05, -0.36), (0.45, 0.35, 0.0)),
    spine=(0.3, 0.1, 0.0), chest=(0.1, 0.1, 0.0), neck=(0.05, 0.3, 0.0), head=(0.3, 0.6, 0.0),
    kneeL=(0.9, -0.8, 0.6), kneeR=(-0.1, -0.9, 0.1), elbowL=(0.6, -0.6, 0.8), elbowR=(0.2, -0.7, 0.7),
)
DUCK = P(bat=((-0.2, -0.05, 0.62), (0.0, 0.6, 0.0)), footL=((0.3, -0.2, 0.03), 0.35), footR=((-0.2, -0.18, 0.03), 0.1),
         hips=((-0.1, 0.05, -0.45), (0.9, -0.1, 0.0)), spine=(0.45, 0.0, 0.0), chest=(0.2, 0.0, 0.0),
         neck=(0.4, 0.3, 0.0), head=(0.5, 0.3, 0.0), kneeL=(0.6, -1.0, 0.4), kneeR=(-0.2, -1.0, 0.4),
         elbowL=(0.1, -0.5, 0.8), elbowR=(-0.4, -0.4, 0.7))

BATSMAN_CLIPS.update({
    "on_drive": shot(
        P(bat=((0.34, -0.26, 0.86), (0.0, -0.12, 0.35)), footL=((0.64, -0.1, 0.03), 0.75),
          **dict(FRONT, hips=((0.2, 0.0, -0.14), (0.05, 0.3, 0.12)))),
        P(bat=((0.3, 0.0, 1.4), (0.0, -2.5, 0.5)), footL=((0.64, -0.1, 0.03), 0.75),
          **dict(THRU, hips=((0.24, 0.0, -0.1), (0.0, 0.55, 0.1)), chest=(0.05, 0.5, 0.0))),
        None),
    "sq_drive": shot(
        P(bat=((0.24, -0.44, 0.84), (0.0, -0.08, -0.75)), footL=((0.55, -0.45, 0.03), -0.05), **FRONT),
        P(bat=((0.12, -0.42, 1.3), (0.0, -2.3, -1.2)), footL=((0.55, -0.45, 0.03), -0.05),
          **dict(THRU, hips=((0.2, 0.0, -0.1), (0.0, 0.1, 0.1)), chest=(0.05, 0.1, 0.0))),
        None),
    "glance": shot(
        P(bat=((0.3, -0.2, 0.86), (0.0, -0.05, 0.9)), footL=((0.6, -0.12, 0.03), 0.6), **FRONT),
        P(bat=((0.24, -0.08, 1.0), (0.0, -0.45, 1.4)), footL=((0.6, -0.12, 0.03), 0.6),
          **dict(FRONT, hips=((0.2, 0.0, -0.13), (0.05, 0.3, 0.1)))),
        None),
    "late_cut": shot(
        P(bat=((0.0, -0.45, 1.02), (-1.0, 0.0, -0.3)), footR=((-0.16, -0.42, 0.03), -0.35), footL=((0.22, -0.22, 0.03), 0.1),
          elbowL=(0.4, -0.6, 1.3), elbowR=(-0.3, -0.7, 1.0), **dict(BACKFOOT, chest=(0.05, -0.2, 0.0), head=(0.1, 1.0, 0.0))),
        P(bat=((-0.12, -0.45, 0.92), (-1.05, 0.0, -0.95)), footR=((-0.16, -0.42, 0.03), -0.35), footL=((0.22, -0.22, 0.03), 0.1),
          elbowL=(0.3, -0.8, 1.2), elbowR=(-0.4, -0.7, 1.0), **dict(BACKFOOT, chest=(0.05, -0.3, 0.0), head=(0.1, 1.2, 0.0))),
        None),
    "punch": shot(
        P(bat=((0.2, -0.36, 1.02), (0.0, -0.06, -0.15)), elbowL=(0.6, -0.4, 1.4), elbowR=(-0.1, -0.6, 1.1), **PUNCH_FEET, **BACK_UP),
        P(bat=((0.3, -0.32, 1.3), (0.0, -1.25, -0.2)), elbowL=(0.7, -0.3, 1.6), elbowR=(0.1, -0.6, 1.3), **PUNCH_FEET, **BACK_UP),
        None),
    "back_def": shot(
        P(bat=((0.2, -0.3, 1.05), (0.0, 0.1, 0.0)), elbowL=(0.5, -0.3, 1.5), elbowR=(-0.2, -0.5, 1.1),
          **PUNCH_FEET, **dict(BACK_UP, head=(0.3, 0.8, 0.1))),
        P(bat=((0.2, -0.3, 1.05), (0.0, 0.12, 0.0)), elbowL=(0.5, -0.3, 1.5), elbowR=(-0.2, -0.5, 1.1),
          **PUNCH_FEET, **dict(BACK_UP, head=(0.3, 0.8, 0.1))),
        None),
    "hook": shot(
        P(bat=((0.1, -0.25, 1.45), (-1.55, 0.0, 0.35)), footR=((-0.3, -0.28, 0.03), 1.3), footL=((0.12, 0.05, 0.03), 1.3),
          elbowL=(0.4, -0.5, 1.6), elbowR=(-0.2, -0.6, 1.4),
          **dict(BACKFOOT, hips=((-0.08, -0.05, -0.04), (-0.05, 0.4, 0.0)), chest=(-0.05, 0.3, 0.0), head=(-0.05, 0.5, 0.0))),
        P(bat=((-0.05, 0.2, 1.65), (-1.7, 0.0, 2.9)), footR=((-0.3, -0.28, 0.06), 1.6), footL=((0.12, 0.05, 0.03), 1.3),
          elbowL=(0.4, 0.4, 1.7), elbowR=(0.1, -0.4, 1.6),
          **dict(BACKFOOT, hips=((-0.08, 0.0, -0.04), (-0.05, 1.0, 0.0)), chest=(-0.05, 0.8, 0.0), head=(-0.05, 0.3, 0.0))),
        None),
    "upper_cut": shot(
        P(bat=((0.1, -0.42, 1.45), (-1.95, 0.0, 0.2)), footR=((-0.15, -0.4, 0.03), -0.3), footL=((0.22, -0.2, 0.03), 0.1),
          elbowL=(0.3, -0.7, 1.6), elbowR=(-0.3, -0.7, 1.4),
          **dict(BACKFOOT, hips=((-0.1, -0.05, -0.05), (-0.1, 0.15, 0.0)), spine=(-0.05, 0.1, 0.0), chest=(-0.05, 0.0, 0.0), head=(-0.1, 0.9, 0.0))),
        P(bat=((-0.05, -0.4, 1.65), (-2.3, 0.0, -0.7)), footR=((-0.15, -0.4, 0.03), -0.3), footL=((0.22, -0.2, 0.03), 0.1),
          elbowL=(0.3, -0.7, 1.8), elbowR=(-0.3, -0.7, 1.6),
          **dict(BACKFOOT, hips=((-0.1, -0.05, -0.05), (-0.12, 0.1, 0.0)), spine=(-0.1, 0.0, 0.0), chest=(-0.1, -0.1, 0.0), head=(-0.2, 1.0, 0.0))),
        None),
    "loft_off": shot(
        P(bat=((0.3, -0.38, 0.9), (0.0, -0.25, -0.4)), footL=((0.58, -0.4, 0.03), 0.1), **FRONT),
        P(bat=((0.15, -0.3, 1.6), (0.0, -2.9, -0.9)), footL=((0.58, -0.4, 0.03), 0.1),
          **dict(THRU, hips=((0.18, 0.0, -0.05), (-0.05, 0.2, 0.05)), chest=(-0.1, 0.2, 0.0), head=(-0.15, 0.6, 0.0))),
        None),
    "slog": shot(
        P(bat=((0.28, -0.2, 0.95), (-0.4, -0.25, 0.6)), footL=((0.5, 0.05, 0.03), 0.9), **FRONT),
        P(bat=((0.05, 0.25, 1.55), (-1.6, 0.0, 2.8)), footL=((0.5, 0.05, 0.03), 0.9),
          **dict(THRU, hips=((0.15, 0.05, -0.06), (-0.05, 0.8, 0.05)), chest=(-0.05, 0.7, 0.0), head=(-0.1, 0.3, 0.0),
                 elbowL=(0.3, 0.5, 1.8), elbowR=(0.1, -0.3, 1.6))),
        None),
    "sweep": shot(
        P(bat=((0.42, -0.4, 0.5), (-1.45, 0.0, 0.9)), **SWEEP_BODY),
        P(bat=((0.3, 0.05, 0.6), (-1.35, 0.0, 2.6)), **dict(SWEEP_BODY, hips=((0.12, -0.02, -0.4), (0.35, 0.45, 0.1)), chest=(0.15, 0.4, 0.0))),
        None),
    "slog_sweep": shot(
        P(bat=((0.42, -0.4, 0.55), (-1.5, 0.0, 1.0)), **SWEEP_BODY),
        P(bat=((0.2, 0.15, 1.15), (-2.0, 0.0, 2.7)),
          **dict(SWEEP_BODY, hips=((0.12, -0.02, -0.38), (0.2, 0.6, 0.1)), chest=(0.0, 0.6, 0.0), head=(0.1, 0.4, 0.0),
                 elbowL=(0.4, 0.4, 1.3), elbowR=(0.2, -0.3, 1.2))),
        None),
    "rev_sweep": shot(
        P(bat=((0.42, -0.3, 0.5), (-1.45, 0.0, 1.75)), **SWEEP_BODY),
        P(bat=((0.3, -0.55, 0.55), (-1.45, 0.0, -0.3)), **dict(SWEEP_BODY, hips=((0.12, -0.02, -0.4), (0.35, -0.1, 0.1)), chest=(0.15, -0.2, 0.0))),
        None),
    "scoop": shot(
        P(bat=((0.35, -0.3, 0.55), (0.0, -1.25, 0.0)), **SCOOP_BODY),
        P(bat=((0.2, -0.28, 0.95), (0.0, -2.6, 0.0)), **dict(SCOOP_BODY, head=(0.0, 0.6, 0.0))),
        None),
    "duck": [(0.0, BACKLIFT), (0.18, DUCK), (0.7, DUCK), (1.2, STANCE)],
})

RUN_BAT = dict(
    bat=((-0.12, -0.3, 0.98), (-0.9, 0.0, 0.0)),
    spine=(0.25, 0.0, 0.0), chest=(0.05, 0.0, 0.0), neck=(-0.1, 0.0, 0.0), head=(-0.05, 0.0, 0.0),
    kneeL=(0.1, -1.0, 0.5), kneeR=(-0.1, -1.0, 0.5), elbowL=(0.4, 0.2, 1.0), elbowR=(-0.4, 0.2, 1.0),
)
BATSMAN_CLIPS["run"] = [
    (0.0, P(footL=((0.1, -0.45, 0.03), 0.0), footR=((-0.1, 0.3, 0.22), 0.0), hips=((0, 0, -0.04), (0, 0, 0)), **RUN_BAT)),
    (0.15, P(footL=((0.1, -0.05, 0.03), 0.0), footR=((-0.1, -0.1, 0.33), 0.0), hips=((0, 0, 0.0), (0, 0, 0)), **RUN_BAT)),
    (0.3, P(footL=((0.1, 0.3, 0.22), 0.0), footR=((-0.1, -0.45, 0.03), 0.0), hips=((0, 0, -0.04), (0, 0, 0)), **RUN_BAT)),
    (0.45, P(footL=((0.1, -0.1, 0.33), 0.0), footR=((-0.1, -0.05, 0.03), 0.0), hips=((0, 0, 0.0), (0, 0, 0)), **RUN_BAT)),
    (0.6, P(footL=((0.1, -0.45, 0.03), 0.0), footR=((-0.1, 0.3, 0.22), 0.0), hips=((0, 0, -0.04), (0, 0, 0)), **RUN_BAT)),
]
BACKUP = P(bat=((-0.26, -0.14, 0.92), (0.15, 0.05, 0.0)), footL=((0.11, -0.16, 0.03), 0.1), footR=((-0.11, -0.16, 0.03), -0.1),
           hips=((0, 0, -0.01), (0, 0, 0)), spine=(0.03, 0, 0), chest=(0.02, 0, 0), neck=(0, 0, 0), head=(0.05, 0, 0),
           kneeL=(0.1, -1.0, 0.5), kneeR=(-0.1, -1.0, 0.5), elbowL=(0.3, 0.1, 1.1), elbowR=(-0.4, 0.1, 1.1))
BATSMAN_CLIPS["backup"] = [(0.0, BACKUP), (1.0, P(BACKUP, spine=(0.05, 0.02, 0))), (2.0, BACKUP)]

# ---- fielders / bowler ----
RUN_A = F(hips=((0, 0, -0.03), (0.0, 0.05, 0)), spine=(0.2, 0, 0), chest=(0.05, -0.05, 0), neck=(-0.12, 0, 0), head=(-0.05, 0, 0),
          uaL=(-0.6, 0.12), faL=0.9, uaR=(0.75, 0.12), faR=1.3,
          thL=(0.85, 0.02), shL=0.35, ftL=-0.15, thR=(-0.45, 0.02), shR=1.3, ftR=0.4)
RUN_B = F(RUN_A, hips=((0, 0, 0.02), (0.0, 0.0, 0)),
          uaL=(-0.1, 0.12), faL=1.1, uaR=(0.2, 0.12), faR=1.2,
          thL=(0.2, 0.02), shL=0.5, ftL=0.0, thR=(0.4, 0.02), shR=1.6, ftR=0.2)
READY = F(hips=((0, -0.04, -0.16), (0.3, 0, 0)), spine=(0.25, 0, 0), chest=(0.05, 0, 0), neck=(-0.35, 0, 0), head=(-0.2, 0, 0),
          uaL=(0.55, 0.25), faL=0.7, uaR=(0.55, 0.25), faR=0.7, hL=0.3, hR=0.3,
          thL=(0.75, 0.18), shL=1.1, ftL=-0.3, thR=(0.75, 0.18), shR=1.1, ftR=-0.3)
CATCH_UP = F(hips=((0, 0, -0.05), (-0.05, 0, 0)), spine=(-0.1, 0, 0), chest=(-0.05, 0, 0), neck=(-0.2, 0, 0), head=(-0.3, 0, 0),
             uaL=(2.0, 0.1), faL=0.4, uaR=(2.0, 0.1), faR=0.4, hL=-0.4, hR=-0.4,
             thL=(0.35, 0.08), shL=0.5, thR=(-0.1, 0.08), shR=0.4)
CATCH_IN = F(CATCH_UP, uaL=(0.9, 0.1), faL=1.9, uaR=(0.9, 0.1), faR=1.9, head=(0.1, 0, 0), neck=(0.1, 0, 0), spine=(0.15, 0, 0))
DIVE_1 = F(hips=((0, -0.4, -0.45), (1.1, 0, 0)), spine=(0.2, 0, 0), chest=(0.0, 0, 0), neck=(-0.6, 0, 0), head=(-0.3, 0, 0),
           uaL=(2.8, 0.15), faL=0.1, uaR=(2.8, 0.15), faR=0.1, thL=(-0.1, 0.1), shL=0.3, thR=(-0.3, 0.1), shR=0.2, ftL=0.6, ftR=0.6)
DIVE_2 = F(DIVE_1, hips=((0, -0.9, -0.78), (1.5, 0, 0)), thL=(-0.2, 0.1), thR=(-0.2, 0.1))
PICK_1 = F(hips=((0, -0.1, -0.28), (0.35, 0, 0)), spine=(0.55, 0, 0), chest=(0.2, 0, 0), neck=(-0.4, 0, 0), head=(-0.2, 0, 0),
           uaL=(0.4, 0.3), faL=0.6, uaR=(1.25, 0.05), faR=0.2, hR=0.2,
           thL=(1.0, 0.15), shL=1.4, ftL=-0.3, thR=(0.2, 0.15), shR=1.5, ftR=0.3)
PICK_2 = F(hips=((0, 0, -0.08), (0.05, -0.2, 0)), spine=(0.15, -0.2, 0), chest=(0.05, -0.2, 0), neck=(0, 0.2, 0), head=(0, 0.2, 0),
           uaL=(1.2, 0.2), faL=0.4, uaR=(-0.5, 0.9), faR=1.6,
           thL=(0.35, 0.1), shL=0.4, thR=(-0.2, 0.1), shR=0.3)
THROW_1 = F(PICK_2, uaR=(-0.9, 1.2), faR=1.7, chest=(-0.05, -0.5, 0), spine=(0.0, -0.3, 0), uaL=(1.5, 0.1), faL=0.2,
            neck=(0, 0.4, 0), head=(0, 0.35, 0))
THROW_2 = F(THROW_1, uaR=(2.7, 0.3), faR=0.3, chest=(0.1, 0.4, 0), spine=(0.2, 0.3, 0), uaL=(0.3, 0.3), faL=1.2,
            neck=(0, -0.2, 0), head=(0, -0.3, 0), thL=(0.6, 0.1), shL=0.2, thR=(-0.5, 0.1), shR=0.6)
THROW_3 = F(THROW_2, uaR=(0.7, -0.3), faR=0.4, spine=(0.45, 0.35, 0), chest=(0.15, 0.3, 0))

BOWL_GATHER = F(hips=((0, 0, 0.1), (-0.05, -0.2, 0)), spine=(-0.1, -0.2, 0), chest=(-0.1, -0.3, 0), neck=(0.1, 0.3, 0), head=(0, 0.2, 0),
                uaL=(2.4, 0.1), faL=0.3, uaR=(-0.4, 0.2), faR=0.4,
                thL=(0.95, 0.05), shL=1.3, ftL=-0.2, thR=(-0.3, 0.05), shR=0.6, ftR=0.4)
BOWL_COIL = F(BOWL_GATHER, hips=((0, 0.05, 0.0), (-0.1, -0.5, 0)), spine=(-0.25, -0.3, 0), chest=(-0.1, -0.4, 0), neck=(0.1, 0.5, 0), head=(0, 0.3, 0),
              uaL=(2.9, 0.05), faL=0.1, uaR=(-1.2, 0.1), faR=0.2, thL=(0.75, 0.05), shL=0.25, ftL=-0.1, thR=(-0.2, 0.05), shR=0.3)
BOWL_RELEASE = F(hips=((0, -0.1, -0.03), (0.1, 0.2, 0)), spine=(0.2, 0.2, 0), chest=(0.05, 0.3, 0), neck=(0, -0.2, 0), head=(0.05, -0.3, 0),
                 uaL=(0.2, 0.3), faL=1.0, uaR=(3.25, 0.05), faR=0.0,
                 thL=(0.5, 0.05), shL=0.0, ftL=0.1, thR=(-0.6, 0.05), shR=0.5, ftR=0.5)
BOWL_FOLLOW = F(hips=((0, -0.3, -0.12), (0.4, 0.4, 0)), spine=(0.5, 0.3, 0), chest=(0.2, 0.3, 0), neck=(-0.3, -0.3, 0), head=(-0.2, -0.3, 0),
                uaL=(-0.4, 0.3), faL=0.8, uaR=(4.6, -0.5), faR=0.2,
                thL=(0.3, 0.05), shL=0.3, thR=(0.7, 0.05), shR=0.9, ftR=0.2)

# wicket-keeper: deep squat behind the stumps, then rise to take the ball in front of the chest
KEEP = F(hips=((0, 0.2, -0.4), (0.4, 0, 0)), spine=(0.25, 0, 0), chest=(0.1, 0, 0), neck=(-0.45, 0, 0), head=(-0.3, 0, 0),
         uaL=(1.2, 0.12), faL=0.45, uaR=(1.2, 0.12), faR=0.45, hL=0.15, hR=0.15,
         thL=(1.75, 0.32), shL=1.9, ftL=-0.5, thR=(1.75, 0.32), shR=1.9, ftR=-0.5)
KEEP_UP = F(KEEP, hips=((0, 0.14, -0.3), (0.3, 0, 0)), thL=(1.45, 0.3), shL=1.6, ftL=-0.4, thR=(1.45, 0.3), shR=1.6, ftR=-0.4)
GATHER = F(hips=((0, 0.1, -0.22), (0.22, 0, 0)), spine=(0.12, 0, 0), chest=(0.0, 0, 0), neck=(-0.2, 0, 0), head=(-0.15, 0, 0),
           uaL=(1.3, 0.05), faL=1.1, uaR=(1.3, 0.05), faR=1.1, hL=-0.2, hR=-0.2,
           thL=(1.05, 0.25), shL=1.3, ftL=-0.3, thR=(1.05, 0.25), shR=1.3, ftR=-0.3)
GATHER_IN = F(GATHER, uaL=(0.9, 0.08), faL=1.7, uaR=(0.9, 0.08), faR=1.7, spine=(0.2, 0, 0))

FIELDER_CLIPS = {
    "idle": [(0.0, F_BASE), (1.0, F(chest=(0.0, 0, 0), spine=(0.03, 0.03, 0), head=(0.03, 0.05, 0))), (2.0, F_BASE)],
    "ready": [(0.0, READY), (0.5, F(READY, hips=((0, -0.04, -0.13), (0.28, 0, 0)))), (1.0, READY)],
    "run": [(0.0, RUN_A), (0.15, RUN_B), (0.3, mirror_run(RUN_A)), (0.45, mirror_run(RUN_B)), (0.6, RUN_A)],
    "catch": [(0.0, RUN_B), (0.18, CATCH_UP), (0.4, CATCH_IN), (1.0, CATCH_IN)],
    "dive": [(0.0, READY), (0.2, DIVE_1), (0.45, DIVE_2), (1.0, DIVE_2)],
    "pickup": [(0.0, RUN_B), (0.25, PICK_1), (0.55, PICK_2)],
    "throw": [(0.0, PICK_2), (0.2, THROW_1), (0.38, THROW_2), (0.65, THROW_3), (1.0, F_BASE)],
    "bowl": [(0.0, RUN_A), (0.18, BOWL_GATHER), (0.4, BOWL_COIL), (RELEASE, BOWL_RELEASE), (0.8, BOWL_FOLLOW),
             (1.3, F(RUN_B, spine=(0.3, 0.1, 0)))],
    "keep": [(0.0, KEEP), (0.5, KEEP_UP), (1.0, KEEP)],
    "gather": [(0.0, KEEP), (0.3, GATHER), (0.55, GATHER_IN), (1.2, GATHER_IN)],   # ball is taken at 0.3 s
}


def author(rig, clips, apply_fn, gap=12):
    """Lay every clip out on one timeline; returns [(name, start_frame, end_frame)]."""
    ranges = []
    frame = 1
    for name, keys in clips.items():
        _prev_euler.clear()
        end = frame
        for t, pose in keys:
            f = frame + round(t * FPS)
            apply_fn(pose, f)
            end = max(end, f)
        ranges.append((name, frame, end))
        frame = end + gap
    return ranges


def bake_and_split(rig, ranges):
    vl = bpy.context.view_layer
    bpy.ops.object.select_all(action="DESELECT")
    vl.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="POSE")
    bpy.ops.pose.select_all(action="SELECT")
    start = min(r[1] for r in ranges)
    end = max(r[2] for r in ranges)
    authored = rig.animation_data.action if rig.animation_data else None
    bpy.ops.nla.bake(frame_start=start, frame_end=end, step=1, only_selected=False, visual_keying=True,
                     clear_constraints=True, clear_parents=False, use_current_action=False, bake_types={"POSE"})
    bpy.ops.object.mode_set(mode="OBJECT")
    baked = rig.animation_data.action
    out = []
    for name, s, e in ranges:
        a = bpy.data.actions.new(name)
        a.use_fake_user = True
        for fc in baked.fcurves:
            if fc.data_path.startswith('pose.bones["root"]') or fc.data_path.endswith("scale"):
                continue
            if fc.data_path.endswith("location") and not (
                    fc.data_path.startswith('pose.bones["hips"]') or fc.data_path.startswith('pose.bones["bat"]')):
                continue
            nf = a.fcurves.new(fc.data_path, index=fc.array_index, action_group=fc.group.name if fc.group else "")
            pts = [tuple(k.co) for k in fc.keyframe_points if s <= k.co.x <= e]
            nf.keyframe_points.add(len(pts))
            for kp, (x, y) in zip(nf.keyframe_points, pts):
                kp.co = (x - s, y)
                kp.interpolation = "LINEAR"
        out.append(a)
    rig.animation_data.action = None
    for a in (baked, authored):
        if a:
            bpy.data.actions.remove(a)
    # one NLA track per clip -> one named glTF animation per clip
    for a in out:
        a.id_root = "OBJECT"
        tr = rig.animation_data.nla_tracks.new()
        tr.name = a.name
        st = tr.strips.new(a.name, 0, a)
        st.name = a.name
        tr.mute = False
    return out


def build_animated(kind):
    rig, body = build_character(kind)
    if kind == "batsman":
        C = setup_batsman_controls(rig)
        ranges = author(rig, BATSMAN_CLIPS, lambda pose, f: apply_batsman_pose(rig, C, pose, f))
    else:
        C = None
        ranges = author(rig, FIELDER_CLIPS, lambda pose, f: apply_fielder_pose(rig, pose, f))
    return rig, body, C, ranges


def cleanup_controls(C):
    if not C:
        return
    for k, v in C.items():
        if isinstance(v, bpy.types.Object):
            if v.animation_data and v.animation_data.action:
                bpy.data.actions.remove(v.animation_data.action)
            bpy.data.objects.remove(v, do_unlink=True)


def export(kind, rig, body):
    os.makedirs(OUT, exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    rig.select_set(True)
    body.select_set(True)
    for e in EXTRAS.get(kind, []):
        e.select_set(True)
    bpy.context.view_layer.objects.active = rig
    path = os.path.join(OUT, kind + ".glb")
    bpy.ops.export_scene.gltf(
        filepath=path, export_format="GLB", use_selection=True,
        export_animations=True, export_animation_mode="NLA_TRACKS", export_force_sampling=True,
        export_def_bones=False, export_yup=True, export_apply=False, export_morph=False, export_vertex_color="NONE",
        export_optimize_animation_size=True, export_reset_pose_bones=True,
    )
    round_floats(path)
    return path


def round_floats(path, bits=10):
    """Round the model's numbers to about 1 part in 8000 (a fifth of a millimetre at head height), so the page
    compresses better. Key times and the skeleton's bind matrices stay exact."""
    raw = open(path, "rb").read()
    n = struct.unpack("<I", raw[12:16])[0]
    j, data = json.loads(raw[20:20 + n]), bytearray(raw[28 + n:])
    use = set()
    for m in j["meshes"]:
        for p in m["primitives"]:
            use |= set(p["attributes"].values())
    for a in j["animations"]:
        use |= {s["output"] for s in a["samplers"]}
    for i in use:
        a = j["accessors"][i]
        if a["componentType"] != 5126:
            continue
        v = j["bufferViews"][a["bufferView"]]
        k = a["count"] * {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[a["type"]]
        arr = np.frombuffer(data, np.uint32, k, v.get("byteOffset", 0) + a.get("byteOffset", 0))
        arr[:] = (arr + (1 << (bits - 1))) & (0xFFFFFFFF << bits & 0xFFFFFFFF)
        if "min" in a:
            f = arr.view(np.float32).reshape(a["count"], -1)
            a["min"], a["max"] = [float(x) for x in f.min(0)], [float(x) for x in f.max(0)]
    js = json.dumps(j, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    with open(path, "wb") as f:
        f.write(struct.pack("<4sIIII", b"glTF", 2, 28 + len(js) + len(data), len(js), 0x4E4F534A) + js)
        f.write(struct.pack("<II", len(data), 0x004E4942) + data)


def contact_sheet(frames, path, cols):
    """Combine several rendered PNGs into one image with Blender's image API."""
    imgs = [bpy.data.images.load(f) for f in frames]
    w, h = imgs[0].size
    rows = (len(imgs) + cols - 1) // cols
    sheet = bpy.data.images.new("sheet", w * cols, h * rows)
    import numpy as np
    buf = np.zeros((h * rows, w * cols, 4), dtype=np.float32)
    for i, im in enumerate(imgs):
        px = np.array(im.pixels[:], dtype=np.float32).reshape(h, w, 4)
        r, c = rows - 1 - i // cols, i % cols
        buf[r * h:(r + 1) * h, c * w:(c + 1) * w] = px
    sheet.pixels = buf.ravel()
    sheet.filepath_raw = path
    sheet.file_format = "PNG"
    sheet.save()


def preview_clips(kind, rig, ranges, names, times, views, size=260):
    cam = setup_preview_scene()
    sc = bpy.context.scene
    sc.render.resolution_x = size
    sc.render.resolution_y = size
    sc.cycles.samples = 8
    rng = {n: (s, e) for n, s, e in ranges}
    for n in names:
        frames = []
        for t in times:
            s, e = rng[n]
            sc.frame_set(min(e, s + round(t * FPS)))
            for vi, (loc, tgt) in enumerate(views):
                p = os.path.join(PREVIEW, f"_{kind}_{n}_{t:.2f}_{vi}.png")
                render(p, cam, loc, tgt)
                frames.append(p)
        contact_sheet(frames, os.path.join(PREVIEW, f"{kind}_{n}.png"), cols=len(times) * 0 + len(times) if len(views) == 1 else len(views))
        for f in frames:
            os.remove(f)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "export"
    os.makedirs(PREVIEW, exist_ok=True)
    if mode == "rest":
        BAKE_AO = "--ao" in sys.argv
        reset()
        build_character("batsman")
        f, _ = build_character("fielder")
        f.location.x = 1.2
        cam = setup_preview_scene()
        render(os.path.join(PREVIEW, "rest_front.png"), cam, (0.6, -4.2, 1.2), (0.6, 0, 0.95))
        render(os.path.join(PREVIEW, "rest_three_q.png"), cam, (3.0, -3.0, 1.6), (0.6, 0, 0.95))
        render(os.path.join(PREVIEW, "rest_face.png"), cam, (0.5, -1.7, 1.55), (0.6, 0, 1.45))
        render(os.path.join(PREVIEW, "rest_back.png"), cam, (0.2, 2.6, 1.3), (0.2, 0, 0.9))
        render(os.path.join(PREVIEW, "rest_legs.png"), cam, (-0.6, -1.2, 0.6), (0.0, 0, 0.45))
    elif mode in ("bat", "field"):
        kind = "batsman" if mode == "bat" else "fielder"
        names = sys.argv[2].split(",")
        times = [float(x) for x in sys.argv[3].split(",")]
        reset()
        rig, body, C, ranges = build_animated(kind)
        if "--gear" in sys.argv:
            pass
        else:
            for e in EXTRAS.get(kind, []):
                e.hide_render = True
        if kind == "batsman":   # game camera (behind the stumps) + side-on from the off side
            views = [((-4.6, -0.5, 2.1), (1.0, -0.1, 0.8)), ((0.2, -4.2, 1.1), (0.2, 0.0, 0.9))]
        else:
            views = [((2.6, -3.4, 1.3), (0.0, 0.0, 0.8))]
        preview_clips(kind, rig, ranges, names, times, views)
    else:   # export both, or just the one named: players.py export fielder
        for kind in sys.argv[2:] or ("batsman", "fielder"):
            reset()
            rig, body, C, ranges = build_animated(kind)
            bake_and_split(rig, ranges)
            cleanup_controls(C)
            print("exported", export(kind, rig, body), [r[0] for r in ranges])
    print("done")
