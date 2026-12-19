"""
PS1-style low-poly asset generator for Blender 5.x.

Every model is textured with one shared 128x64 palette texture (assets/palette.png).
Each face's UVs land inside a single palette swatch, and the texture is sampled with
nearest-neighbour filtering, so faces read as flat colors with a little pixel grit.
Glowing parts use a second, emissive material that samples the same texture, and
portal membranes a third (PS1_Portal) that engines swap for an animated see-through shader.

Conventions (Blender Z-up, exported as glTF Y-up, 1 unit = 1 meter):
  * terrain tiles are 8x8 m, origin at the center, edges at height 0 so they tile
  * props, pickups and enemies have their origin at ground level
  * enemies face -Y in Blender (+Z in glTF), the glTF "front"
  * weapons have their origin at the grip and point +Y in Blender (-Z in glTF),
    the direction a glTF/three.js camera looks

Usage:
  Blender -b --factory-startup -P tools/generate_assets.py -- <out_dir> [--preview <dir>] [--only <category>]
"""
import bpy
import bmesh
import math
import os
import random
import sys
from contextlib import contextmanager
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = os.path.abspath(argv[0] if argv else "assets")
PREVIEW_DIR = os.path.abspath(argv[argv.index("--preview") + 1]) if "--preview" in argv else None
ONLY = argv[argv.index("--only") + 1] if "--only" in argv else None  # one category or asset name

# ---------------------------------------------------------------------------
# Palette: 8 columns x 4 rows. A somber, dusk-lit world: cold deep greens, muddy
# earth, heavy stone and dried-blood roofs. The accent row stays saturated so blood,
# fire, pickups and energy weapons stand out against the muted surroundings.
# ---------------------------------------------------------------------------
PALETTE = [
    # nature / ground
    ("dgrass", "#1E2B1F"), ("grass", "#34452E"), ("lgrass", "#586B3E"), ("olive", "#4F4A2A"),
    ("dsoil", "#251B16"), ("dirt", "#4A3628"), ("sand", "#8A7A5C"), ("lsand", "#A89A7A"),
    # stone / wood
    ("dstone", "#24262B"), ("stone", "#4A4D52"), ("lstone", "#7A7A74"), ("dbark", "#2E211A"),
    ("wood", "#5C4030"), ("lwood", "#806248"), ("roof", "#5E2522"), ("white", "#C8C4B8"),
    # water / sky / metal
    ("dwater", "#141F2B"), ("water", "#2A4252"), ("sky", "#5C6E7A"), ("gunmetal", "#1E2024"),
    ("steel", "#44484E"), ("chrome", "#868C90"), ("brass", "#8C6E30"), ("black", "#0C0C0C"),
    # accents
    ("red", "#8E1A16"), ("orange", "#C85A1E"), ("yellow", "#D6A83A"), ("toxic", "#6FB83A"),
    ("cyan", "#3FB6C4"), ("purple", "#4E2A6A"), ("flesh", "#A8705F"), ("bone", "#BFB08C"),
]
COLS, ROWS, SW = 8, 4, 16  # swatch grid and swatch size in pixels
IDX = {name: i for i, (name, _) in enumerate(PALETTE)}

# Palette variants: a model listed here gets its own copy of the palette with these
# swatches recolored (written as palette_<model>.png), for colors the shared palette
# lacks. The model still picks its colors by the usual names.
PALETTE_VARIANTS = {
    # The bat's soft dark indigo fur and wings, muted violet finger ridges, warm orange
    # eyes, salmon-pink ear linings and a mauve snout ("roof").
    "enemy_bat": {"dwater": "#2E2944", "purple": "#463D60", "orange": "#94400F", "flesh": "#A85A5C",
                  "red": "#844250", "roof": "#8A586C"},
    # The fallen tree's warm brown bark, a lighter tan snag, a pale cut face ("sand",
    # "lsand") with orange growth rings and a reddish bark rim ("roof"), and leaves a
    # little fresher than the grass round them.
    "tree_fallen": {"dbark": "#3A2619", "wood": "#664430", "lwood": "#8C6442", "sand": "#B88A5A",
                    "lsand": "#CCA272", "orange": "#9A5630", "roof": "#5A2C1C", "lgrass": "#5F823A",
                    "toxic": "#78A044"},
    # The rain fountain's polished brass ("brass", lit "yellow", shaded "orange"), bright
    # turquoise glass and water ("cyan", "sky", "water"), white clouds and pearls, a cream
    # column ("bone") and cool blue-grey stone.
    "fountain_rain": {"brass": "#B07A2C", "yellow": "#D8A64C", "orange": "#6E4518", "cyan": "#3CB4CC",
                      "sky": "#8CD8E6", "water": "#2490AC", "white": "#E6EAEC", "bone": "#D6CDBA",
                      "stone": "#5C6068", "lstone": "#7E828A", "dstone": "#383B42"},
    # The monarch butterfly's wings: deep red-orange at the forewings' base ("red"), bright
    # orange cells, yellow-orange toward the hindwings' edges, inky black veins and borders
    # and cream-white spots.
    "enemy_butterfly": {"red": "#B03C12", "orange": "#D2601C", "yellow": "#E8962E", "black": "#121212",
                        "white": "#E6E2D8"},
    # The belfry house's warm white plaster, sandstone quoins and window frames ("lsand",
    # shaded "sand"), terracotta roof tiles ("orange", dark "roof", light "yellow"), the
    # orange brick showing through the plaster ("flesh") and weathered wood.
    "house_belfry": {"white": "#E4D8C6", "lsand": "#C8B294", "sand": "#A08A70", "orange": "#C25A26",
                     "roof": "#9A4420", "yellow": "#D6743A", "flesh": "#BE6038", "wood": "#6C4A32",
                     "lwood": "#8E6C4E", "dbark": "#3C2A1E", "black": "#1C1714"},
}


def hex_rgb(h):
    return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))


def build_palette_image(variant=None):
    """The palette texture, or a model's variant of it (see PALETTE_VARIANTS)."""
    w, h = COLS * SW, ROWS * SW
    swaps = PALETTE_VARIANTS.get(variant, {})
    img = bpy.data.images.new(f"palette_{variant}" if variant else "ps1_palette", w, h, alpha=False)
    rng = random.Random(7)
    px = [1.0] * (w * h * 4)
    for i, (name, hx) in enumerate(PALETTE):
        r, g, b = hex_rgb(swaps.get(name, hx))
        x0, y0 = (i % COLS) * SW, h - (i // COLS + 1) * SW
        for y in range(SW):
            for x in range(SW):
                k = 1 + rng.choice((-0.07, -0.035, 0, 0, 0.035, 0.07))  # subtle grit
                o = ((y0 + y) * w + x0 + x) * 4
                px[o:o + 3] = (min(1, r * k), min(1, g * k), min(1, b * k))
    img.pixels.foreach_set(px)
    img.filepath_raw = os.path.join(OUT, f"palette_{variant}.png" if variant else "palette.png")
    img.file_format = "PNG"
    img.save()
    return img


def cell_rect(i, margin=2):
    w, h = COLS * SW, ROWS * SW
    col, row = i % COLS, i // COLS
    return ((col * SW + margin) / w, (h - (row + 1) * SW + margin) / h,
            ((col + 1) * SW - margin) / w, (h - row * SW - margin) / h)


def make_material(img, glow):
    mat = bpy.data.materials.new({False: "PS1_Palette", True: "PS1_Glow", "portal": "PS1_Portal",
                                  "water": "PS1_Water", "jelly": "PS1_Jelly", "flow": "PS1_Flow"}[glow])
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    if glow == "jelly":
        # Placeholder look (previews, other engines): a flat glowing pink. The engine
        # replaces it with a soft shader shading from pink to blue toward its edges.
        pink = (*hex_rgb("#D88AD0"), 1.0)
        bsdf.inputs["Base Color"].default_value = pink
        bsdf.inputs["Emission Color"].default_value = pink
        bsdf.inputs["Emission Strength"].default_value = 0.3
        bsdf.inputs["Roughness"].default_value = 0.5
        mat.diffuse_color = pink
        return mat
    if glow == "flow":
        # Placeholder look (previews, other engines): flat glowing turquoise. Its UVs are
        # flow coordinates (see Builder.flow), and the engine swaps in a shader that
        # scrolls ripples along them so the water pours and spreads.
        aqua = (*hex_rgb("#5CC6DA"), 1.0)
        bsdf.inputs["Base Color"].default_value = aqua
        bsdf.inputs["Emission Color"].default_value = aqua
        bsdf.inputs["Emission Strength"].default_value = 0.5
        mat.diffuse_color = aqua
        return mat
    if glow == "water":
        # Placeholder look (previews, other engines): flat see-through blue-green. Its UVs
        # are flow coordinates, not palette cells, so it doesn't sample the palette.
        bsdf.inputs["Base Color"].default_value = (*hex_rgb("#2A4252"), 1.0)
        bsdf.inputs["Alpha"].default_value = 0.75
        bsdf.inputs["Roughness"].default_value = 0.3
        mat.surface_render_method = "BLENDED"
        return mat
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.interpolation = "Closest"
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 1.0
    bsdf.inputs["Metallic"].default_value = 0.0
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.0
    if glow:
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Emission Color"])
        bsdf.inputs["Emission Strength"].default_value = 1.0
    return mat


# ---------------------------------------------------------------------------
# Mesh builder
# ---------------------------------------------------------------------------
def M(loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1)):
    if isinstance(scale, (int, float)):
        scale = (scale, scale, scale)
    return Matrix.LocRotScale(Vector(loc), Euler([math.radians(a) for a in rot]), Vector(scale))


# Baked vertex lighting per category: (ambient occlusion strength, ground contact
# darkening, per-face brightness variation). Terrain tiles only get a light touch.
BAKE = {
    "terrain": (0.25, 0.0, 0.07),
    "scenery": (0.5, 0.32, 0.035),
    "enemies": (0.42, 0.18, 0.03),
    "weapons": (0.3, 0.0, 0.02),
    "viewmodel": (0.35, 0.0, 0.02),
    "pickups": (0.35, 0.0, 0.02),
    "ammo": (0.35, 0.0, 0.02),
}
# What fully occluded corners are multiplied by: a cool, slightly blue shade.
SHADOW_TINT = (0.62, 0.68, 0.84)


# Fidelity: curved primitives get finer rings, boxes get rounded edges, and faces
# meeting at less than SMOOTH_ANGLE are shaded smoothly (sharper creases stay crisp).
DETAIL = 2.0             # multiplier on segment counts of round primitives
BEVEL_MAX = 0.035        # most a box edge is rounded by, in meters
BEVEL_FRAC = 0.2         # ... or this fraction of the box's thinnest side
SMOOTH_ANGLE = math.radians(42)


# Models whose segment counts are already chosen by hand and shouldn't be multiplied.
DETAIL_BY_ASSET = {"enemy_grunt": 1.0, "enemy_demon": 1.0}


def fine(seg, r=1.0, cap=32):
    """Segment count after DETAIL; tiny parts (radius r in m) stay coarse, they can't show it."""
    if r < 0.03:
        return seg
    return min(max(int(round(seg * DETAIL)), seg), max(cap, seg))


# Material slot per `glow` value: plain palette, emissive palette, portal membrane,
# flowing water, jellyfish bell, poured water.
MAT_INDEX = {False: 0, True: 1, "portal": 2, "water": 3, "jelly": 4, "flow": 5}


class Builder:
    def __init__(self, seed):
        self.bm = bmesh.new()
        self.pal = self.bm.faces.layers.int.new("pal")
        self.rng = random.Random(seed)
        self.P = Matrix.Identity(4)
        # Optional skeleton: (name, head, tail, parent) per bone. Vertices get skin
        # weights through weigh(); any left unweighted are bound to the first bone.
        self.bones = []
        self.deform = None
        self.category = None
        # Flow coordinates of poured water's vertices (glow="flow"): meters, u along the
        # flow and v across it, which the engine's shader scrolls ripples along.
        self.flow = {}

    @contextmanager
    def at(self, loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1)):
        old = self.P
        self.P = old @ M(loc, rot, scale)
        yield
        self.P = old

    # -- coloring -----------------------------------------------------------
    def _resolve(self, c, f):
        while True:
            if callable(c):
                c = c(f)
            elif isinstance(c, dict):
                c = self.rng.choices(list(c), weights=list(c.values()))[0]
            elif isinstance(c, (list, tuple)):
                c = self.rng.choice(c)
            else:
                return c

    def paint(self, verts, color, glow=False):
        self.bm.faces.index_update()
        self.bm.normal_update()
        faces = sorted({f for v in verts if v.is_valid for f in v.link_faces}, key=lambda f: f.index)
        for f in faces:
            f[self.pal] = IDX[self._resolve(color, f)]
            f.material_index = MAT_INDEX[glow]
        return verts

    def jitter(self, verts, amt, keep=None):
        a = amt if isinstance(amt, (tuple, list)) else (amt, amt, amt)
        for v in verts:
            if v.is_valid and not (keep and keep(v)):
                v.co += Vector(tuple(self.rng.uniform(-k, k) for k in a))

    # -- primitives ---------------------------------------------------------
    def _cube(self, m, color, glow, jit, cuts):
        verts = bmesh.ops.create_cube(self.bm, size=1.0, matrix=m)["verts"]
        sc = m.to_scale()
        off = min(BEVEL_MAX, BEVEL_FRAC * min(sc))
        if not cuts and not jit and min(sc) >= 0.07 and self.category not in ("terrain",):
            edges = list({e for v in verts for e in v.link_edges})
            res = bmesh.ops.bevel(self.bm, geom=edges, offset=off, offset_type="OFFSET",
                                  segments=2 if min(sc) >= 0.2 else 1, profile=0.5, affect="EDGES")
            verts = [g for g in res["verts"] if isinstance(g, bmesh.types.BMVert)] or verts
            faces = {f for v in verts for f in v.link_faces}
            verts = list({v for f in faces for v in f.verts})
            return self.paint(verts, color, glow)
        if cuts:
            edges = list({e for v in verts for e in v.link_edges})
            res = bmesh.ops.subdivide_edges(self.bm, edges=edges, cuts=cuts, use_grid_fill=True)
            extra = [g for k in ("geom_inner", "geom_split", "geom") for g in res[k]
                     if isinstance(g, bmesh.types.BMVert)]
            verts = list(dict.fromkeys(list(verts) + extra))
        if jit:
            self.jitter(verts, jit)
        return self.paint(verts, color, glow)

    def box(self, size, loc=(0, 0, 0), rot=(0, 0, 0), color="stone", glow=False, jit=0, cuts=0):
        return self._cube(self.P @ M(loc, rot, size), color, glow, jit, cuts)

    def beam(self, p0, p1, w, h=None, color="stone", glow=False, jit=0):
        p0, p1 = Vector(p0), Vector(p1)
        d = p1 - p0
        q = Vector((0, 0, 1)).rotation_difference(d.normalized())
        m = Matrix.LocRotScale((p0 + p1) / 2, q, Vector((w, h or w, d.length)))
        return self._cube(self.P @ m, color, glow, jit, 0)

    def cyl(self, r1, r2, depth, seg=8, loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1),
            color="stone", glow=False, jit=0, m=None):
        mat = self.P @ (m if m is not None else M(loc, rot, scale))
        seg = fine(seg, max(r1, r2) * max(mat.to_scale()[0], mat.to_scale()[1]))
        verts = bmesh.ops.create_cone(self.bm, cap_ends=True, cap_tris=False, segments=seg,
                                      radius1=r1, radius2=r2, depth=depth, matrix=mat)["verts"]
        if r1 < 1e-6 or r2 < 1e-6:
            bmesh.ops.remove_doubles(self.bm, verts=verts, dist=1e-5)
            verts = [v for v in verts if v.is_valid]
        if jit:
            self.jitter(verts, jit)
        return self.paint(verts, color, glow)

    def limb(self, p0, p1, r0, r1, seg=6, color="stone", glow=False):
        p0, p1 = Vector(p0), Vector(p1)
        d = p1 - p0
        q = Vector((0, 0, 1)).rotation_difference(d.normalized())
        return self.cyl(r0, r1, d.length, seg, m=Matrix.LocRotScale((p0 + p1) / 2, q, Vector((1, 1, 1))),
                        color=color, glow=glow)

    def ico(self, radius, subdiv=1, loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1),
            color="stone", glow=False, jit=0, floor=None):
        if radius * max(scale if isinstance(scale, (tuple, list)) else (scale,)) >= 0.05 and subdiv < 3:
            subdiv += 1
        verts = bmesh.ops.create_icosphere(self.bm, subdivisions=subdiv, radius=radius,
                                           matrix=self.P @ M(loc, rot, scale))["verts"]
        if jit:
            self.jitter(verts, jit)
        if floor is not None:
            for v in verts:
                v.co.z = max(v.co.z, floor)
        return self.paint(verts, color, glow)

    def sphere(self, radius, useg=8, vseg=6, loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1),
               color="stone", glow=False, jit=0):
        useg, vseg = fine(useg, radius, 40), fine(vseg, radius, 28)
        verts = bmesh.ops.create_uvsphere(self.bm, u_segments=useg, v_segments=vseg, radius=radius,
                                          matrix=self.P @ M(loc, rot, scale))["verts"]
        if jit:
            self.jitter(verts, jit)
        return self.paint(verts, color, glow)

    def lathe(self, prof, seg=8, loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1),
              color="stone", glow=False, jit=0, keep=None, phase=0.0):
        """Surface of revolution around local Z from a list of (radius, z) pairs."""
        m, bm = self.P @ M(loc, rot, scale), self.bm
        seg = fine(seg, max(r for r, _ in prof))
        rings = []
        for r, z in prof:
            if r <= 1e-9:
                rings.append([bm.verts.new(m @ Vector((0, 0, z)))])
            else:
                rings.append([bm.verts.new(m @ Vector((r * math.cos(phase + 2 * math.pi * k / seg),
                                                       r * math.sin(phase + 2 * math.pi * k / seg), z)))
                              for k in range(seg)])
        faces = []
        for a, b in zip(rings, rings[1:]):
            for k in range(seg):
                k1 = (k + 1) % seg
                if len(a) == 1 and len(b) > 1:
                    faces.append(bm.faces.new((a[0], b[k1], b[k])))
                elif len(b) == 1 and len(a) > 1:
                    faces.append(bm.faces.new((a[k], a[k1], b[0])))
                elif len(a) > 1:
                    faces.append(bm.faces.new((a[k], a[k1], b[k1], b[k])))
        if len(rings[0]) > 1:
            faces.append(bm.faces.new(list(reversed(rings[0]))))
        if len(rings[-1]) > 1:
            faces.append(bm.faces.new(rings[-1]))
        verts = [v for r in rings for v in r]
        if jit:
            self.jitter(verts, jit, keep)
        bmesh.ops.recalc_face_normals(bm, faces=faces)
        return self.paint(verts, color, glow)

    def poly(self, coords, faces, loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1), color="stone", glow=False):
        m = self.P @ M(loc, rot, scale)
        vs = [self.bm.verts.new(m @ Vector(c)) for c in coords]
        fs = [self.bm.faces.new([vs[i] for i in f]) for f in faces]
        bmesh.ops.recalc_face_normals(self.bm, faces=fs)
        return self.paint(vs, color, glow)

    def prism(self, w, d, h, **kw):
        """Triangular prism (gable roof / tent): ridge along local Y, base on z=0."""
        c = [(-w / 2, -d / 2, 0), (w / 2, -d / 2, 0), (0, -d / 2, h),
             (-w / 2, d / 2, 0), (w / 2, d / 2, 0), (0, d / 2, h)]
        return self.poly(c, [(0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (0, 2, 5, 3)], **kw)

    def slab(self, pts, thick, plane="XZ", **kw):
        """Extrude a 2D outline (u, v) by `thick`. XZ: faces -Y, YZ: faces +X."""
        n = len(pts)

        def p3(u, v, t):
            return {"XZ": (u, t, v), "YZ": (t, u, v), "XY": (u, v, t)}[plane]
        coords = [p3(u, v, -thick / 2) for u, v in pts] + [p3(u, v, thick / 2) for u, v in pts]
        faces = [tuple(range(n)), tuple(range(2 * n - 1, n - 1, -1))]
        faces += [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
        return self.poly(coords, faces, **kw)

    def ring(self, radius, thick, seg=8, width=None, loc=(0, 0, 0), rot=(0, 0, 0), color="steel", glow=False):
        """Torus-like ring in local XY made of box segments."""
        seg = fine(seg, radius)
        seg_len = 2 * radius * math.tan(math.pi / seg) * 1.04
        with self.at(loc, rot):
            for k in range(seg):
                a = 360 * k / seg
                with self.at(rot=(0, 0, a)):
                    self.box((thick, seg_len, width or thick), (radius, 0, 0), color=color, glow=glow)

    def tube(self, pts, radii, seg=5, color="stone", glow=False):
        """Smooth tube through `pts` (one ring per point, radius 0 closes it to a tip).
        Returns the rings (lists of verts) so they can be skinned."""
        bm, m = self.bm, self.P
        seg = min(int(round(seg * 1.6)), 10) if max(radii) >= 0.03 else seg
        pts = [Vector(p) for p in pts]
        rings, ref = [], None
        for i, (p, r) in enumerate(zip(pts, radii)):
            d = (pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)]).normalized()
            # Carry the side vector along the tube (parallel transport) so it doesn't twist.
            ref = (ref - d * ref.dot(d)) if ref is not None else d.orthogonal()
            ref.normalize()
            side2 = d.cross(ref)
            if r <= 1e-9:
                rings.append([bm.verts.new(m @ p)])
            else:
                rings.append([bm.verts.new(m @ (p + (ref * math.cos(2 * math.pi * k / seg) +
                                                     side2 * math.sin(2 * math.pi * k / seg)) * r))
                              for k in range(seg)])
        faces = []
        for a, b in zip(rings, rings[1:]):
            for k in range(seg):
                k1 = (k + 1) % seg
                if len(b) == 1:
                    faces.append(bm.faces.new((a[k], a[k1], b[0])))
                else:
                    faces.append(bm.faces.new((a[k], a[k1], b[k1], b[k])))
        faces.append(bm.faces.new(list(reversed(rings[0]))))
        bmesh.ops.recalc_face_normals(bm, faces=faces)
        self.paint([v for r in rings for v in r], color, glow)
        return rings

    # -- skinning -----------------------------------------------------------
    def bone(self, name, head, tail, parent=None):
        # Adding the weight layer invalidates held vertex references, so it's made
        # here, before any skinned geometry is built.
        if self.deform is None:
            self.deform = self.bm.verts.layers.deform.verify()
        self.bones.append((name, Vector(head), Vector(tail), parent))

    def weigh(self, verts, weights):
        """weights: {bone name: weight}."""
        names = [b[0] for b in self.bones]
        for v in verts:
            for bone, w in weights.items():
                v[self.deform][names.index(bone)] = w

    # -- baked lighting -----------------------------------------------------
    def bake_light(self, category):
        """Bakes ambient occlusion into per-corner vertex colors, like a PS1 game's baked
        vertex lighting: creases, undersides and spots where two parts meet go darker and a
        little cooler, props are rooted to the ground by a soft contact shadow, and each face
        gets a faint random brightness of its own so big flat surfaces stop looking printed.
        The engine multiplies the palette color by it (COLOR in ps1.gdshader). Glowing
        and see-through materials stay white. Returns {face index: [(r, g, b) per corner]}."""
        bm = self.bm
        bm.faces.ensure_lookup_table()
        bm.normal_update()
        cfg = BAKE.get(category)
        if cfg is None or not bm.faces:
            return None
        strength, ground, var = cfg
        lo = Vector((min(v.co.x for v in bm.verts), min(v.co.y for v in bm.verts), min(v.co.z for v in bm.verts)))
        hi = Vector((max(v.co.x for v in bm.verts), max(v.co.y for v in bm.verts), max(v.co.z for v in bm.verts)))
        diag = (hi - lo).length
        reach = min(max(0.2 * diag, 0.06), 1.6)
        grounded = ground > 0 and abs(lo.z) < 0.05
        tree = BVHTree.FromBMesh(bm, epsilon=1e-5)
        rng = random.Random(4242)
        # A fixed spread of cosine-weighted directions over the hemisphere around +Z.
        dirs = []
        n_rays = 14
        for k in range(n_rays):
            u = (k + 0.5) / n_rays
            r = math.sqrt(u)
            a = k * 2.399963
            dirs.append(Vector((r * math.cos(a), r * math.sin(a), math.sqrt(1 - u))))
        shade = Vector(SHADOW_TINT)
        out = {}
        for f in bm.faces:
            if f.material_index not in (0,):
                out[f.index] = [(1.0, 1.0, 1.0)] * len(f.loops)
                continue
            n = f.normal
            t = n.orthogonal().normalized()
            bt = n.cross(t)
            spin = rng.uniform(0, 6.283)
            cs, sn = math.cos(spin), math.sin(spin)
            face_var = 1.0 + rng.uniform(-var, var)
            cols = []
            for l in f.loops:
                o = l.vert.co + n * 0.004
                occ = 0.0
                for d in dirs:
                    x, y = d.x * cs - d.y * sn, d.x * sn + d.y * cs
                    w = t * x + bt * y + n * d.z
                    hit = tree.ray_cast(o, w, reach)
                    if hit[0] is not None:
                        occ += 1.0 - hit[3] / reach
                ao = 1.0 - strength * occ / n_rays * 2.2
                ao = min(max(ao, 1.0 - strength), 1.0)
                if grounded:
                    h = (l.vert.co.z - lo.z) / 0.7
                    ao *= 1.0 - ground * (1.0 - smoothstep(0.0, 1.0, h))
                # AO fades from white to the cool shadow tint.
                m = min(max((1.0 - ao) / max(strength + ground, 1e-3), 0.0), 1.0)
                base = Vector((1, 1, 1)) * ao
                tint = Vector((1, 1, 1)) * (1 - m) + shade * m
                c = Vector((base.x * tint.x, base.y * tint.y, base.z * tint.z)) * face_var
                cols.append((min(c.x, 1.0), min(c.y, 1.0), min(c.z, 1.0)))
            out[f.index] = cols
        return out

    # -- output -------------------------------------------------------------
    def to_object(self, name, mats):
        bm = self.bm
        bm.normal_update()
        baked = self.bake_light(self.category)
        if self.bones:
            for v in bm.verts:
                if not v[self.deform]:
                    v[self.deform][0] = 1.0
        uvl = bm.loops.layers.uv.new("UVMap")
        for f in bm.faces:
            if f.material_index == MAT_INDEX["water"]:
                # Water UVs are model-space meters, u along the flow (+X), so the engine's
                # shader can scroll ripples downstream however the model is turned.
                for l in f.loops:
                    l[uvl].uv = (l.vert.co.x, l.vert.co.y)
                continue
            if f.material_index == MAT_INDEX["flow"]:
                for l in f.loops:
                    l[uvl].uv = self.flow.get(l.vert, (0.0, 0.0))
                continue
            u0, v0, u1, v1 = cell_rect(f[self.pal])
            n = f.normal
            ax = max(range(3), key=lambda i: abs(n[i]))
            a, b = ((1, 2), (0, 2), (0, 1))[ax]
            pts = [(l.vert.co[a], l.vert.co[b]) for l in f.loops]
            mnx, mxx = min(p[0] for p in pts), max(p[0] for p in pts)
            mny, mxy = min(p[1] for p in pts), max(p[1] for p in pts)
            sx, sy = max(mxx - mnx, 1e-6), max(mxy - mny, 1e-6)
            for l, (x, y) in zip(f.loops, pts):
                l[uvl].uv = (u0 + (x - mnx) / sx * (u1 - u0), v0 + (y - mny) / sy * (v1 - v0))
        used = max(f.material_index for f in bm.faces)
        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
        bm.free()
        if baked is not None:
            attr = mesh.color_attributes.new("Col", "FLOAT_COLOR", "CORNER")
            vals = []
            for p in mesh.polygons:
                for c in baked[p.index]:
                    vals.extend((*c, 1.0))
            attr.data.foreach_set("color", vals)
            mesh.color_attributes.active_color = attr
        # Smooth-shaded, with creases sharper than SMOOTH_ANGLE kept crisp (the exporter
        # splits normals along edges marked sharp), so curved parts read round and boxes
        # keep their corners.
        for p in mesh.polygons:
            p.use_smooth = True
        sharp = mesh.attributes.new("sharp_edge", "BOOLEAN", "EDGE")
        sharp.data.foreach_set("value", self._sharp_edges(mesh))
        for m in mats[:used + 1]:
            mesh.materials.append(m)
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        if self.bones:
            self._rig(obj)
        return obj

    @staticmethod
    def _sharp_edges(mesh):
        """Per edge: True where its faces meet at more than SMOOTH_ANGLE (or are one-sided)."""
        faces_of = [[] for _ in mesh.edges]
        by_key = {tuple(sorted(e.vertices)): e.index for e in mesh.edges}
        for p in mesh.polygons:
            for ek in p.edge_keys:
                faces_of[by_key[tuple(sorted(ek))]].append(p)
        out = []
        for fs in faces_of:
            if len(fs) != 2:
                out.append(len(fs) > 2)
            else:
                a, b = fs
                out.append(a.normal.angle(b.normal, 0.0) > SMOOTH_ANGLE)
        return out

    def _rig(self, obj):
        for b in self.bones:
            obj.vertex_groups.new(name=b[0])
        arm = bpy.data.armatures.new(obj.name + "_rig")
        rig = bpy.data.objects.new(obj.name + "_rig", arm)
        bpy.context.scene.collection.objects.link(rig)
        bpy.context.view_layer.objects.active = rig
        bpy.ops.object.mode_set(mode="EDIT")
        for name, head, tail, parent in self.bones:
            eb = arm.edit_bones.new(name)
            eb.head, eb.tail = head, tail
            if parent:
                eb.parent = arm.edit_bones[parent]
                eb.use_connect = (arm.edit_bones[parent].tail - head).length < 1e-6
        bpy.ops.object.mode_set(mode="OBJECT")
        obj.parent = rig
        obj.modifiers.new("Armature", "ARMATURE").object = rig


# ---------------------------------------------------------------------------
# Helpers shared by several assets
# ---------------------------------------------------------------------------
TILE, TILE_SEG = 8.0, 8


def bump(t):
    return (math.cos(math.pi * min(max(t, 0), 1)) + 1) / 2


def smoothstep(e0, e1, x):
    t = min(max((x - e0) / (e1 - e0), 0.0), 1.0)
    return t * t * (3 - 2 * t)


def edge_window(x, y):
    return math.sin(math.pi * (x / TILE + 0.5)) * math.sin(math.pi * (y / TILE + 0.5))


def make_noise(rng, amp):
    waves = [(rng.uniform(0.5, 1.4), rng.uniform(0.5, 1.4), rng.uniform(0, 6.3), rng.uniform(0, 6.3))
             for _ in range(4)]
    return lambda x, y: amp * sum(math.sin(x * a + p) * math.sin(y * b + q) for a, b, p, q in waves) / 2


def terrain(b, hfn, color, jit=0.07, seg=TILE_SEG):
    """8x8 m height-field tile. hfn must return 0 on the tile border so tiles connect.
    A finer grid (`seg` a multiple of TILE_SEG) keeps the standard TILE_SEG spacing on
    its y = +-4 m edges, so it meets ordinary tiles there vertex for vertex: an extra
    vertex partway along a neighbour's edge (a T-junction) would be snapped to the pixel
    grid on its own and open a see-through crack along the seam. (Its x edges keep the
    fine spacing, for tiles of the same kind chained along x.)"""
    h, st, n = TILE / 2, TILE / seg, seg
    step = seg // TILE_SEG
    grid = []
    for j in range(n + 1):
        row = []
        for i in range(n + 1):
            if j in (0, n) and i % step:
                row.append(None)  # not on the coarse edge: left out
                continue
            x, y = -h + i * st, -h + j * st
            z = hfn(x, y) + (b.rng.uniform(-jit, jit) if 0 < i < n and 0 < j < n else 0)
            row.append(b.bm.verts.new((x, y, z)))
        grid.append(row)
    for j in range(n):
        for i in range(n):
            if step > 1 and j in (0, n - 1):
                continue  # the edge strips are built below
            b.bm.faces.new((grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i]))
    if step > 1:
        # Edge strips: one face per coarse edge segment, fanning to the fine row inside.
        for i0 in range(0, n, step):
            inner = [grid[1][i] for i in range(i0, i0 + step + 1)]
            b.bm.faces.new([grid[0][i0], grid[0][i0 + step]] + inner[::-1])
            inner = [grid[n - 1][i] for i in range(i0, i0 + step + 1)]
            b.bm.faces.new(inner + [grid[n][i0 + step], grid[n][i0]])
    return b.paint([v for row in grid for v in row if v], color)


GRASS = {"grass": 6, "dgrass": 2, "lgrass": 2}
STONE = {"stone": 5, "dstone": 2, "lstone": 2}


def mossy(f):
    return {"olive": 2, "grass": 1} if f.normal.z > 0.6 else STONE


# ---------------------------------------------------------------------------
# Asset registry
# ---------------------------------------------------------------------------
ASSETS = []


def asset(category):
    def deco(fn):
        ASSETS.append((category, fn.__name__, fn))
        return fn
    return deco


# ============================== TERRAIN ====================================
@asset("terrain")
def terrain_grass(b):
    noise = make_noise(b.rng, 0.35)
    terrain(b, lambda x, y: noise(x, y) * edge_window(x, y), GRASS)


@asset("terrain")
def terrain_dirt_path(b):
    noise = make_noise(b.rng, 0.35)

    def color(f):
        x = abs(f.calc_center_median().x)
        if x < 1:
            return {"dirt": 5, "dsoil": 1, "sand": 1}
        if x < 2:
            return {"dirt": 1, "grass": 2, "olive": 1}
        return GRASS
    terrain(b, lambda x, y: noise(x, y) * edge_window(x, y) * min(1, abs(x) / 2.5), color, jit=0.04)


@asset("terrain")
def terrain_path_cross(b):
    """Crossroads: dirt paths along both axes, matching terrain_dirt_path's edges."""
    noise = make_noise(b.rng, 0.35)

    def color(f):
        c = f.calc_center_median()
        near = min(abs(c.x), abs(c.y))
        if near < 1:
            return {"dirt": 5, "dsoil": 1, "sand": 1}
        if near < 2:
            return {"dirt": 1, "grass": 2, "olive": 1}
        return GRASS
    terrain(b, lambda x, y: noise(x, y) * edge_window(x, y) * min(1, abs(x) / 2.5, abs(y) / 2.5), color, jit=0.04)


@asset("terrain")
def terrain_sand(b):
    noise = make_noise(b.rng, 0.3)
    terrain(b, lambda x, y: noise(x, y) * edge_window(x, y), {"sand": 6, "lsand": 3, "dirt": 1})


@asset("terrain")
def terrain_hill(b):
    noise = make_noise(b.rng, 0.4)

    def h(x, y):
        return 2.6 * bump(math.hypot(x, y) / 4.0) + noise(x, y) * edge_window(x, y) * 0.5

    terrain(b, h, lambda f: STONE if f.normal.z < 0.62 else GRASS, jit=0.15)


@asset("terrain")
def terrain_pond(b):
    noise = make_noise(b.rng, 0.25)

    def h(x, y):
        return -1.1 * bump(math.hypot(x, y) / 3.3) + noise(x, y) * edge_window(x, y)

    def color(f):
        z = f.calc_center_median().z
        return {"sand": 2, "dirt": 1} if z < -0.3 else ({"lgrass": 2, "sand": 1} if z < -0.08 else GRASS)
    terrain(b, h, color)
    b.cyl(2.9, 2.9, 0.02, seg=10, loc=(0, 0, -0.42), color={"water": 3, "dwater": 1})


@asset("terrain")
def terrain_cliff(b):
    """8 m wide rock wall, 6 m tall; the ends stay flat so segments line up along X."""
    v = b._cube(M((0, 0, 3), scale=(8, 3, 6)), "stone", False, 0, 3)
    b.jitter(v, (0.3, 0.7, 0.35), keep=lambda v: abs(v.co.x) > 3.99 or v.co.z < 0.01)
    b.paint(v, lambda f: GRASS if f.normal.z > 0.7 else STONE)


@asset("terrain")
def terrain_mountain(b):
    """Big backdrop mountain (30 m wide, 18 m tall) for the skyline."""
    prof = [(15, 0), (12.5, 4), (9.5, 8), (6.5, 11.5), (3.5, 15), (0, 18)]
    v = b.lathe(prof, seg=10, color="stone", jit=(1.2, 1.2, 0.8), keep=lambda v: v.co.z < 0.1)

    def color(f):
        z = f.calc_center_median().z
        if z > 12.5:
            return {"white": 4, "lstone": 1}
        return STONE if z > 6 else {"dgrass": 3, "dstone": 2, "olive": 1}
    b.paint(v, color)


def conifer(b, r, z0, h, n=9, droop=0.15, tilt=0.0):
    """One tier of a conifer: a spiky skirt of boughs that droops at its tips, a sloping
    shoulder and a tip, with a shallow underside."""
    rot = b.rng.uniform(0, 360)
    pts, faces = [], []
    for k in range(n):
        a = 2 * math.pi * k / n + b.rng.uniform(-0.08, 0.08)
        long = k % 2 == 0
        rr = r * (1.0 if long else 0.66) * b.rng.uniform(0.9, 1.06)
        pts.append((rr * math.cos(a), rr * math.sin(a), z0 - (droop if long else droop * 0.2)))
    for k in range(n):
        a = 2 * math.pi * (k + 0.5) / n
        rr = r * 0.52 * b.rng.uniform(0.9, 1.1)
        pts.append((rr * math.cos(a), rr * math.sin(a), z0 + h * 0.42 + b.rng.uniform(-0.04, 0.04)))
    pts.append((0, 0, z0 + h))          # tip, index 2n
    pts.append((0, 0, z0 + h * 0.12))   # underside centre, index 2n+1
    for k in range(n):
        k1 = (k + 1) % n
        faces += [(k, k1, n + k), (k1, n + k1, n + k), (n + k, n + k1, 2 * n),
                  (k1, k, 2 * n + 1)]
        # a second shoulder triangle so each bough has its own ridge
    b.poly(pts, faces, rot=(0, 0, rot),
           color=lambda f: ({"dgrass": 1, "dbark": 1} if f.normal.z < 0.0 else
                            {"dgrass": 4, "grass": 3, "lgrass": 1} if f.normal.z > 0.45 else
                            {"dgrass": 5, "grass": 2}))


def branch(b, p0, d, length, r, depth, color="dbark"):
    p0 = Vector(p0)
    d = Vector(d).normalized()
    p1 = p0 + d * length
    b.limb(p0, p1, r, r * 0.55, 4, color)
    if depth > 0:
        for s in (-1, 1):
            side = Vector((-d.y, d.x, 0.0))
            if side.length < 1e-3:
                side = Vector((1.0, 0.0, 0.0))
            nd = (d + side.normalized() * s * b.rng.uniform(0.5, 0.9) + Vector((0, 0, 0.25))).normalized()
            branch(b, p0 + (p1 - p0) * b.rng.uniform(0.5, 0.85), nd, length * 0.62, r * 0.55, depth - 1, color)
        branch(b, p1, (d + Vector((b.rng.uniform(-0.2, 0.2), b.rng.uniform(-0.2, 0.2), 0.2))), length * 0.6,
               r * 0.5, depth - 1, color)


def stone_color(f):
    n = f.normal
    if n.z > 0.5:
        return {"stone": 3, "lstone": 3, "olive": 1}
    if n.z < -0.3:
        return {"dstone": 3, "stone": 1}
    return {"stone": 4, "dstone": 2, "lstone": 2}


def pebbles(b, n, spread, cx=0.0, cy=0.0):
    for _ in range(n):
        a, r = b.rng.uniform(0, 6.28), b.rng.uniform(0.3, 1.0) * spread
        s = b.rng.uniform(0.04, 0.09)
        b.ico(s, 1, loc=(cx + r * math.cos(a), cy + r * math.sin(a), s * 0.4), scale=(1.2, 1, 0.6), color=STONE,
              jit=s * 0.1, floor=0)


# ============================== SCENERY ====================================
@asset("scenery")
def tree_pine(b):
    # Flared roots and a bare lower trunk, like a real pine, so you can walk under the boughs.
    b.lathe([(0.36, 0), (0.24, 0.22), (0.17, 0.9), (0.13, 2.0), (0.1, 3.4)], seg=7,
            color={"dbark": 3, "wood": 1}, jit=0.015)
    for a in (20, 140, 250):
        r = math.radians(a)
        b.limb((0.15 * math.cos(r), 0.15 * math.sin(r), 0.35), (0.5 * math.cos(r), 0.5 * math.sin(r), 0.0),
               0.09, 0.04, 4, "dbark")
    for r, z0, h in ((1.65, 1.35, 1.3), (1.4, 2.0, 1.25), (1.15, 2.65, 1.2), (0.92, 3.3, 1.15),
                     (0.7, 3.95, 1.05), (0.46, 4.5, 0.8)):
        conifer(b, r, z0, h, n=9, droop=0.2)
    b.cyl(0.03, 0, 0.35, seg=4, loc=(0, 0, 5.15), color="dbark")


@asset("scenery")
def tree_pine_tall(b):
    b.lathe([(0.42, 0), (0.28, 0.25), (0.2, 1.0), (0.15, 2.6), (0.1, 5.0)], seg=7,
            color={"dbark": 3, "wood": 1}, jit=0.015)
    for a in (30, 150, 270):
        r = math.radians(a)
        b.limb((0.18 * math.cos(r), 0.18 * math.sin(r), 0.4), (0.62 * math.cos(r), 0.62 * math.sin(r), 0.0),
               0.1, 0.04, 4, "dbark")
    for i in range(8):
        r = 1.9 - i * 0.2
        conifer(b, r, 2.15 + i * 0.78, 1.35 - i * 0.07, n=10, droop=0.22 - i * 0.012)
    b.cyl(0.035, 0, 0.55, seg=4, loc=(0, 0, 8.6), color="dbark")


@asset("scenery")
def tree_oak(b):
    b.lathe([(0.55, 0), (0.36, 0.3), (0.28, 1.1), (0.23, 2.2), (0.2, 2.7)], seg=8,
            color={"dbark": 3, "wood": 1}, jit=0.03)
    for a in (10, 100, 190, 280):  # buttress roots
        r = math.radians(a + b.rng.uniform(-15, 15))
        b.limb((0.22 * math.cos(r), 0.22 * math.sin(r), 0.55), (0.75 * math.cos(r), 0.75 * math.sin(r), 0.0),
               0.12, 0.05, 4, "dbark")
    for p1, p2 in (((0.9, 0.3, 2.9), (1.5, 0.5, 3.4)), ((-0.85, -0.4, 3.0), (-1.4, -0.5, 3.5)),
                   ((0.1, 0.8, 3.0), (0.2, 1.3, 3.6)), ((0.1, -0.2, 3.2), (0.0, 0.0, 4.0))):
        b.limb((0, 0, 1.9), p1, 0.14, 0.09, 5, "dbark")
        b.limb(p1, p2, 0.09, 0.05, 5, "dbark")

    def leaf(f):
        if f.normal.z < -0.3:
            return {"dgrass": 3, "dbark": 1}
        return {"grass": 3, "lgrass": 2, "dgrass": 1} if f.normal.z > 0.35 else {"grass": 3, "dgrass": 2}
    lumps = [((0, 0, 3.6), 1.45), ((1.15, 0.3, 3.0), 1.0), ((-1.1, -0.3, 3.1), 1.0), ((0.2, -1.0, 3.2), 0.9),
             ((-0.3, 1.0, 3.3), 0.95), ((0.6, 0.6, 4.2), 0.85), ((-0.7, -0.3, 4.3), 0.85),
             ((0.1, -0.5, 4.7), 0.7), ((1.6, -0.2, 3.5), 0.55), ((-1.55, 0.3, 3.6), 0.55)]
    for loc, r in lumps:
        b.ico(r, 1, loc=loc, rot=(b.rng.uniform(0, 90), 0, b.rng.uniform(0, 90)), color=leaf, jit=r * 0.12)


@asset("scenery")
def tree_dead(b):
    b.lathe([(0.4, 0), (0.28, 0.25), (0.22, 1.0), (0.15, 2.0), (0.08, 3.0), (0.0, 3.35)], seg=6,
            color={"dbark": 3, "dstone": 1, "wood": 1}, jit=0.035)
    for a in (30, 160, 290):
        r = math.radians(a)
        b.limb((0.2 * math.cos(r), 0.2 * math.sin(r), 0.5), (0.65 * math.cos(r), 0.65 * math.sin(r), 0.0),
               0.1, 0.03, 4, "dbark")
    branch(b, (0, 0, 1.5), (0.9, 0.2, 0.9), 0.95, 0.075, 2)
    branch(b, (0, 0, 2.0), (-0.9, 0.35, 0.8), 0.9, 0.07, 2)
    branch(b, (0, 0, 2.5), (0.3, -0.9, 0.9), 0.8, 0.06, 2)
    branch(b, (0, 0, 2.8), (-0.2, 0.6, 1.0), 0.55, 0.045, 1)


@asset("scenery")
def bush(b):
    def leaf(f):
        if f.normal.z < -0.2:
            return {"dgrass": 3, "dbark": 1}
        return {"grass": 3, "lgrass": 2, "dgrass": 1, "olive": 1} if f.normal.z > 0.3 else {"grass": 2, "dgrass": 2}
    for loc, r in (((0, 0, 0.38), 0.52), ((0.5, 0.15, 0.3), 0.4), ((-0.45, -0.1, 0.28), 0.4), ((0.05, 0.4, 0.28), 0.36),
                   ((0.25, -0.35, 0.25), 0.33), ((-0.3, 0.35, 0.22), 0.3), ((0.05, 0.0, 0.62), 0.32),
                   ((0.62, -0.2, 0.18), 0.22), ((-0.65, 0.2, 0.17), 0.22)):
        b.ico(r, 1, loc=loc, scale=(1, 1, 0.8), rot=(0, 0, b.rng.uniform(0, 90)), color=leaf, jit=r * 0.14, floor=0)
    for _ in range(5):  # a few bare twigs poking out
        a = b.rng.uniform(0, 6.28)
        b.limb((0.3 * math.cos(a), 0.3 * math.sin(a), 0.35), (0.62 * math.cos(a), 0.62 * math.sin(a), 0.7),
               0.02, 0.0, 3, "dbark")


@asset("scenery")
def grass_tuft(b):
    for _ in range(16):
        a = b.rng.uniform(0, 2 * math.pi)
        r = b.rng.uniform(0, 0.1)
        h = b.rng.uniform(0.25, 0.55)
        lean = b.rng.uniform(0.05, 0.22)
        x0, y0 = r * math.cos(a), r * math.sin(a)
        dx, dy = math.cos(a) * lean, math.sin(a) * lean
        b.tube([(x0, y0, 0), (x0 + dx * 0.4, y0 + dy * 0.4, h * 0.55), (x0 + dx, y0 + dy, h)],
               [0.03, 0.022, 0.0], seg=3, color={"lgrass": 3, "grass": 3, "olive": 1, "sand": 0.5})


@asset("scenery")
def flowers(b):
    for _ in range(9):
        x, y = b.rng.uniform(-0.38, 0.38), b.rng.uniform(-0.38, 0.38)
        h = b.rng.uniform(0.22, 0.42)
        b.tube([(x, y, 0), (x + 0.015, y, h * 0.5), (x, y + 0.01, h)], [0.014, 0.012, 0.01], seg=3, color="grass")
        for s in (-1, 1):
            a = b.rng.uniform(0, 180)
            b.slab([(0, 0), (0.07, 0.025), (0.13, 0), (0.07, -0.025)], 0.008, plane="XY",
                   loc=(x, y, h * 0.3), rot=(s * 25, 0, a), color={"lgrass": 2, "grass": 1})
        petal = b.rng.choice(("yellow", "red", "purple", "white"))
        for k in range(5):
            a = 72 * k + b.rng.uniform(-8, 8)
            with b.at(loc=(x, y, h), rot=(0, 0, a)):
                b.box((0.05, 0.028, 0.012), (0.04, 0, 0), rot=(0, -12, 0), color=petal)
        b.ico(0.02, 1, loc=(x, y, h + 0.01), color="yellow" if petal != "yellow" else "orange")


@asset("scenery")
def rock_small(b):
    b.ico(0.45, 2, loc=(0, 0, 0.18), scale=(1.2, 1, 0.65), rot=(0, 0, b.rng.uniform(0, 90)), color=stone_color,
          jit=0.06, floor=0)
    b.ico(0.2, 1, loc=(0.45, 0.2, 0.08), scale=(1.1, 1, 0.65), color=stone_color, jit=0.03, floor=0)
    pebbles(b, 4, 0.7)


@asset("scenery")
def rock_large(b):
    v = b.ico(1.4, 2, loc=(0, 0, 0.75), scale=(1.3, 1, 0.8), rot=(0, 0, 20), color=stone_color, jit=0.22, floor=0)
    b.paint(v, lambda f: {"olive": 2, "grass": 2, "lgrass": 1} if f.normal.z > 0.62 else stone_color(f))
    b.ico(0.6, 2, loc=(1.35, 0.7, 0.2), scale=(1.1, 1, 0.7), color=stone_color, jit=0.09, floor=0)
    b.ico(0.4, 1, loc=(-1.3, 0.9, 0.12), scale=(1.2, 1, 0.6), color=stone_color, jit=0.05, floor=0)
    for _ in range(3):  # tufts of grass in the crevices
        a = b.rng.uniform(0, 6.28)
        for k in range(4):
            b.limb((1.5 * math.cos(a), 1.2 * math.sin(a), 0.1), (1.6 * math.cos(a) + k * 0.03 - 0.05, 1.3 * math.sin(a), 0.45),
                   0.03, 0.0, 3, "lgrass")
    pebbles(b, 8, 2.0)


@asset("scenery")
def rock_cluster(b):
    for loc, r, s in (((0, 0, 0.5), 0.9, (1.1, 1, 0.9)), ((1.0, 0.4, 0.3), 0.6, (1, 1.2, 0.8)),
                      ((-0.8, 0.6, 0.25), 0.5, (1.2, 1, 0.7)), ((0.3, -0.9, 0.15), 0.35, (1, 1, 0.8)),
                      ((-0.4, -0.7, 0.1), 0.25, (1.3, 1, 0.7)), ((1.2, -0.5, 0.08), 0.2, (1.2, 1, 0.7))):
        v = b.ico(r, 2 if r > 0.5 else 1, loc=loc, scale=s, rot=(0, 0, b.rng.uniform(0, 90)), color=stone_color,
                  jit=r * 0.15, floor=0)
        b.paint(v, lambda f: {"olive": 2, "grass": 1} if f.normal.z > 0.6 else stone_color(f))
    pebbles(b, 8, 1.6)


@asset("scenery")
def log_fallen(b):
    bark = lambda f: "lwood" if abs(f.normal.x) > 0.9 else {"dbark": 3, "wood": 2, "dstone": 0.5}
    b.cyl(0.3, 0.27, 3.0, seg=10, loc=(0, 0, 0.28), rot=(0, 90, 0), color=bark, jit=0.025)
    for sx in (-1, 1):  # growth rings on the cut ends
        b.cyl(0.19, 0.19, 0.012, seg=10, loc=(sx * 1.505, 0, 0.28), rot=(0, 90, 0), color="lsand")
        b.cyl(0.09, 0.09, 0.016, seg=8, loc=(sx * 1.506, 0, 0.28), rot=(0, 90, 0), color="sand")
    for x, a in ((0.5, 70), (-0.7, 250)):  # branch stubs
        r = math.radians(a)
        b.limb((x, 0.22 * math.cos(r), 0.28 + 0.22 * math.sin(r) * 0.6 + 0.1),
               (x + 0.12, 0.55 * math.cos(r), 0.28 + 0.45 * abs(math.sin(r)) + 0.2), 0.07, 0.03, 5, "dbark")
    for x in (-0.9, -0.3, 0.6):  # moss
        b.ico(0.18, 1, loc=(x, b.rng.uniform(-0.08, 0.08), 0.52), scale=(1.8, 1, 0.45), color={"olive": 2, "grass": 2, "lgrass": 1},
              jit=0.03)
    for x, y in ((-0.4, 0.3), (-0.55, 0.36)):  # little toadstools
        b.cyl(0.015, 0.02, 0.07, seg=4, loc=(x, y, 0.04), color="bone")
        b.lathe([(0.0, 0.0), (0.05, -0.01), (0.04, 0.025), (0.0, 0.04)], seg=6, loc=(x, y, 0.09), color="orange")


@asset("scenery")
def tree_stump(b):
    b.lathe([(0.56, 0), (0.42, 0.12), (0.34, 0.3), (0.32, 0.55)], seg=9,
            color=lambda f: "lwood" if f.normal.z > 0.9 else {"dbark": 3, "wood": 1}, jit=0.03)
    for rad, col in ((0.26, "lsand"), (0.17, "sand"), (0.08, "lsand")):
        b.cyl(rad, rad, 0.012, seg=9, loc=(0, 0, 0.552), color=col)
    for a in (20, 90, 160, 230, 300):
        r = math.radians(a)
        b.limb((0.3 * math.cos(r), 0.3 * math.sin(r), 0.2), (0.78 * math.cos(r), 0.78 * math.sin(r), 0.0),
               0.1, 0.035, 4, "dbark")
    b.ico(0.16, 1, loc=(0.3, 0.1, 0.5), scale=(1.4, 1, 0.5), color={"olive": 2, "grass": 1}, jit=0.02)
    b.cyl(0.014, 0.018, 0.06, seg=4, loc=(0.4, -0.25, 0.04), color="bone")
    b.lathe([(0.0, 0.0), (0.045, -0.01), (0.035, 0.02), (0.0, 0.035)], seg=6, loc=(0.4, -0.25, 0.08), color="flesh")


@asset("scenery")
def fence_wood(b):
    """2 m fence segment with one post at x=-1; place them every 2 m and cap with fence_post."""
    wood = {"wood": 3, "lwood": 2, "dbark": 1}
    b.box((0.12, 0.12, 1.1), (-1, 0, 0.55), rot=(0, 0, 0), color=wood, jit=0.006)
    b.cyl(0.085, 0, 0.15, seg=4, loc=(-1, 0, 1.175), rot=(0, 0, 45), color="wood")
    b.box((0.14, 0.14, 0.04), (-1, 0, 0.02), color="dsoil")
    for z in (0.45, 0.85):
        tilt = b.rng.uniform(-1.5, 1.5)
        b.box((2.0, 0.05, 0.14), (0, -0.08, z), rot=(0, tilt, 0), color={"lwood": 3, "wood": 2, "dbark": 1}, jit=0.004)
        b.box((0.07, 0.054, 0.15), (1.0, -0.08, z), rot=(0, tilt, 0), color="dbark")  # split end
        for x in (-0.97, 0.0, 0.97):
            b.box((0.02, 0.012, 0.02), (x, -0.11, z + 0.02), color="steel")


@asset("scenery")
def fence_post(b):
    b.box((0.12, 0.12, 1.1), (0, 0, 0.55), color={"wood": 3, "lwood": 2, "dbark": 1}, jit=0.006)
    b.cyl(0.085, 0, 0.15, seg=4, loc=(0, 0, 1.175), rot=(0, 0, 45), color="wood")
    b.box((0.14, 0.14, 0.04), (0, 0, 0.02), color="dsoil")


@asset("scenery")
def stone_wall(b):
    """4 m long wall segment, tiles along X."""
    b.box((4.0, 0.42, 1.15), (0, 0, 0.575), color="dstone")
    for row in range(4):
        x = -2.0 + (0.0 if row % 2 == 0 else -0.35)
        z = 0.15 + row * 0.29
        while x < 2.0:
            w = b.rng.uniform(0.4, 0.75)
            x1, x0 = min(x + w, 2.0), max(x, -2.0)
            if x1 - x0 > 0.12:
                hgt = b.rng.uniform(0.25, 0.3)
                b.box((x1 - x0 - 0.04, b.rng.uniform(0.48, 0.54), hgt), ((x0 + x1) / 2, 0, z), color=STONE, jit=0.02)
            x += w
    x = -2.0
    while x < 2.0:  # capstones
        w = b.rng.uniform(0.5, 0.9)
        x1, x0 = min(x + w, 2.0), max(x, -2.0)
        if x1 - x0 > 0.12:
            b.box((x1 - x0 - 0.03, 0.56, 0.12), ((x0 + x1) / 2, 0, 1.21), color={"lstone": 2, "stone": 1}, jit=0.018, cuts=1)
        x += w
    for _ in range(4):
        b.ico(0.1, 1, loc=(b.rng.uniform(-1.8, 1.8), b.rng.uniform(-0.2, 0.2), 1.25), scale=(1.5, 1, 0.5),
              color={"olive": 2, "grass": 1}, jit=0.02)


@asset("scenery")
def crate(b):
    plank = {"lwood": 3, "wood": 1}
    b.box((1, 1, 1), (0, 0, 0.5), color=plank, cuts=1)
    for z in (0.34, 0.67):  # plank seams on every side
        for y in (-0.502, 0.502):
            b.box((1.0, 0.008, 0.012), (0, y, z), color="dbark")
        for x in (-0.502, 0.502):
            b.box((0.008, 1.0, 0.012), (x, 0, z), color="dbark")
    t, o = 0.1, 0.5 - 0.05 + 0.015
    for s1 in (-1, 1):
        for s2 in (-1, 1):
            b.box((1.03, t, t), (0, s1 * o, 0.5 + s2 * o), color="wood")
            b.box((t, 1.03, t), (s1 * o, 0, 0.5 + s2 * o), color="wood")
            b.box((t, t, 1.03), (s1 * o, s2 * o, 0.5), color="wood")
    for y in (-0.515, 0.515):
        b.box((1.2, 0.03, 0.1), (0, y, 0.5), rot=(0, 45, 0), color="wood")
        for sx in (-1, 1):
            for sz in (-1, 1):
                b.box((0.03, 0.01, 0.03), (sx * 0.43, y * 1.01, 0.5 + sz * 0.43), color="steel")


@asset("scenery")
def barrel(b):
    staves = lambda f: "dbark" if abs(f.normal.z) > 0.9 else (("wood", "lwood", "wood")[f.index % 3])
    b.lathe([(0.31, 0), (0.355, 0.12), (0.39, 0.3), (0.4, 0.5), (0.39, 0.7), (0.355, 0.88), (0.31, 1.0)], seg=12,
            color=staves, jit=0.004)
    b.cyl(0.275, 0.275, 0.02, seg=12, loc=(0, 0, 0.998), color={"lwood": 3, "wood": 1})
    b.box((0.55, 0.012, 0.014), (0, 0, 1.008), color="dbark")
    for z, r in ((0.1, 0.345), (0.3, 0.392), (0.7, 0.392), (0.9, 0.345)):
        b.cyl(r, r, 0.055, seg=12, loc=(0, 0, z), color={"gunmetal": 2, "steel": 1, "dbark": 1})
    b.box((0.04, 0.04, 0.012), (0.12, 0.08, 1.006), color="gunmetal")


@asset("scenery")
def barrel_explosive(b):
    b.lathe([(0.3, 0), (0.3, 0.9)], seg=12, color=lambda f: "steel" if abs(f.normal.z) > 0.9 else {"red": 4, "roof": 1},
            jit=0.004)
    for z in (0.04, 0.3, 0.6, 0.86):
        b.cyl(0.315, 0.315, 0.04, seg=12, loc=(0, 0, z), color="gunmetal")
    b.cyl(0.306, 0.306, 0.15, seg=12, loc=(0, 0, 0.45), color=lambda f: "yellow" if f.index % 2 else "black")
    b.cyl(0.05, 0.05, 0.035, seg=8, loc=(0.15, 0, 0.918), color="gunmetal")
    b.cyl(0.03, 0.03, 0.02, seg=6, loc=(-0.14, 0.08, 0.912), color="steel")
    b.box((0.012, 0.17, 0.1), (0.0, -0.308, 0.45), color="black")  # warning plate
    b.box((0.012, 0.15, 0.08), (0.0, -0.312, 0.45), color="yellow")
    b.box((0.014, 0.025, 0.05), (0.0, -0.314, 0.46), color="black")


@asset("scenery")
def cabin(b):
    logc = {"lwood": 3, "wood": 3, "dbark": 1}
    b.box((4.3, 5.3, 0.3), (0, 0, 0.15), color={"dstone": 2, "stone": 1}, cuts=2, jit=0.01)
    # Walls of stacked round logs, their ends poking out past the corners.
    b.box((3.9, 4.9, 2.3), (0, 0, 1.45), color="dbark")
    for i in range(8):
        z = 0.42 + i * 0.285
        off = 0.0 if i % 2 == 0 else 0.07
        for sy in (-1, 1):
            b.cyl(0.15, 0.15, 4.3 + off, seg=7, loc=(0, sy * 2.4, z), rot=(0, 90, 0), color=logc, jit=0.01)
        for sx in (-1, 1):
            b.cyl(0.15, 0.15, 5.3 - off, seg=7, loc=(sx * 1.9, 0, z + 0.14), rot=(90, 0, 0), color=logc, jit=0.01)
    # Roof: tiled with overlapping shingle rows over a dark deck.
    b.prism(4.9, 5.8, 1.7, loc=(0, 0, 2.6), color="dbark")
    th = math.degrees(math.atan2(1.7, 2.45))
    rows = 7
    for side in (-1, 1):
        for k in range(rows):
            t0, t1 = k / rows, (k + 1) / rows
            tm = (t0 + t1) / 2
            ln = math.hypot(2.45 * (t1 - t0), 1.7 * (t1 - t0)) * 1.25
            b.box((ln, 5.9, 0.05), (side * (2.45 + 0.1) * (1 - tm) , 0, 4.3 - 1.7 * (1 - tm) + 0.04 + 0.0),
                  rot=(0, side * th, 0), color={"roof": 3, "dbark": 1, "red": 0.5}, jit=0.012)
    b.box((0.18, 6.0, 0.14), (0, 0, 4.34), color="dbark")
    b.box((4.0, 5.0, 0.1), (0, 0, 2.55), color="dbark")
    # Front: door in a frame, a porch step and a lantern hook.
    b.box((1.1, 0.1, 2.0), (0, -2.58, 1.3), color="wood")
    b.box((0.95, 0.08, 1.85), (0, -2.62, 1.22), color={"dbark": 3, "wood": 1})
    for x in (-0.3, 0.0, 0.3):
        b.box((0.012, 0.01, 1.8), (x, -2.665, 1.22), color="black")
    b.box((0.06, 0.06, 0.06), (0.3, -2.68, 1.2), color="brass")
    b.box((1.7, 0.8, 0.18), (0, -2.95, 0.09), color={"lwood": 2, "wood": 1}, cuts=1)
    b.box((1.2, 0.5, 0.16), (0, -3.28, 0.08), color="wood")
    # Windows with shutters and sills.
    def window(x, y, face, shut=True):
        w = (0.95, 0.06, 0.85) if face == "f" else (0.06, 0.95, 0.85)
        o = 0.0
        b.box(w, (x, y, 1.55), color="lwood")
        inner = (0.75, 0.08, 0.65) if face == "f" else (0.08, 0.75, 0.65)
        b.box(inner, (x, y + (-0.012 if face == "f" else 0), 1.55), color="black")
        cross_h = (0.75, 0.09, 0.04) if face == "f" else (0.09, 0.75, 0.04)
        cross_v = (0.04, 0.09, 0.65) if face == "f" else (0.09, 0.04, 0.65)
        b.box(cross_h, (x, y + (-0.012 if face == "f" else 0), 1.55), color="dbark")
        b.box(cross_v, (x, y + (-0.012 if face == "f" else 0), 1.55), color="dbark")
        sill = (1.1, 0.16, 0.06) if face == "f" else (0.16, 1.1, 0.06)
        b.box(sill, (x + (0 if face == "f" else (0.06 if x > 0 else -0.06)), y + (-0.06 if face == "f" else 0), 1.1), color="wood")
        if shut:
            for s in (-1, 1):
                sh = (0.42, 0.04, 0.85) if face == "f" else (0.04, 0.42, 0.85)
                dx = s * 0.7 if face == "f" else 0
                dy = 0 if face == "f" else s * 0.7
                b.box(sh, (x + dx, y + dy + (-0.03 if face == "f" else 0), 1.55), color={"wood": 2, "dbark": 1})
    for x in (-1.35, 1.35):
        window(x, -2.6, "f")
    for x in (-2.1, 2.1):
        window(x, 0.6, "s")
    # Chimney with a cap, and a stack of firewood against the +X wall.
    b.box((0.7, 0.7, 2.4), (1.2, 1.4, 3.3), color=STONE, cuts=1, jit=0.02)
    b.box((0.85, 0.85, 0.1), (1.2, 1.4, 4.55), color="lstone")
    b.box((0.4, 0.4, 0.1), (1.2, 1.4, 4.65), color="black")
    for row in range(3):
        for k in range(4 - row):
            b.cyl(0.09, 0.09, 0.6, seg=6, loc=(2.35, -1.6 + k * 0.2 + row * 0.1, 0.12 + row * 0.16), rot=(0, 90, 0),
                  color={"lwood": 2, "wood": 1, "bone": 0.3})
    b.box((0.7, 0.7, 0.04), (-1.9, 3.0, 0.02), color="dbark")  # doormat-ish boards by the back


@asset("scenery")
def watchtower(b):
    """Lookout tower with a 3.6 m square deck (top at z=4.7) under a pyramid roof. A ladder
    on the -Y side climbs to a gap in the railing; a second gap on the +Y side is where a
    bridge_plank docks, so two towers facing each other 9.7 m apart (center to center)
    can be joined."""
    top, half = 4.7, 1.8

    def leg(z):  # distance of the splayed legs from the center at height z
        return 1.55 - 0.2 * z / (top - 0.2)
    for sx in (-1, 1):
        for sy in (-1, 1):
            b.beam((sx * leg(0), sy * leg(0), 0), (sx * leg(top), sy * leg(top), top - 0.2), 0.24, color="dbark")
    for side in range(4):
        gap = side in (0, 2)  # ladder (-Y) and bridge (+Y)
        with b.at(rot=(0, 0, 90 * side)):
            for z0, z1 in ((0.3, 2.35), (2.35, 4.4)):  # two tiers of cross braces
                for s in (-1, 1):
                    b.beam((-s * leg(z0), -leg(z0) - 0.13, z0), (s * leg(z1), -leg(z1) - 0.13, z1), 0.08,
                           color="wood")
            b.box((2 * leg(2.35), 0.1, 0.12), (0, -leg(2.35) - 0.13, 2.35), color="wood")
            b.box((3.6, 0.12, 0.25), (0, -half + 0.06, top - 0.32), color="dbark")  # rim joist
            b.box((0.12, 0.12, 2.2), (1.72, -1.72, top + 1.1), color="wood")  # corner post
            for z in (top + 0.5, top + 0.95):
                if gap:
                    for s in (-1, 1):
                        b.box((1.2, 0.08, 0.1), (s * 1.12, -1.75, z), color="lwood")
                else:
                    b.box((3.5, 0.08, 0.1), (0, -1.75, z), color="lwood")
            if gap:
                for s in (-1, 1):
                    b.box((0.1, 0.1, 1.05), (s * 0.55, -1.75, top + 0.52), color="wood")
    b.box((2 * half, 2 * half, 0.2), (0, 0, top - 0.1), color={"lwood": 2, "wood": 1}, cuts=3)
    for x in (-0.9, 0, 0.9):
        b.box((0.14, 2 * half - 0.2, 0.18), (x, 0, top - 0.29), color="dbark")  # floor beams
    b.cyl(2.85, 0, 1.4, seg=4, loc=(0, 0, top + 2.2 + 0.7), rot=(0, 0, 45), color={"roof": 3, "dbark": 1})
    b.box((3.6, 3.6, 0.08), (0, 0, top + 2.2 - 0.04), color="dbark")  # ceiling under the roof
    # Ladder: 0.3 m out from the deck's edge, its rails running on up past the deck as
    # handholds either side of the railing gap.
    ly = -half - 0.3
    for x in (-0.45, 0.45):
        b.box((0.08, 0.08, top + 1.0), (x, ly, (top + 1.0) / 2), color="dbark")
        b.box((0.08, 0.32, 0.08), (x, ly + 0.17, top - 0.15), color="dbark")  # brackets to the deck
        b.box((0.08, 0.52, 0.08), (x, ly + 0.26, 2.35), color="dbark")
    for i in range(1, 16):
        b.box((0.82, 0.07, 0.07), (0, ly, 0.3 * i), color="wood")


@asset("scenery")
def bridge_plank(b):
    """Plank footbridge between two watchtowers, 6.4 m long along Y and 1 m wide, with
    rope handrails. Its deck is at z=0 at both ends and sags 0.15 m in the middle. The
    last 0.15 m at each end rests on a tower's deck, through the railing gap."""
    L, n = 6.4, 17

    def sag(y):
        return -0.15 * (1 - (2 * y / L) ** 2)
    for i in range(n):
        y = -L / 2 + (i + 0.5) * L / n
        tilt = math.degrees(math.atan(0.15 * 8 * y / L ** 2))
        b.box((1.0 + b.rng.uniform(-0.06, 0.06), L / n - 0.04, 0.06),
              (b.rng.uniform(-0.03, 0.03), y, sag(y) - 0.03), rot=(tilt, 0, b.rng.uniform(-2, 2)),
              color={"wood": 3, "lwood": 2, "dbark": 1})
    ys = [-L / 2 + L * k / 8 for k in range(9)]
    for x in (-0.32, 0.32):  # stringers under the planks
        for y0, y1 in zip(ys, ys[1:]):
            b.beam((x, y0, sag(y0) - 0.1), (x, y1, sag(y1) - 0.1), 0.1, color="dbark")
    end = L / 2 - 0.27  # the posts stand just off the towers' decks
    for sy in (-1, 1):
        for x in (-0.5, 0.5):
            b.box((0.1, 0.1, 1.35), (x, sy * end, 0.35), color="dbark")
    # Rope handrails at two heights, hanging in a shallow curve, with hangers down to
    # the deck edge.
    for x in (-0.5, 0.5):
        for h, droop in ((1.0, 0.25), (0.5, 0.15)):
            pts = [(x, y, h + sag(y) / 0.15 * droop) for y in
                   (-end + 2 * end * k / 10 for k in range(11))]
            for p0, p1 in zip(pts, pts[1:]):
                b.beam(p0, p1, 0.045, color="lsand")
        for k in range(1, 8):
            y = -end + 2 * end * k / 8
            b.beam((x, y, sag(y)), (x, y, 1.0 + sag(y) / 0.15 * 0.25), 0.03, color="sand")


@asset("scenery")
def ruins_pillar(b):
    b.box((1.0, 1.0, 0.3), (0, 0, 0.15), color={"lstone": 2, "stone": 1}, jit=0.03)
    v = b.lathe([(0.38, 0.3), (0.35, 1.5), (0.34, 2.7)], seg=8, color="lstone")
    b.jitter([x for x in v if x.co.z > 2.6], (0.04, 0.04, 0.35))
    b.paint(v, lambda f: {"olive": 1, "lstone": 1} if f.calc_center_median().z < 0.9 else {"lstone": 3, "stone": 1})


@asset("scenery")
def ruins_arch(b):
    for x in (-1.5, 1.5):
        b.box((0.9, 0.9, 0.3), (x, 0, 0.15), color="stone", jit=0.03)
        b.box((0.7, 0.7, 3.0), (x, 0, 1.75), color={"lstone": 3, "stone": 1}, cuts=2, jit=0.03)
    b.box((4.2, 0.85, 0.6), (0, 0, 3.55), color={"lstone": 3, "stone": 1, "olive": 1}, cuts=2, jit=0.04)
    b.box((0.7, 0.6, 0.5), (0.4, 1.2, 0.25), rot=(8, 0, 25), color="lstone", jit=0.05)


@asset("scenery")
def campfire(b):
    b.cyl(0.55, 0.5, 0.04, seg=10, loc=(0, 0, 0.02), color={"dsoil": 2, "black": 1})
    b.cyl(0.35, 0.3, 0.03, seg=8, loc=(0, 0, 0.05), color={"black": 2, "dstone": 1, "stone": 1})  # ash bed
    for k in range(11):
        a = 2 * math.pi * k / 11 + b.rng.uniform(-0.1, 0.1)
        r = b.rng.uniform(0.1, 0.16)
        b.ico(r, 1, loc=(0.6 * math.cos(a), 0.6 * math.sin(a), r * 0.55), scale=(1.2, 1, 0.8),
              rot=(0, 0, math.degrees(a)), color=STONE, jit=0.025, floor=0)
    for k in range(5):  # logs leaning together
        a = math.radians(30 + 72 * k)
        b.limb((0.45 * math.cos(a), 0.45 * math.sin(a), 0.07), (0.05 * math.cos(a), 0.05 * math.sin(a), 0.5),
               0.06, 0.045, 6, {"dbark": 2, "black": 1, "wood": 1})
        b.cyl(0.05, 0.05, 0.012, seg=6, loc=(0.46 * math.cos(a), 0.46 * math.sin(a), 0.07), rot=(0, 90, math.degrees(a)),
              color="sand")
    b.box((0.7, 0.07, 0.07), (0, 0, 0.1), rot=(0, 0, 25), color={"dbark": 2, "black": 1})  # a charred log below
    b.cyl(0.25, 0, 0.6, seg=5, loc=(0, 0, 0.33), color="orange", glow=True)
    b.cyl(0.14, 0, 0.75, seg=4, loc=(0.03, 0.02, 0.4), rot=(0, 0, 30), color="yellow", glow=True)
    b.cyl(0.08, 0, 0.35, seg=4, loc=(-0.14, 0.08, 0.25), color="orange", glow=True)
    for k in range(5):
        a = b.rng.uniform(0, 6.28)
        b.box((0.03, 0.03, 0.03), (0.28 * math.cos(a), 0.28 * math.sin(a), 0.07), color="orange", glow=True)


@asset("scenery")
def signpost(b):
    b.box((0.12, 0.12, 1.8), (0, 0, 0.9), color={"wood": 3, "dbark": 1}, jit=0.005)
    b.cyl(0.085, 0, 0.12, seg=4, loc=(0, 0, 1.86), rot=(0, 0, 45), color="wood")
    b.ico(0.12, 1, loc=(0.0, 0.0, 0.04), scale=(1.4, 1.4, 0.4), color={"olive": 2, "grass": 1}, jit=0.02)
    b.slab([(-0.1, -0.13), (0.7, -0.13), (0.85, 0), (0.7, 0.13), (-0.1, 0.13)], 0.05, loc=(0, -0.09, 1.5),
           color={"lwood": 3, "wood": 1})
    b.slab([(0.1, -0.12), (-0.6, -0.12), (-0.75, 0), (-0.6, 0.12), (0.1, 0.12)], 0.05, loc=(0, -0.09, 1.15),
           rot=(0, 0, -25), color={"lwood": 3, "wood": 1})
    for z, w in ((1.5, 0.45), (1.505, 0.28)):  # carved lettering
        b.box((w, 0.012, 0.028), (0.28, -0.12, z), color="dbark")
    with b.at(loc=(0, -0.09, 1.15), rot=(0, 0, -25)):
        b.box((0.4, 0.012, 0.028), (-0.3, -0.03, 0.0), color="dbark")
    for x in (0.65, -0.1):
        b.box((0.02, 0.01, 0.02), (x, -0.12, 1.5), color="steel")


@asset("scenery")
def bridge_wood(b):
    """6 m long wooden bridge along Y, deck at z=0."""
    for i in range(16):
        y = -2.85 + i * 0.38
        b.box((2.1, 0.33, 0.07), (b.rng.uniform(-0.04, 0.04), y, -0.035), rot=(0, 0, b.rng.uniform(-2, 2)),
              color={"wood": 3, "lwood": 2, "dbark": 1})
    for x in (-0.8, 0.8):
        b.box((0.2, 6.2, 0.25), (x, 0, -0.2), color="dbark")
    for x in (-1.08, 1.08):
        for y in (-3.0, 0.0, 3.0):
            b.box((0.12, 0.12, 1.5), (x, y, 0.2), color="dbark")
        b.box((0.08, 6.1, 0.1), (x, 0, 0.9), color="wood")


@asset("scenery")
def well(b):
    b.cyl(0.85, 0.85, 0.02, seg=12, loc=(0, 0, 0.55), color="dwater")
    for course in range(3):
        for k in range(12):
            a = 360 * (k + course * 0.5) / 12
            with b.at(rot=(0, 0, a)):
                b.box((0.3, b.rng.uniform(0.52, 0.62), 0.3), (0.84, 0, 0.17 + course * 0.31), color=STONE, jit=0.02)
    for k in range(6):
        b.ico(0.08, 1, loc=(0.9 * math.cos(k), 0.9 * math.sin(k), 0.95), scale=(1.4, 1, 0.5), color={"olive": 2, "grass": 1},
              jit=0.02)
    for x in (-0.95, 0.95):
        b.box((0.14, 0.14, 2.0), (x, 0, 1.4), color={"wood": 2, "dbark": 1})
    for sy in (-1, 1):
        b.beam((-0.95, 0, 2.3), (-0.55, sy * 0.15, 1.7), 0.07, color="wood")
        b.beam((0.95, 0, 2.3), (0.55, sy * 0.15, 1.7), 0.07, color="wood")
    b.prism(1.3, 2.5, 0.7, loc=(0, 0, 2.35), rot=(0, 0, 90), color="dbark")
    th = math.degrees(math.atan2(0.7, 0.65))
    for side in (-1, 1):
        for k in range(3):
            tm = (k + 0.5) / 3
            b.box((2.65, 0.5, 0.04), (0, side * 0.72 * (1 - tm), 3.05 - 0.7 * (1 - tm) + 0.05),
                  rot=(-side * th, 0, 0), color={"roof": 3, "dbark": 1}, jit=0.01)
    b.cyl(0.06, 0.06, 1.9, seg=6, loc=(0, 0, 1.9), rot=(0, 90, 0), color="lwood")
    b.box((0.02, 0.02, 0.6), (0, 0, 1.6), color="lsand")
    b.lathe([(0.12, 0), (0.15, 0.22)], seg=8, loc=(0, 0, 1.08), color="wood")
    b.cyl(0.155, 0.155, 0.025, seg=8, loc=(0, 0, 1.14), color="gunmetal")
    b.cyl(0.14, 0.14, 0.025, seg=8, loc=(0, 0, 1.22), color="gunmetal")
    b.limb((0.0, 0.0, 1.33), (0.0, 0.0, 1.9), 0.012, 0.012, 3, "lsand")
    b.box((0.04, 0.3, 0.04), (0.95, 0.15, 1.7), color="dbark")  # crank
    b.box((0.04, 0.04, 0.25), (0.95, 0.3, 1.58), color="dbark")


@asset("scenery")
def lamp_post(b):
    b.box((0.3, 0.3, 0.12), (0, 0, 0.06), color="stone", jit=0.01)
    b.box((0.14, 0.14, 2.4), (0, 0, 1.2), color={"dbark": 3, "wood": 1}, jit=0.004)
    b.box((0.18, 0.18, 0.08), (0, 0, 0.16), color="gunmetal")
    b.box((0.5, 0.08, 0.08), (0.22, 0, 2.3), color="dbark")
    b.beam((0.02, 0, 2.0), (0.3, 0, 2.28), 0.05, color="dbark")
    b.box((0.02, 0.02, 0.15), (0.42, 0, 2.2), color="gunmetal")
    b.cyl(0.03, 0.03, 0.04, seg=6, loc=(0.42, 0, 2.3), color="brass")
    with b.at(loc=(0.42, 0, 1.98)):
        b.box((0.2, 0.2, 0.03), (0, 0, 0.13), color="gunmetal")
        b.cyl(0.14, 0, 0.1, seg=4, loc=(0, 0, 0.19), rot=(0, 0, 45), color="gunmetal")
        b.cyl(0.03, 0.03, 0.05, seg=6, loc=(0, 0, 0.26), color="gunmetal")
        b.box((0.2, 0.2, 0.03), (0, 0, -0.13), color="gunmetal")
        b.cyl(0.0, 0.1, 0.06, seg=4, loc=(0, 0, -0.17), rot=(0, 0, 45), color="gunmetal")
        b.box((0.15, 0.15, 0.24), (0, 0, 0), color="yellow", glow=True)
        for sx in (-1, 1):
            for sy in (-1, 1):
                b.box((0.025, 0.025, 0.26), (sx * 0.09, sy * 0.09, 0), color="gunmetal")
        b.box((0.17, 0.005, 0.005), (0, 0, 0.0), color="black")
        b.box((0.005, 0.17, 0.005), (0, 0, 0.0), color="black")


@asset("scenery")
def tent(b):
    canvas = {"olive": 3, "dgrass": 1, "dbark": 0.4}
    b.box((2.5, 2.9, 0.02), (0, 0, 0.01), color="dbark")  # groundsheet
    b.prism(2.2, 2.6, 1.5, color=canvas)
    b.box((0.05, 2.8, 0.05), (0, 0, 1.5), color="wood")  # ridge pole
    b.poly([(-0.45, -1.31, 0.02), (0.45, -1.31, 0.02), (0, -1.31, 0.95)], [(0, 1, 2)], color="black")
    for sx in (-1, 1):  # tied-back door flaps
        b.poly([(sx * 0.45, -1.31, 0.02), (sx * 0.95, -1.36, 0.02), (sx * 0.5, -1.31, 0.8)], [(0, 1, 2)],
               color={"olive": 2, "dgrass": 1})
    for y in (-1.35, 1.35):
        b.box((0.05, 0.05, 1.7), (0, y, 0.8), color="wood")
    for sx in (-1, 1):
        for sy in (-1, 1):
            b.limb((sx * 1.1, sy * 1.3, 0.02), (sx * 1.55, sy * 1.7, 0.0), 0.012, 0.012, 3, "lsand")
            b.limb((sx * 1.55, sy * 1.7, 0.18), (sx * 1.55, sy * 1.7, 0.0), 0.02, 0.02, 3, "wood")
        for t in (0.33, 0.66):  # stitched seam patches
            b.box((0.5, 0.03, 0.4), (sx * 0.55, -0.0 + t, 0.5 + (1 - t) * 0.3), rot=(0, sx * 34, 0), color="dgrass")


@asset("scenery")
def skull_pile(b):
    """Grim set dressing for enemy lairs."""
    for _ in range(6):
        x, y = b.rng.uniform(-0.35, 0.35), b.rng.uniform(-0.35, 0.35)
        with b.at(loc=(x, y, 0), rot=(0, 0, b.rng.uniform(-50, 50))):
            b.ico(0.12, 1, loc=(0, 0, 0.12), scale=(0.9, 1.1, 1), color="bone")
            b.box((0.12, 0.1, 0.08), (0, -0.07, 0.05), color="bone")
            for sx in (-1, 1):
                b.box((0.045, 0.02, 0.045), (sx * 0.045, -0.125, 0.13), color="black")
    for _ in range(4):
        a = b.rng.uniform(0, 6.3)
        b.limb((0.5 * math.cos(a), 0.5 * math.sin(a), 0.03),
               (0.5 * math.cos(a) + 0.4 * math.cos(a + 1.3), 0.5 * math.sin(a) + 0.4 * math.sin(a + 1.3), 0.03),
               0.025, 0.025, 4, "bone")


# ============================== WEAPONS ====================================
FWD = (-90, 0, 0)  # rotates a primitive's +Z axis to +Y (forward)


@asset("weapons")
def weapon_knife(b):
    wrap = lambda f: "black" if f.index % 2 else "gunmetal"
    b.cyl(0.016, 0.014, 0.11, seg=8, loc=(0, 0, 0), rot=FWD, color=wrap)
    for y in (-0.035, -0.012, 0.012, 0.035):
        b.cyl(0.0185, 0.0185, 0.006, seg=8, loc=(0, y, 0), rot=FWD, color="steel")
    b.cyl(0.02, 0.016, 0.02, seg=8, loc=(0, -0.065, 0), rot=FWD, color="chrome")  # pommel
    b.box((0.066, 0.014, 0.028), (0, 0.062, 0.001), color="gunmetal")  # guard
    b.box((0.012, 0.016, 0.02), (0, 0.065, 0.02), color="gunmetal")
    b.slab([(0.075, -0.012), (0.18, -0.012), (0.258, 0.004), (0.205, 0.016), (0.075, 0.016)], 0.006,
           plane="YZ", color={"chrome": 3, "steel": 1})
    b.slab([(0.085, -0.002), (0.17, -0.002), (0.2, 0.004), (0.085, 0.006)], 0.0085, plane="YZ", color="steel")  # fuller
    b.slab([(0.15, 0.016), (0.205, 0.016), (0.172, 0.02)], 0.002, plane="YZ", color="white")  # edge glint


@asset("weapons")
def weapon_pistol(b):
    b.box((0.032, 0.2, 0.038), (0, 0.06, 0.07), color={"gunmetal": 3, "black": 1})  # slide
    for y in (0.0, 0.015, 0.03):  # rear serrations
        b.box((0.034, 0.005, 0.03), (0, y - 0.002, 0.072), color="black")
    b.box((0.034, 0.05, 0.016), (0, 0.075, 0.082), color="black")  # ejection port
    b.box((0.03, 0.17, 0.028), (0, 0.045, 0.04), color="black")  # frame
    b.box((0.03, 0.06, 0.008), (0, 0.11, 0.021), color="steel")  # accessory rail
    b.cyl(0.009, 0.009, 0.02, seg=8, loc=(0, 0.165, 0.07), rot=FWD, color="black")
    b.cyl(0.013, 0.013, 0.012, seg=8, loc=(0, 0.158, 0.07), rot=FWD, color="steel")
    b.box((0.03, 0.05, 0.12), (0, -0.01, -0.02), rot=(-14, 0, 0), color={"dbark": 1})
    for z in (-0.045, -0.025, -0.005, 0.015):  # grip checkering
        b.box((0.032, 0.046, 0.007), (0, -0.01 + (z + 0.02) * -0.25 + 0.0, z), rot=(-14, 0, 0), color="black")
    b.box((0.032, 0.035, 0.08), (0, -0.012, -0.015), rot=(-14, 0, 0), color="black")
    b.box((0.036, 0.042, 0.012), (0, -0.034, -0.082), rot=(-14, 0, 0), color="gunmetal")  # mag baseplate
    b.box((0.006, 0.05, 0.006), (0, 0.04, 0.0), color="black")  # trigger guard bottom
    b.box((0.006, 0.006, 0.03), (0, 0.065, 0.015), color="black")
    b.box((0.006, 0.006, 0.03), (0, 0.016, 0.015), color="black")
    b.box((0.005, 0.008, 0.022), (0, 0.035, 0.018), rot=(20, 0, 0), color="steel")  # trigger
    b.box((0.006, 0.01, 0.012), (0, 0.15, 0.094), color="black")  # front sight
    b.box((0.022, 0.01, 0.012), (0, -0.033, 0.094), color="black")  # rear sight
    b.box((0.008, 0.012, 0.014), (0, -0.045, 0.082), rot=(30, 0, 0), color="steel")  # hammer
    b.box((0.004, 0.012, 0.004), (0.0, -0.034, 0.093), color="white")


@asset("weapons")
def weapon_shotgun(b):
    b.cyl(0.016, 0.016, 0.62, seg=10, loc=(0, 0.48, 0.045), rot=FWD, color="steel")
    b.cyl(0.014, 0.014, 0.5, seg=10, loc=(0, 0.42, 0.012), rot=FWD, color="gunmetal")
    b.cyl(0.0175, 0.0175, 0.012, seg=10, loc=(0, 0.72, 0.012), rot=FWD, color="steel")  # mag cap
    for y in (0.25, 0.55):
        b.cyl(0.021, 0.021, 0.02, seg=8, loc=(0, y, 0.03), rot=FWD, color="gunmetal")  # barrel bands
    b.box((0.045, 0.22, 0.07), (0, 0.07, 0.03), color="gunmetal")
    b.box((0.047, 0.07, 0.02), (0, 0.06, 0.065), color="black")  # ejection port
    b.box((0.052, 0.18, 0.042), (0, 0.38, 0.005), color={"wood": 2, "lwood": 1}, cuts=1)
    for y in (0.31, 0.34, 0.37, 0.4, 0.43):  # pump ridges
        b.box((0.056, 0.008, 0.046), (0, y, 0.005), color="dbark")
    b.box((0.04, 0.3, 0.07), (0, -0.17, 0.0), rot=(8, 0, 0), color={"wood": 3, "lwood": 1})
    b.box((0.044, 0.02, 0.085), (0, -0.32, -0.015), rot=(8, 0, 0), color="black")
    b.box((0.034, 0.055, 0.095), (0, -0.02, -0.04), rot=(-22, 0, 0), color="wood")
    b.box((0.006, 0.06, 0.006), (0, 0.04, -0.012), color="black")
    b.box((0.006, 0.006, 0.026), (0, 0.07, -0.0), color="black")  # trigger guard
    b.box((0.012, 0.012, 0.012), (0, 0.78, 0.066), color="brass")  # bead sight
    b.box((0.046, 0.06, 0.01), (0, 0.08, 0.066), color="steel")
    b.cyl(0.006, 0.006, 0.02, seg=4, loc=(0.03, 0.2, -0.02), rot=(0, 90, 0), color="brass")  # swivel
    b.box((0.02, 0.012, 0.012), (0, -0.28, -0.04), color="steel")


@asset("weapons")
def weapon_rifle(b):
    b.box((0.05, 0.3, 0.08), (0, 0.1, 0.03), color="gunmetal", cuts=1)
    b.box((0.056, 0.22, 0.06), (0, 0.36, 0.03), color={"olive": 2, "dgrass": 1}, cuts=2)
    for y in (0.3, 0.34, 0.38, 0.42):  # handguard vents
        for z in (0.015, 0.045):
            b.box((0.058, 0.014, 0.01), (0, y, z), color="black")
    b.cyl(0.011, 0.011, 0.26, seg=8, loc=(0, 0.58, 0.04), rot=FWD, color="black")
    b.cyl(0.017, 0.017, 0.06, seg=8, loc=(0, 0.72, 0.04), rot=FWD, color="steel")
    for a in (0, 90):  # flash-hider slots
        b.box((0.004, 0.04, 0.034), (0, 0.72, 0.04), rot=(a, 0, 0), color="black")
    b.cyl(0.008, 0.008, 0.3, seg=6, loc=(0, 0.36, 0.075), rot=FWD, color="steel")  # gas tube
    # curved magazine as three stepped pieces
    b.box((0.032, 0.075, 0.1), (0, 0.15, -0.045), rot=(10, 0, 0), color="black")
    b.box((0.032, 0.075, 0.08), (0, 0.17, -0.115), rot=(20, 0, 0), color="black")
    b.box((0.034, 0.08, 0.016), (0, 0.185, -0.158), rot=(28, 0, 0), color="gunmetal")
    b.box((0.034, 0.05, 0.1), (0, -0.02, -0.045), rot=(-20, 0, 0), color="black")
    b.box((0.042, 0.24, 0.07), (0, -0.17, 0.015), color={"olive": 2, "dgrass": 1})
    b.box((0.046, 0.02, 0.1), (0, -0.29, 0.0), color="black")
    b.box((0.014, 0.14, 0.03), (0, 0.1, 0.085), color="black")  # rail
    for y in (0.04, 0.08, 0.12, 0.16):
        b.box((0.016, 0.01, 0.008), (0, y, 0.102), color="gunmetal")
    b.box((0.01, 0.01, 0.045), (0, 0.45, 0.075), color="black")  # front sight
    b.box((0.03, 0.005, 0.03), (0, 0.45, 0.085), color="black")
    b.box((0.006, 0.006, 0.01), (0.026, 0.06, 0.04), color="red")
    b.box((0.012, 0.03, 0.012), (0.03, 0.1, 0.045), color="steel")  # charging handle
    b.box((0.006, 0.05, 0.006), (0, 0.04, -0.01), color="black")


@asset("weapons")
def weapon_rocket_launcher(b):
    b.cyl(0.07, 0.07, 1.0, seg=12, loc=(0, 0.2, 0.08), rot=FWD, color={"olive": 3, "dgrass": 1})
    b.cyl(0.086, 0.086, 0.1, seg=12, loc=(0, 0.66, 0.08), rot=FWD, color="gunmetal")
    b.cyl(0.095, 0.07, 0.12, seg=12, loc=(0, -0.33, 0.08), rot=FWD, color="gunmetal")
    for y in (-0.15, 0.05, 0.45):
        b.cyl(0.0745, 0.0745, 0.02, seg=12, loc=(0, y, 0.08), rot=FWD, color="steel")
    b.cyl(0.075, 0.075, 0.04, seg=12, loc=(0, 0.2, 0.08), rot=FWD, color="yellow")
    b.cyl(0.055, 0, 0.15, seg=8, loc=(0, 0.775, 0.08), rot=FWD, color="red")
    b.cyl(0.058, 0.058, 0.02, seg=8, loc=(0, 0.69, 0.08), rot=FWD, color="steel")
    b.box((0.035, 0.05, 0.11), (0, 0.0, -0.03), rot=(-18, 0, 0), color="black")
    b.box((0.035, 0.05, 0.1), (0, 0.32, -0.02), color="black")
    b.box((0.006, 0.07, 0.006), (0, 0.025, -0.0), color="black")
    b.box((0.03, 0.12, 0.06), (-0.085, 0.18, 0.15), color="gunmetal")
    b.box((0.026, 0.01, 0.045), (-0.085, 0.245, 0.15), color="cyan", glow=True)
    b.box((0.09, 0.2, 0.03), (0, -0.12, 0.165), color="black")
    b.box((0.012, 0.012, 0.05), (0.0, 0.55, 0.16), color="black")  # front sight
    b.box((0.05, 0.03, 0.04), (0, -0.2, 0.19), color="gunmetal")  # rear sight block
    b.box((0.012, 0.04, 0.02), (0, -0.2, 0.205), color="black")
    b.box((0.13, 0.12, 0.012), (0, -0.28, -0.02), rot=(0, 0, 0), color="black")  # shoulder pad
    b.cyl(0.02, 0.02, 0.012, seg=6, loc=(0.0, 0.4, 0.152), color="orange")  # stencilled warning
    b.box((0.002, 0.14, 0.02), (0.0715, 0.0, 0.08), color="white")  # arming stripe


@asset("weapons")
def weapon_plasma_rifle(b):
    b.box((0.07, 0.42, 0.09), (0, 0.12, 0.03), color={"steel": 2, "purple": 1}, cuts=1)
    b.box((0.075, 0.2, 0.03), (0, 0.15, 0.09), color="purple")
    for y in (0.0, 0.05, 0.1, 0.15):  # heat-sink fins
        b.box((0.078, 0.012, 0.04), (0, y + 0.05, 0.105), color="gunmetal")
    b.cyl(0.02, 0.02, 0.24, seg=8, loc=(0, 0.43, 0.04), rot=FWD, color="gunmetal")
    for y in (0.36, 0.42, 0.48):
        b.cyl(0.045, 0.045, 0.022, seg=10, loc=(0, y, 0.04), rot=FWD, color="cyan", glow=True)
        b.cyl(0.049, 0.049, 0.006, seg=10, loc=(0, y + 0.014, 0.04), rot=FWD, color="steel")
    b.cyl(0.035, 0.018, 0.06, seg=8, loc=(0, 0.56, 0.04), rot=FWD, color="chrome")
    b.box((0.04, 0.09, 0.05), (0.04, 0.0, 0.03), color="cyan", glow=True)
    b.box((0.074, 0.1, 0.012), (0, 0.0, 0.0), color="gunmetal")
    for y in (0.22, 0.26, 0.3):  # side vents
        b.box((0.074, 0.012, 0.03), (0, y, 0.02), color="black")
    b.box((0.036, 0.05, 0.1), (0, -0.04, -0.05), rot=(-20, 0, 0), color="black")
    b.box((0.05, 0.18, 0.07), (0, -0.17, 0.02), rot=(5, 0, 0), color="purple")
    b.box((0.054, 0.02, 0.08), (0, -0.265, 0.02), color="gunmetal")
    b.box((0.012, 0.1, 0.02), (0, 0.1, 0.11), color="black")
    b.box((0.006, 0.03, 0.006), (0, 0.24, 0.07), color="cyan", glow=True)
    b.box((0.006, 0.006, 0.026), (0, 0.04, -0.01), color="black")


@asset("weapons")
def weapon_grenade(b):
    body = lambda f: {"olive": 3, "dgrass": 1} if (f.index % 3) else "dgrass"
    b.lathe([(0, 0), (0.025, 0.005), (0.033, 0.015), (0.034, 0.03), (0.032, 0.045), (0.025, 0.06), (0.016, 0.068),
             (0, 0.072)], seg=10, color=body)
    for z in (0.02, 0.037):  # segment grooves
        b.cyl(0.0345, 0.0345, 0.004, seg=10, loc=(0, 0, z), color="black")
    b.cyl(0.012, 0.012, 0.025, seg=8, loc=(0, 0, 0.078), color="gunmetal")
    b.cyl(0.016, 0.016, 0.006, seg=8, loc=(0, 0, 0.068), color="steel")
    b.box((0.012, 0.008, 0.06), (0.025, 0, 0.06), rot=(0, 20, 0), color="steel")  # spoon
    b.box((0.012, 0.008, 0.016), (0.034, 0, 0.034), rot=(0, 20, 0), color="steel")
    b.ring(0.012, 0.004, 8, loc=(-0.018, 0, 0.084), rot=(90, 0, 0), color="chrome")
    b.box((0.004, 0.004, 0.02), (0.0, 0.0, 0.092), color="chrome")  # pin


# ============================== PICKUPS ====================================
@asset("pickups")
def pickup_health_vial(b):
    b.lathe([(0.0, 0.0), (0.08, 0.0), (0.11, 0.05), (0.115, 0.12), (0.11, 0.2), (0.07, 0.24), (0.05, 0.25)], seg=10,
            color="red", glow=True)
    b.ico(0.05, 1, loc=(-0.05, -0.08, 0.17), scale=(0.5, 0.5, 1.4), color="white", glow=True)  # glass glint
    b.lathe([(0.05, 0.25), (0.052, 0.27), (0.045, 0.31)], seg=8, color="chrome")
    b.lathe([(0.056, 0.31), (0.056, 0.34), (0.05, 0.37)], seg=8, color={"lwood": 2, "wood": 1})
    b.cyl(0.12, 0.12, 0.02, seg=10, loc=(0, 0, 0.012), color="steel")


@asset("pickups")
def pickup_medkit(b):
    b.box((0.5, 0.3, 0.26), (0, 0, 0.13), color="white", cuts=1)
    b.box((0.3, 0.08, 0.012), (0, 0, 0.266), color="red")
    b.box((0.08, 0.24, 0.012), (0, 0, 0.266), color="red")
    b.box((0.2, 0.012, 0.06), (0, -0.155, 0.13), color="red")
    b.box((0.06, 0.012, 0.18), (0, -0.155, 0.13), color="red")
    for x in (-0.07, 0.07):
        b.box((0.025, 0.04, 0.06), (x, 0, 0.29), color="gunmetal")
    b.box((0.17, 0.04, 0.025), (0, 0, 0.32), color="gunmetal")
    for x in (-0.2, 0.2):
        b.box((0.05, 0.02, 0.04), (x, -0.155, 0.22), color="steel")


@asset("pickups")
def pickup_armor(b):
    b.box((0.5, 0.2, 0.56), (0, 0, 0.3), color={"olive": 2, "dgrass": 1}, cuts=1)
    for x in (-0.11, 0.11):
        b.box((0.19, 0.03, 0.24), (x, -0.11, 0.42), color="steel")
        b.box((0.1, 0.22, 0.06), (x * 1.6, 0, 0.6), color="olive")
    b.box((0.42, 0.03, 0.14), (0, -0.11, 0.15), color="steel")
    b.box((0.52, 0.22, 0.05), (0, 0, 0.08), color="black")
    b.box((0.18, 0.02, 0.06), (0, -0.13, 0.25), color="cyan", glow=True)


@asset("pickups")
def pickup_armor_shard(b):
    b.slab([(-0.15, 0.35), (0.15, 0.35), (0.15, 0.15), (0, 0), (-0.15, 0.15)], 0.05, loc=(0, 0, 0.1),
           color={"steel": 2, "chrome": 1})
    b.slab([(-0.08, 0.3), (0.08, 0.3), (0.08, 0.18), (0, 0.09), (-0.08, 0.18)], 0.06, loc=(0, 0, 0.1),
           color="cyan", glow=True)
    for x in (-0.12, 0.12):
        b.box((0.025, 0.06, 0.025), (x, 0, 0.42), color="gunmetal")  # rivets


@asset("pickups")
def pickup_ammo_bullets(b):
    b.box((0.32, 0.2, 0.15), (0, 0, 0.075), color={"olive": 3, "dgrass": 1})
    b.box((0.33, 0.012, 0.04), (0, -0.1, 0.09), color="yellow")
    for i in range(5):
        x = -0.12 + i * 0.06
        b.lathe([(0.014, 0), (0.014, 0.05), (0.012, 0.065), (0, 0.085)], seg=6, loc=(x, 0.03, 0.15),
                color=lambda f: "brass" if f.calc_center_median().z < 0.2 else "orange")


@asset("pickups")
def pickup_ammo_shells(b):
    b.box((0.3, 0.2, 0.1), (0, 0, 0.05), color={"dirt": 2, "dsoil": 1})
    for i in range(6):
        y = -0.075 + i * 0.03
        b.cyl(0.013, 0.013, 0.06, seg=6, loc=(-0.02, y, 0.115), rot=(0, 90, 0), color="red")
        b.cyl(0.0135, 0.0135, 0.025, seg=6, loc=(0.0225, y, 0.115), rot=(0, 90, 0), color="brass")


@asset("pickups")
def pickup_ammo_rockets(b):
    b.box((0.7, 0.3, 0.18), (0, 0, 0.09), color={"olive": 3, "dgrass": 1}, cuts=1)
    b.box((0.71, 0.02, 0.04), (0, -0.15, 0.1), color="yellow")
    for y in (-0.07, 0.07):
        b.cyl(0.05, 0.05, 0.45, seg=8, loc=(-0.05, y, 0.23), rot=(0, 90, 0), color="gunmetal")
        b.cyl(0.05, 0, 0.12, seg=8, loc=(0.235, y, 0.23), rot=(0, 90, 0), color="red")
        b.cyl(0.06, 0.06, 0.05, seg=4, loc=(-0.28, y, 0.23), rot=(0, 90, 0), color="steel")


@asset("pickups")
def pickup_ammo_cells(b):
    b.box((0.22, 0.22, 0.32), (0, 0, 0.16), color="gunmetal")
    b.box((0.16, 0.23, 0.2), (0, 0, 0.16), color="cyan", glow=True)
    for z in (0.02, 0.3):
        b.box((0.24, 0.24, 0.04), (0, 0, z), color="steel")
    for x in (-0.05, 0.05):
        b.cyl(0.02, 0.02, 0.04, seg=6, loc=(x, 0, 0.34), color="brass" if x < 0 else "chrome")


def key(b, color):
    b.ring(0.08, 0.03, 10, width=0.03, loc=(0, 0, 0.34), rot=(90, 0, 0), color=color, glow=True)
    b.box((0.03, 0.03, 0.24), (0, 0, 0.15), color=color, glow=True)
    b.box((0.06, 0.03, 0.03), (0.045, 0, 0.05), color=color, glow=True)
    b.box((0.045, 0.03, 0.03), (0.037, 0, 0.11), color=color, glow=True)
    b.box((0.03, 0.03, 0.025), (0.03, 0, 0.17), color=color, glow=True)
    b.box((0.04, 0.035, 0.04), (0, 0, 0.34), color="gunmetal")
    b.box((0.06, 0.04, 0.012), (0, 0, 0.03), color="brass")
    b.box((0.04, 0.04, 0.012), (0, 0, 0.24), color="brass")


@asset("pickups")
def pickup_key_red(b):
    key(b, "red")


@asset("pickups")
def pickup_key_yellow(b):
    key(b, "yellow")


@asset("pickups")
def pickup_key_cyan(b):
    key(b, "cyan")


@asset("pickups")
def powerup_quad_damage(b):
    b.ico(0.22, 1, loc=(0, 0, 0.35), color="purple", glow=True)
    b.ring(0.32, 0.03, 10, loc=(0, 0, 0.35), rot=(70, 0, 20), color="chrome")
    b.ring(0.32, 0.03, 10, loc=(0, 0, 0.35), rot=(70, 0, 110), color="chrome")


@asset("pickups")
def powerup_speed(b):
    b.slab([(-0.02, 0.62), (0.12, 0.62), (0.03, 0.36), (0.12, 0.36), (-0.06, 0.02), (0.0, 0.28),
            (-0.1, 0.28)], 0.06, loc=(0.0, 0, 0.08), color="yellow", glow=True)


@asset("pickups")
def powerup_invulnerability(b):
    b.sphere(0.2, 8, 6, loc=(0, 0, 0.35), color="cyan", glow=True)
    for rot in ((0, 0, 0), (90, 0, 0), (90, 0, 90)):
        b.ring(0.27, 0.025, 10, loc=(0, 0, 0.35), rot=rot, color="brass")


@asset("pickups")
def powerup_mega_health(b):
    b.box((0.42, 0.14, 0.14), (0, 0, 0.35), color="red", glow=True)
    b.box((0.14, 0.14, 0.42), (0, 0, 0.35), color="red", glow=True)
    b.box((0.14, 0.42, 0.14), (0, 0, 0.35), color="red", glow=True)
    b.ring(0.3, 0.025, 10, loc=(0, 0, 0.35), rot=(90, 0, 45), color="white")


@asset("pickups")
def pickup_gem(b):
    b.lathe([(0, 0), (0.07, 0.07), (0.13, 0.16), (0.12, 0.2), (0.1, 0.24), (0.05, 0.27), (0, 0.28)], seg=8,
            loc=(0, 0, 0.12), color=lambda f: {"toxic": 3, "lgrass": 1}, glow=True)
    b.lathe([(0.0, 0.0), (0.07, 0.0), (0.0, 0.045)], seg=8, loc=(0, 0, 0.395), color="white", glow=True)  # table facet


# ============================== ENEMIES ====================================
@asset("enemies")
def enemy_grunt(b):
    """Helmeted soldier in a plate carrier and face mask, ~1.85 m, rifle at the ready."""
    cloth = {"olive": 4, "dgrass": 1}
    pad = "dgrass"
    # --- legs: tapered thighs and shins, knee pads, laced boots
    for s in (-1, 1):
        hip, knee, ank = (s * 0.1, 0.0, 0.93), (s * 0.105, -0.05, 0.5), (s * 0.1, 0.03, 0.13)
        b.limb(hip, knee, 0.102, 0.072, 8, cloth)
        b.sphere(0.104, 10, 7, loc=hip, color=cloth)
        b.sphere(0.074, 8, 6, loc=knee, color=cloth)
        b.limb(knee, ank, 0.07, 0.055, 8, cloth)
        b.sphere(0.085, 10, 7, loc=(s * 0.105, -0.105, 0.5), scale=(1.0, 0.55, 1.15), color=pad)  # knee pad
        b.box((0.11, 0.03, 0.03), (s * 0.105, -0.118, 0.585), color="black")  # pad strap
        b.box((0.07, 0.1, 0.13), (s * 0.19, -0.01, 0.7), color="olive", jit=0.004)  # cargo pocket
        b.box((0.075, 0.105, 0.025), (s * 0.19, -0.01, 0.775), color="dgrass")  # pocket flap
        b.cyl(0.07, 0.066, 0.2, seg=8, loc=(s * 0.1, 0.03, 0.2), color="black")  # boot shaft
        b.cyl(0.074, 0.074, 0.03, seg=8, loc=(s * 0.1, 0.03, 0.3), color="gunmetal")  # boot cuff
        b.sphere(0.07, 10, 7, loc=(s * 0.1, -0.06, 0.06), scale=(1.0, 1.9, 0.78), color="black")  # foot
        b.sphere(0.052, 8, 6, loc=(s * 0.1, -0.15, 0.055), scale=(1.05, 1.0, 0.8), color="dbark")  # toe cap
        b.box((0.14, 0.31, 0.025), (s * 0.1, -0.055, 0.0125), color="gunmetal")  # sole
        b.box((0.13, 0.07, 0.035), (s * 0.1, 0.09, 0.0175), color="gunmetal")  # heel
        for z in (0.12, 0.17, 0.22):
            b.box((0.1, 0.02, 0.014), (s * 0.1, -0.03, z), color="steel")  # lace rungs
    # --- belt, hips, holster
    b.sphere(0.19, 12, 8, loc=(0, 0.01, 0.99), scale=(1.0, 0.68, 0.6), color=cloth)
    b.cyl(0.18, 0.18, 0.075, seg=14, loc=(0, 0.01, 1.0), scale=(1.0, 0.68, 1.0), color="black")
    b.box((0.07, 0.025, 0.055), (0, -0.125, 1.0), color="brass")
    for x in (-0.12, 0.12):
        b.box((0.07, 0.06, 0.085), (x, -0.115, 0.99), color="dbark")  # belt pouches
    b.box((0.06, 0.1, 0.19), (0.22, -0.02, 0.8), color="black")  # holster on the right thigh
    b.box((0.04, 0.07, 0.07), (0.22, 0.01, 0.92), color="gunmetal")
    # --- torso: waist, chest, plate carrier
    b.limb((0, 0.01, 1.0), (0, 0.0, 1.22), 0.17, 0.2, 10, "olive")
    b.sphere(0.215, 14, 10, loc=(0, 0.0, 1.36), scale=(1.0, 0.68, 1.12), color="olive")
    b.sphere(0.235, 14, 10, loc=(0, -0.012, 1.37), scale=(1.0, 0.7, 1.0), color={"dgrass": 3, "gunmetal": 1})  # vest
    b.box((0.2, 0.04, 0.17), (0, -0.155, 1.45), color="stone")  # front plate
    b.box((0.15, 0.012, 0.03), (0, -0.178, 1.51), color="gunmetal")
    for x in (-0.1, 0.0, 0.1):
        b.box((0.085, 0.055, 0.11), (x, -0.155, 1.19), color="olive")  # magazine pouches
        b.box((0.085, 0.014, 0.03), (x, -0.185, 1.235), color="dgrass")
        b.box((0.04, 0.03, 0.05), (x, -0.172, 1.18), color="black")  # mag tops
    b.cyl(0.026, 0.026, 0.085, seg=6, loc=(-0.17, -0.13, 1.34), color="olive")  # grenades on the vest
    b.cyl(0.026, 0.026, 0.085, seg=6, loc=(-0.17, -0.13, 1.25), color="olive")
    b.box((0.06, 0.02, 0.04), (0.14, -0.185, 1.52), color="red")  # patch
    b.box((0.09, 0.04, 0.06), (-0.12, -0.17, 1.55), color="gunmetal")  # radio clip
    for s in (-1, 1):
        b.box((0.07, 0.19, 0.04), (s * 0.12, -0.0, 1.575), rot=(0, 0, s * 8), color="dgrass")  # shoulder straps
    # --- backpack with bedroll and antenna
    b.box((0.3, 0.17, 0.36), (0, 0.19, 1.34), color="dbark", cuts=0)
    b.box((0.26, 0.05, 0.2), (0, 0.285, 1.32), color="olive")
    b.cyl(0.07, 0.07, 0.34, seg=10, loc=(0, 0.2, 1.56), rot=(0, 90, 0), color="lgrass")  # bedroll
    for x in (-0.12, 0.12):
        b.box((0.025, 0.03, 0.08), (x, 0.2, 1.56), color="dbark")
        b.box((0.07, 0.07, 0.14), (x * 1.5, 0.19, 1.28), color="olive")  # side pouches
    b.limb((0.12, 0.26, 1.5), (0.15, 0.29, 1.9), 0.011, 0.005, 5, "black")  # antenna
    # --- neck and head
    b.limb((0, 0, 1.55), (0, -0.01, 1.62), 0.055, 0.05, 8, "flesh")
    b.cyl(0.07, 0.075, 0.07, seg=10, loc=(0, 0, 1.57), color="olive")  # neck gaiter
    b.sphere(0.105, 14, 10, loc=(0, 0.0, 1.69), scale=(0.95, 1.08, 1.12), color="flesh")
    b.sphere(0.082, 12, 8, loc=(0, -0.045, 1.635), scale=(1.0, 0.95, 0.85), color="flesh")  # jaw
    for s in (-1, 1):
        b.sphere(0.03, 8, 6, loc=(s * 0.108, 0.01, 1.68), scale=(0.45, 0.8, 1.0), color="flesh")  # ears
    # tactical visor with a red lens, and a respirator
    b.sphere(0.112, 14, 8, loc=(0, -0.01, 1.7), scale=(1.0, 1.02, 0.28), color="black")
    b.box((0.17, 0.02, 0.032), (0, -0.115, 1.7), color="red", glow=True)
    b.box((0.2, 0.012, 0.012), (0, -0.115, 1.72), color="gunmetal")
    b.sphere(0.075, 12, 8, loc=(0, -0.06, 1.628), scale=(1.1, 0.9, 0.8), color="gunmetal")  # mask
    for s in (-1, 1):
        b.cyl(0.027, 0.027, 0.04, seg=8, loc=(s * 0.06, -0.12, 1.62), rot=FWD, color="steel")  # filters
        b.cyl(0.02, 0.02, 0.02, seg=8, loc=(s * 0.06, -0.145, 1.62), rot=FWD, color="black")
    b.box((0.045, 0.03, 0.04), (0, -0.125, 1.65), color="black")
    # --- helmet: dome, rim, rails, NVG mount, cover net and strap
    b.lathe([(0.145, 0), (0.15, 0.04), (0.14, 0.1), (0.1, 0.155), (0.045, 0.185), (0, 0.195)], seg=14,
            loc=(0, 0.008, 1.7), scale=(1.0, 1.12, 1.0), color={"olive": 3, "dgrass": 1})
    b.lathe([(0.158, 0), (0.158, 0.028), (0.146, 0.034)], seg=14, loc=(0, 0.008, 1.7), scale=(1.0, 1.15, 1.0), color="dbark")
    b.box((0.06, 0.04, 0.04), (0, -0.16, 1.84), color="gunmetal")  # NVG mount
    for s in (-1, 1):
        b.box((0.02, 0.1, 0.03), (s * 0.15, 0.0, 1.74), color="gunmetal")  # side rails
        b.limb((s * 0.115, -0.04, 1.69), (s * 0.085, -0.06, 1.6), 0.011, 0.011, 5, "dbark")  # chin strap
    b.box((0.12, 0.07, 0.07), (0, 0.17, 1.74), color="dbark")  # counterweight pouch
    for k in range(4):
        b.box((0.012, 0.012, 0.012), (-0.06 + k * 0.04, -0.06 - (k % 2) * 0.02, 1.9 - (k % 2) * 0.006), color="lgrass")
    # --- arms: rounded sleeves, pads, gloved hands on the rifle
    shoulder = {1: (0.275, 0.0, 1.5), -1: (-0.275, 0.0, 1.5)}
    elbow = {1: (0.31, -0.04, 1.25), -1: (-0.27, -0.15, 1.26)}
    hand = {1: (0.03, -0.2, 1.1), -1: (0.0, -0.43, 1.145)}
    for s in (-1, 1):
        sh, el, hd = shoulder[s], elbow[s], hand[s]
        b.sphere(0.085, 10, 8, loc=sh, color="olive")
        b.sphere(0.095, 12, 8, loc=(sh[0] + s * 0.02, sh[1], sh[2] + 0.03), scale=(1.0, 1.0, 0.7), color=pad)  # epaulette
        b.limb(sh, el, 0.075, 0.06, 8, "olive")
        b.sphere(0.055, 8, 6, loc=el, color="olive")
        b.sphere(0.06, 10, 7, loc=(el[0] + s * 0.01, el[1] + 0.02, el[2] - 0.01), scale=(0.8, 0.9, 1.0), color=pad)  # elbow pad
        b.limb(el, hd, 0.06, 0.046, 8, "olive")
        b.cyl(0.046, 0.046, 0.05, seg=8, loc=(el[0] * 0.2 + hd[0] * 0.8, el[1] * 0.2 + hd[1] * 0.8, el[2] * 0.2 + hd[2] * 0.8),
              rot=(0, 0, 0), color="black")
        b.sphere(0.047, 10, 8, loc=hd, scale=(1.0, 1.15, 0.9), color="black")  # glove
        b.box((0.05, 0.03, 0.025), (hd[0], hd[1] - 0.045, hd[2] - 0.005), color="black")
    # --- rifle: receiver, stock, handguard, optic, magazine, suppressor, sling
    b.box((0.055, 0.34, 0.085), (0.0, -0.27, 1.16), color="gunmetal")
    b.box((0.05, 0.2, 0.06), (0.0, -0.06, 1.1), color="black")  # stock
    b.box((0.05, 0.04, 0.13), (0.0, 0.05, 1.1), color="black")  # buttpad
    b.box((0.045, 0.3, 0.06), (0.0, -0.58, 1.15), color="steel")  # handguard
    b.cyl(0.012, 0.012, 0.18, seg=8, loc=(0, -0.76, 1.15), rot=FWD, color="black")  # barrel
    b.cyl(0.021, 0.021, 0.16, seg=10, loc=(0, -0.9, 1.15), rot=FWD, color="gunmetal")  # suppressor
    b.box((0.04, 0.075, 0.13), (0.0, -0.22, 1.07), rot=(18, 0, 0), color="black")  # pistol grip
    b.box((0.04, 0.07, 0.15), (0.0, -0.4, 1.05), rot=(-12, 0, 0), color="black")  # magazine
    b.box((0.03, 0.2, 0.025), (0.0, -0.27, 1.222), color="gunmetal")  # top rail
    b.cyl(0.026, 0.026, 0.11, seg=10, loc=(0, -0.3, 1.27), rot=FWD, color="black")  # optic
    b.cyl(0.02, 0.02, 0.005, seg=10, loc=(0, -0.357, 1.27), rot=FWD, color="cyan", glow=True)
    b.limb((0.03, 0.04, 1.2), (0.12, -0.08, 1.4), 0.011, 0.011, 4, "dbark")  # sling
    b.limb((0.12, -0.08, 1.4), (0.18, -0.12, 1.55), 0.011, 0.011, 4, "dbark")


@asset("enemies")
def enemy_demon(b):
    """Hulking horned brute on hooved, digitigrade legs, ~2.3 m, with glowing cracks."""
    skin = {"red": 5, "roof": 1}
    dark = {"roof": 3, "red": 1}
    for s in (-1, 1):
        # digitigrade leg: thigh forward-down, shin back-down to the hock, then the foot
        hip, knee, hock, ball = (s * 0.2, 0.08, 1.08), (s * 0.24, -0.16, 0.68), (s * 0.21, 0.1, 0.42), (s * 0.21, -0.14, 0.07)
        b.limb(hip, knee, 0.19, 0.14, 10, skin)
        b.sphere(0.17, 12, 9, loc=hip, color=skin, jit=0.008)
        b.sphere(0.14, 10, 8, loc=knee, color=dark, jit=0.01)
        b.limb(knee, hock, 0.13, 0.085, 10, skin)
        b.sphere(0.075, 10, 8, loc=hock, color=skin)
        b.limb((s * 0.21, 0.1, 0.55), (s * 0.21, 0.19, 0.5), 0.03, 0.0, 5, "bone")  # hock spur
        b.limb(hock, ball, 0.062, 0.055, 8, skin)
        b.sphere(0.085, 10, 8, loc=(ball[0], ball[1], ball[2] + 0.02), scale=(1.2, 1.5, 0.7), color="black")  # foot pad
        for k in (-1, 0, 1):  # cloven toes ending in claws
            tx = s * 0.21 + k * 0.065
            b.limb((tx, -0.12, 0.065), (tx + k * 0.012, -0.24, 0.035), 0.04, 0.03, 6, "black")
            b.limb((tx + k * 0.012, -0.24, 0.04), (tx + k * 0.016, -0.32, 0.015), 0.028, 0.0, 5, "bone")
    # pelvis, belly, hunched chest and shoulders
    b.sphere(0.3, 14, 10, loc=(0, 0.06, 1.1), scale=(1.0, 0.8, 0.62), color=skin, jit=0.01)
    b.sphere(0.3, 14, 10, loc=(0, 0.0, 1.32), scale=(0.98, 0.78, 0.9), color=skin, jit=0.012)
    for z in (1.2, 1.32, 1.44):  # ab ridges
        for s in (-1, 1):
            b.sphere(0.07, 8, 6, loc=(s * 0.075, -0.215, z), scale=(1.15, 0.5, 0.75), color=dark)
    b.sphere(0.42, 16, 12, loc=(0, -0.03, 1.66), scale=(1.12, 0.7, 0.8), color=skin, jit=0.012)
    for s in (-1, 1):
        b.sphere(0.17, 12, 9, loc=(s * 0.2, -0.2, 1.7), scale=(1.1, 0.62, 0.82), color=dark, jit=0.008)  # pecs
        b.sphere(0.19, 12, 9, loc=(s * 0.52, 0.0, 1.82), scale=(1.0, 1.0, 0.9), color=skin, jit=0.01)  # delt
        b.sphere(0.1, 8, 6, loc=(s * 0.17, 0.13, 2.0), scale=(1.3, 1.0, 0.7), color=dark)  # traps
        b.limb((s * 0.5, 0.0, 1.86), (s * 0.62, 0.02, 2.0), 0.045, 0.0, 6, "bone")  # shoulder spikes
        b.limb((s * 0.42, 0.06, 1.95), (s * 0.5, 0.1, 2.12), 0.035, 0.0, 6, "bone")
    b.sphere(0.2, 12, 9, loc=(0, 0.12, 1.95), scale=(1.2, 1.0, 0.8), color=skin)  # hump
    for z in (1.4, 1.6, 1.78, 1.92):  # spine spikes
        b.limb((0, 0.26 - (z - 1.4) * 0.15, z), (0, 0.42 - (z - 1.4) * 0.15, z + 0.1), 0.045, 0.0, 6, "bone")
    # glowing cracks and an ember in the belly
    for s in (-1, 1):
        b.slab([(-0.03, 0.14), (0.035, 0.02), (-0.015, -0.12), (0.01, 0.0)], 0.012, loc=(s * 0.12, -0.265, 1.7),
               rot=(0, 0, 0), color="orange", glow=True)
        b.slab([(-0.02, 0.1), (0.03, 0.0), (-0.01, -0.1)], 0.012, loc=(s * 0.36, -0.16, 1.5), rot=(0, 0, s * 35),
               color="orange", glow=True)
    b.sphere(0.05, 8, 6, loc=(0, -0.235, 1.28), scale=(1.0, 0.4, 1.3), color="orange", glow=True)
    # belt with a skull buckle, tattered cloth front and back
    b.cyl(0.3, 0.3, 0.09, seg=16, loc=(0, 0.05, 1.12), scale=(1.0, 0.8, 1.0), color="dbark")
    b.sphere(0.055, 8, 6, loc=(0, -0.2, 1.12), scale=(1.0, 0.5, 1.0), color="bone")
    b.box((0.03, 0.02, 0.02), (-0.02, -0.235, 1.12), color="black")
    b.box((0.03, 0.02, 0.02), (0.02, -0.235, 1.12), color="black")
    for x, h in ((-0.2, 0.26), (-0.07, 0.34), (0.07, 0.3), (0.2, 0.24)):
        b.box((0.11, 0.025, h), (x, -0.2, 1.07 - h / 2), rot=(6, 0, x * 20), color="dbark", jit=0.008)
    b.box((0.4, 0.03, 0.32), (0, 0.3, 0.98), rot=(-8, 0, 0), color="dbark", jit=0.01)
    # arms: huge biceps, forearms with bracers, clawed hands
    for s in (-1, 1):
        sh, el, wr = (s * 0.56, 0.0, 1.78), (s * 0.66, -0.07, 1.3), (s * 0.58, -0.3, 0.9)
        b.limb(sh, el, 0.17, 0.125, 10, skin)
        b.sphere(0.13, 10, 8, loc=(s * 0.6, -0.03, 1.55), scale=(1.0, 1.0, 1.1), color=skin)  # bicep
        b.sphere(0.115, 10, 8, loc=el, color=dark)
        b.limb((s * 0.69, -0.04, 1.34), (s * 0.78, 0.0, 1.38), 0.035, 0.0, 6, "bone")  # elbow spike
        b.limb(el, wr, 0.135, 0.085, 10, skin)
        b.limb((s * 0.64, -0.12, 1.2), (s * 0.61, -0.21, 1.05), 0.14, 0.11, 10, "gunmetal")  # bracer
        b.sphere(0.105, 10, 8, loc=wr, scale=(1.0, 1.0, 1.2), color=skin)  # palm
        for k in (-1.5, -0.5, 0.5, 1.5):  # clawed fingers
            fx = wr[0] + k * 0.045
            b.limb((fx, wr[1] - 0.03, wr[2] - 0.08), (fx + s * 0.005, wr[1] - 0.1, wr[2] - 0.2), 0.03, 0.022, 6, skin)
            b.limb((fx + s * 0.005, wr[1] - 0.1, wr[2] - 0.2), (fx + s * 0.01, wr[1] - 0.15, wr[2] - 0.3), 0.022, 0.0, 5, "bone")
        b.limb((wr[0] - s * 0.1, wr[1] - 0.02, wr[2] - 0.04), (wr[0] - s * 0.15, wr[1] - 0.12, wr[2] - 0.16), 0.03, 0.0, 5, "bone")
    # head: heavy skull, brow, glowing eyes, snout, underbite with tusks and teeth, horns
    b.limb((0, 0.0, 1.9), (0, -0.1, 2.0), 0.16, 0.13, 10, skin)  # neck
    b.sphere(0.22, 14, 10, loc=(0, -0.14, 2.06), scale=(0.95, 1.0, 0.92), color=skin, jit=0.008)
    b.sphere(0.12, 10, 8, loc=(0, -0.3, 2.0), scale=(1.0, 1.15, 0.7), color=skin)  # snout
    b.box((0.36, 0.1, 0.07), (0, -0.27, 2.14), rot=(-10, 0, 0), color=dark)  # brow ridge
    for s in (-1, 1):
        b.sphere(0.04, 8, 6, loc=(s * 0.09, -0.3, 2.1), scale=(1.1, 0.5, 0.7), color="yellow", glow=True)  # eyes
        b.sphere(0.02, 6, 5, loc=(s * 0.09, -0.325, 2.1), scale=(0.5, 0.3, 1.2), color="black")  # slit pupil
        b.sphere(0.04, 8, 6, loc=(s * 0.19, -0.12, 2.0), scale=(0.7, 1.0, 1.0), color=dark)  # cheek
        b.sphere(0.018, 6, 5, loc=(s * 0.04, -0.42, 2.03), color="black")  # nostril
        b.limb((s * 0.21, -0.12, 2.1), (s * 0.34, -0.08, 2.0), 0.03, 0.0, 5, "bone")  # cheek spikes (wide)
        b.limb((s * 0.2, -0.02, 2.14), (s * 0.34, 0.12, 2.18), 0.05, 0.0, 6, dark)  # pointed ears
        for r_, p in ((0.055, ((0.12, -0.05, 2.22), (0.24, 0.0, 2.34), (0.32, 0.1, 2.4), (0.32, 0.22, 2.46))),):
            b.tube([(s * q[0], q[1], q[2]) for q in p], [0.06, 0.045, 0.03, 0.0], seg=6, color="bone")
        b.limb((s * 0.075, -0.4, 1.9), (s * 0.095, -0.44, 2.05), 0.03, 0.0, 6, "bone")  # lower tusks
    b.sphere(0.13, 10, 8, loc=(0, -0.28, 1.88), scale=(1.0, 1.1, 0.5), color=skin)  # lower jaw
    b.sphere(0.06, 8, 6, loc=(0, -0.3, 1.94), scale=(1.5, 1.4, 0.45), color="orange", glow=True)  # glowing maw
    for x in (-0.07, -0.035, 0.0, 0.035, 0.07):
        b.limb((x, -0.37, 1.97), (x, -0.375, 1.91), 0.012, 0.0, 4, "bone")  # upper teeth
        b.limb((x, -0.37, 1.93), (x, -0.375, 1.99), 0.012, 0.0, 4, "bone")
    # tail with a bony spade
    b.tube([(0, 0.2, 1.0), (0, 0.42, 0.8), (0, 0.66, 0.58), (0, 0.88, 0.5), (0, 1.0, 0.56)],
           [0.095, 0.075, 0.055, 0.04, 0.03], seg=6, color=skin)
    b.sphere(0.04, 8, 6, loc=(0, 1.0, 0.56), color=skin)
    b.slab([(0.0, -0.02), (0.11, 0.07), (0.0, 0.24), (-0.11, 0.07)], 0.035, plane="YZ", loc=(0, 1.06, 0.6), rot=(90, 0, 90),
           color="bone")


@asset("enemies")
def enemy_slime(b):
    v = b.ico(0.6, 2, loc=(0, 0, 0.42), scale=(1, 1, 0.72), color="toxic", jit=0.04, floor=0.02)
    b.paint(v, lambda f: {"lgrass": 1, "toxic": 1} if f.normal.z < 0.2 else {"toxic": 3, "lgrass": 1})
    # translucent-looking inner organs and glints
    b.ico(0.26, 1, loc=(0.1, 0.12, 0.38), color={"olive": 2, "grass": 1}, jit=0.02)
    b.ico(0.12, 1, loc=(0.05, 0.1, 0.4), color="yellow", glow=True)
    b.ico(0.08, 1, loc=(-0.25, 0.2, 0.3), color="lgrass")
    for s in (-1, 1):
        b.ico(0.12, 1, loc=(s * 0.18, -0.46, 0.56), color="white")
        b.ico(0.05, 1, loc=(s * 0.18, -0.55, 0.55), scale=(1, 0.6, 1.1), color="black")
        b.box((0.016, 0.01, 0.016), (s * 0.15, -0.575, 0.585), color="white")
        b.box((0.16, 0.03, 0.03), (s * 0.18, -0.51, 0.69), rot=(0, 0, s * -12), color="dgrass")  # brows
    b.box((0.26, 0.04, 0.06), (0, -0.56, 0.32), color="dgrass")
    for x in (-0.09, 0.0, 0.09):
        b.box((0.02, 0.03, 0.03), (x, -0.585, 0.335), color="white")
    for loc in ((0.5, 0.3, 0.1), (-0.55, 0.0, 0.08), (0.2, 0.55, 0.06), (-0.3, -0.5, 0.05)):
        b.ico(0.1, 1, loc=loc, scale=(1, 1, 0.6), color="toxic")
    for loc, r in (((0.3, -0.3, 0.7), 0.05), ((-0.35, 0.1, 0.75), 0.04), ((0.45, 0.1, 0.5), 0.035)):  # bubbles
        b.ico(r, 1, loc=loc, color="lgrass")
    for x, y in ((0.38, -0.3), (-0.4, -0.25), (0.0, 0.52)):  # drips down the sides
        b.tube([(x, y, 0.35), (x * 1.06, y * 1.06, 0.18), (x * 1.08, y * 1.08, 0.04)], [0.05, 0.04, 0.0], seg=4,
               color="toxic")
    for ang in (30, 80):  # a glossy highlight
        b.box((0.1, 0.03, 0.02), (0.1 + ang * 0.003, -0.2, 0.7 - ang * 0.0005), rot=(-60, 0, ang), color="white")


@asset("enemies")
def enemy_spider(b):
    """Giant spider, ~2.2 m leg span."""
    b.ico(0.45, 1, loc=(0, 0.35, 0.6), scale=(0.95, 1.2, 0.75), color={"black": 2, "dbark": 1}, jit=0.03)
    b.box((0.16, 0.04, 0.2), (0, 0.55, 0.92), rot=(-35, 0, 0), color="red")
    b.ico(0.28, 1, loc=(0, -0.2, 0.55), scale=(1, 1.1, 0.8), color={"dbark": 2, "black": 1})
    for x, z in ((-0.08, 0.65), (0.08, 0.65), (-0.14, 0.6), (0.14, 0.6)):
        b.box((0.05, 0.03, 0.05), (x, -0.48, z), color="red", glow=True)
    for s in (-1, 1):
        b.limb((s * 0.06, -0.48, 0.47), (s * 0.04, -0.55, 0.32), 0.03, 0, 4, "bone")
    # Eight rigged legs. Each is one tube from hip to toe skinned to two bones,
    # leg_<side>_<k>_0 (hip to knee) and leg_<side>_<k>_1 (knee to toe), side l (-X) or
    # r (+X) and k = 0 at the front, both chained to the "body" bone, which everything
    # else follows. The game plants the toes on the ground and bends the knees to reach
    # them as it walks (see scripts/enemies/spider.gd).
    b.bone("body", (0, 0, 0.55), (0, 0, 0.85))
    for s, side in ((-1, "l"), (1, "r")):
        for k, y in enumerate((-0.3, -0.12, 0.06, 0.24)):
            spread = (y - 0.0) * 1.8
            p0 = Vector((s * 0.2, y, 0.55))
            p1 = Vector((s * 0.75, y + spread * 0.5, 0.95))
            p2 = Vector((s * 1.15, y + spread, 0.0))
            hip, shin = f"leg_{side}_{k}_0", f"leg_{side}_{k}_1"
            b.bone(hip, p0, p1, "body")
            b.bone(shin, p1, p2, hip)
            pts = [p0, p0.lerp(p1, 0.5), p1, p1.lerp(p2, 0.5), p2]
            rings = b.tube(pts, [0.05, 0.045, 0.04, 0.026, 0.0], seg=4, color={"black": 2, "dbark": 1})
            for ring, w in zip(rings, ({hip: 1.0}, {hip: 1.0}, {hip: 0.5, shin: 0.5}, {shin: 1.0}, {shin: 1.0})):
                b.weigh(ring, w)


TENTACLE_BONES = 4


@asset("enemies")
def enemy_floating_eye(b):
    """Hovering eyeball; origin at its body's center (offset it above ground in game)."""
    b.sphere(0.4, 10, 8, color={"bone": 3, "flesh": 1})
    b.cyl(0.21, 0.19, 0.06, seg=10, loc=(0, -0.385, 0), rot=(90, 0, 0), color="red")
    b.cyl(0.09, 0.09, 0.03, seg=8, loc=(0, -0.42, 0), rot=(90, 0, 0), color="black")
    b.box((0.04, 0.01, 0.04), (0.04, -0.44, 0.04), color="white", glow=True)
    for a in range(4):
        with b.at(rot=(0, 90 * a + 45, 0)):
            b.box((0.05, 0.3, 0.2), (0.45, 0.1, 0), color="gunmetal")
    b.cyl(0.42, 0.42, 0.05, seg=10, loc=(0, 0, 0), rot=(0, 0, 0), color="purple")
    # Five rigged tentacles hanging below and sweeping back. Each is one smooth tube
    # skinned to a chain of TENTACLE_BONES bones (tentacle_<k>_0 at the root to
    # tentacle_<k>_3 at the tip), all parented to the "body" bone, so the game can
    # sway, curl and trail them.
    b.bone("body", (0, 0, 0), (0, 0, 0.3))
    for k in range(5):
        a = 2 * math.pi * k / 5
        x, y = 0.18 * math.cos(a), 0.18 * math.sin(a) + 0.05
        p0, p1, p2 = Vector((x, y, -0.32)), Vector((x * 1.4, y * 1.4 + 0.1, -0.65)), Vector((x * 1.1, y * 1.1 + 0.25, -0.95))

        def at(t):
            return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2
        n = TENTACLE_BONES
        for j in range(n):
            b.bone(f"tentacle_{k}_{j}", at(j / n), at((j + 1) / n), "body" if j == 0 else f"tentacle_{k}_{j - 1}")
        ts = [i / (2 * n) for i in range(2 * n + 1)]   # a ring at every joint and mid-bone, then the tip
        rings = b.tube([at(t) for t in ts], [0.045 - 0.033 * t if t < 1 else 0 for t in ts], seg=5, color="purple")
        for i, ring in enumerate(rings):
            j, joint = min(i // 2, n - 1), i % 2 == 0 and 0 < i < 2 * n
            # Joint rings bend half with each neighbouring bone; the rest follow their own bone.
            b.weigh(ring, {f"tentacle_{k}_{j - 1}": 0.5, f"tentacle_{k}_{j}": 0.5} if joint else {f"tentacle_{k}_{j}": 1.0})


# How far the arcane eye's lids are turned open at rest (degrees); the game turns them
# back by this much to shut them (scripts/enemies/arcane_eye.gd, LID_OPEN).
LID_OPEN = 50


@asset("enemies")
def enemy_arcane_eye(b):
    """An ornate floating eye; origin at the eyeball's center, looking -Y (offset it above
    the ground in game). A pale, veined eyeball with a glowing violet iris and a black slit
    pupil, set in a thorny brass frame with crescent horns, a crowned gem on top and violet
    gems round the rim. Chains hang from the frame ending in violet crystals, and tattered
    violet cloth hangs at each side.

    Rigged so every hanging can swing and bend: body (the eye and frame) carries each
    chain as pendant_<k>_0 > pendant_<k>_1 > pendant_<k>_2 (top to bottom, the crystal on
    the last; k = 0 to 4 from left to right), and each cloth strip as
    cloth_<side>_<k>_0 > _1 > _2 (top to bottom; side l at -X and r at +X as seen from the
    front, k = 0 to 4 from the inside out). The links of a chain each follow one bone; the
    cloth bends smoothly between its bones. Its eyelids, lid_upper and lid_lower, are
    hinged at the eye's center about X; at rest they're open (folded back above and below
    the iris), and turning them shut by LID_OPEN degrees each (upper down, lower up)
    closes them across the middle of the eye."""
    brass = {"brass": 3, "olive": 1}
    tarnish = {"olive": 2, "brass": 1, "dbark": 1}
    R = 0.38           # eyeball radius
    RING = 0.45        # frame radius, in the XZ plane

    def on_ring(deg, r=RING, y=0.0):
        a = math.radians(deg)
        return Vector((math.cos(a) * r, y, math.sin(a) * r))

    # Pendants: (frame angle in degrees, chain length, crystal size), left to right.
    pendants = [(186, 0.34, 0.8), (238, 0.26, 0.75), (270, 0.36, 1.25), (302, 0.26, 0.75), (354, 0.34, 0.8)]
    tops = []
    for deg, length, _ in pendants:
        top = on_ring(deg, RING + 0.05, 0.0)
        if deg in (186, 354):
            top = Vector((top.x * 1.22, 0.0, -0.06))  # hung from the side horns' roots
        tops.append(top)

    # Cloth strips per side, inside out: (x, y, top, length, width). Laid out here, with
    # their own random numbers, so the bones can be made before the geometry.
    crng = random.Random(77)
    strips = {}
    for side, s in (("l", -1), ("r", 1)):
        strips[side] = [(s * (0.4 + k * 0.055 + crng.uniform(-0.01, 0.01)), 0.08 + k * 0.004, -0.08 - k * 0.03,
                         crng.uniform(0.45, 0.78), crng.uniform(0.05, 0.07)) for k in range(5)]
    SEGS = 3  # bones per chain and per strip

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("body", (0, 0, 0), (0, 0, 0.3))
    b.bone("lid_upper", (0, 0, 0), (0, -0.25, 0.0), "body")
    b.bone("lid_lower", (0, 0, 0), (0, -0.25, 0.0), "body")
    for k, ((deg, length, size), top) in enumerate(zip(pendants, tops)):
        tip = top + Vector((0, 0, -length - 0.02))
        for j in range(SEGS):
            b.bone(f"pendant_{k}_{j}", top.lerp(tip, j / SEGS), top.lerp(tip, (j + 1) / SEGS),
                   "body" if j == 0 else f"pendant_{k}_{j - 1}")
    for side in strips:
        for k, (x, y, top_z, length, width) in enumerate(strips[side]):
            for j in range(SEGS):
                b.bone(f"cloth_{side}_{k}_{j}", (x, y, top_z - length * j / SEGS), (x, y, top_z - length * (j + 1) / SEGS),
                       "body" if j == 0 else f"cloth_{side}_{k}_{j - 1}")

    def gem(loc, size, rot=(0, 0, 0), stretch=1.6):
        """A violet crystal: a six-sided bipyramid along Z, glowing."""
        return b.lathe([(0.0, -size * stretch), (size, 0.0), (0.0, size * stretch)], seg=6,
                       loc=loc, rot=rot, color="purple", glow=True)

    def thorn(p, d, length, width, color=tarnish):
        p, d = Vector(p), Vector(d).normalized()
        return b.limb(p, p + d * length, width, 0, 4, color)

    # The eyeball, pale with a flush of pink, and red veins creeping in from the back.
    b.sphere(R, 14, 10, color={"bone": 4, "flesh": 1, "white": 1})
    for k in range(9):
        a = 2 * math.pi * k / 9 + b.rng.uniform(-0.2, 0.2)
        pts = []
        for j in range(5):
            polar = math.radians(78 - j * 9)  # from the side of the eye in toward the iris
            twist = a + b.rng.uniform(-0.12, 0.12) * j
            d = Vector((math.sin(polar) * math.cos(twist), -math.cos(polar), math.sin(polar) * math.sin(twist)))
            pts.append(d * (R + 0.003))
        b.tube(pts, [0.008, 0.007, 0.006, 0.004, 0.0], seg=3, color="red")

    # The iris: a glowing violet dome on the front of the eye with a dark rim, a black
    # slit pupil and a white glint.
    Rf = R + 0.004
    iris = math.radians(39)
    with b.at(rot=(90, 0, 0)):  # lathe's +Z now points out of the eye's front (-Y)
        b.lathe([(math.sin(iris + 0.05) * Rf, math.cos(iris + 0.05) * Rf), (math.sin(iris) * Rf, math.cos(iris) * Rf)],
                seg=16, color="black")
        b.lathe([(math.sin(iris) * Rf, math.cos(iris) * Rf), (math.sin(iris * 0.66) * (Rf + 0.004), math.cos(iris * 0.66) * (Rf + 0.004)),
                 (math.sin(iris * 0.33) * (Rf + 0.006), math.cos(iris * 0.33) * (Rf + 0.006)), (0.0, Rf + 0.007)],
                seg=16, color="purple", glow=True)
    front = lambda x, z, lift: -(math.sqrt(max(Rf * Rf - x * x - z * z, 0.0)) + lift)
    slit = [(0, front(0, 0.16, 0.022), 0.16), (-0.04, front(0.04, 0, 0.022), 0), (0, front(0, -0.16, 0.022), -0.16),
            (0.04, front(0.04, 0, 0.022), 0), (0, front(0, 0, 0.026), 0)]
    b.poly(slit, [(0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)], color="black")
    b.ico(0.028, 1, loc=(0.085, front(0.085, 0.1, 0.012), 0.1), scale=(1, 0.4, 1), color="white", glow=True)

    # Eyelids: a curved shell above and below, hugging the eyeball just clear of the iris
    # and pupil, fleshy with a dark red rim along the edge. Each is modeled closed (its
    # edge across the middle of the eye) and then turned open about X, so the rest pose
    # is open; the game turns them back by LID_OPEN to blink.
    def eyelid(upper):
        r_out, r_in = R + 0.058, R + 0.042
        sign = 1 if upper else -1
        span = math.radians(84)
        alphas = [-span + 2 * span * i / 10 for i in range(11)]
        # Reaching 50 degrees up (or down) the eye: shut, that covers the iris (39 degrees)
        # and pupil; open, they tuck in at the top and bottom, under the cage, instead of
        # wrapping over the back.
        betas = [math.radians(sign * d) for d in (0, 10, 20, 30, 40, 50)]

        def pt(r, a, be):
            return (r * math.cos(be) * math.sin(a), -r * math.cos(be) * math.cos(a), r * math.sin(be))
        na, nb = len(alphas), len(betas)
        coords = [pt(r_out, a, be) for be in betas for a in alphas] + [pt(r_in, a, be) for be in betas for a in alphas]
        o = lambda j, i: j * na + i
        n = lambda j, i: na * nb + j * na + i
        faces = []
        for j in range(nb - 1):
            for i in range(na - 1):
                faces.append((o(j, i), o(j, i + 1), o(j + 1, i + 1), o(j + 1, i)))
                faces.append((n(j, i), n(j + 1, i), n(j + 1, i + 1), n(j, i + 1)))
        for i in range(na - 1):  # the edge across the eye, and the far edge
            faces.append((o(0, i), n(0, i), n(0, i + 1), o(0, i + 1)))
            faces.append((o(nb - 1, i), o(nb - 1, i + 1), n(nb - 1, i + 1), n(nb - 1, i)))
        for j in range(nb - 1):  # the two ends
            faces.append((o(j, 0), o(j + 1, 0), n(j + 1, 0), n(j, 0)))
            faces.append((o(j, na - 1), n(j, na - 1), n(j + 1, na - 1), o(j + 1, na - 1)))
        with b.at(rot=(-sign * LID_OPEN, 0, 0)):
            verts = list(b.poly(coords, faces, color={"flesh": 3, "bone": 1}))
            rim = [Vector(pt(r_out - 0.004, a, betas[0] + sign * 0.03)) for a in alphas]
            for ring in b.tube(rim, [0.012] * (len(rim) - 1) + [0.0], seg=4, color="roof"):
                verts += ring
        b.weigh([v for v in verts if v.is_valid], {"lid_upper" if upper else "lid_lower": 1.0})

    eyelid(True)
    eyelid(False)

    # The frame: a heavy brass rim round the eye, a thinner band tilted behind it, and
    # thorns all round.
    b.ring(RING, 0.075, seg=16, width=0.06, rot=(90, 0, 0), color=brass)
    b.ring(RING - 0.05, 0.035, seg=16, width=0.07, loc=(0, -0.04, 0), rot=(90, 0, 0), color=tarnish)
    b.ring(RING + 0.03, 0.035, seg=16, width=0.04, loc=(0, 0.07, 0), rot=(104, 0, 0), color=tarnish)
    for deg in range(0, 360, 24):
        if 60 < deg < 120 or deg in (264, 288):  # the crown, and the center pendant's hook
            continue
        out = on_ring(deg, 1.0)
        thorn(on_ring(deg, RING + 0.03), out + Vector((0, -0.35, 0)) + Vector((0, 0, 0.25)) * (1 if out.z > -0.3 else -0.2),
              b.rng.uniform(0.07, 0.13), 0.022)

    # Crescent horns sweeping up and in from the upper corners, and smaller horns at the
    # sides, each with a barb.
    for s in (-1, 1):
        b.tube([(s * 0.3, 0.02, 0.34), (s * 0.46, 0.03, 0.52), (s * 0.47, 0.04, 0.72), (s * 0.36, 0.05, 0.86), (s * 0.24, 0.05, 0.9)],
               [0.055, 0.045, 0.032, 0.018, 0.0], seg=5, color=brass)
        thorn((s * 0.46, 0.03, 0.55), (-s * 0.6, -0.2, 0.5), 0.1, 0.02, brass)
        b.tube([(s * 0.47, 0.0, 0.02), (s * 0.6, 0.0, 0.12), (s * 0.66, 0.01, 0.3), (s * 0.62, 0.02, 0.42)],
               [0.045, 0.034, 0.018, 0.0], seg=5, color=brass)
        thorn((s * 0.6, 0.0, 0.14), (s, -0.1, -0.5), 0.09, 0.02, brass)

    # The crown: a pointed brass shield above the eye holding a large gem, flanked by spikes.
    b.cyl(0.12, 0.0, 0.42, seg=4, loc=(0, 0.0, 0.66), rot=(0, 0, 45), scale=(1.0, 0.45, 1.0), color=brass)
    b.cyl(0.13, 0.08, 0.08, seg=6, loc=(0, 0.0, 0.47), color=tarnish)
    gem((0, -0.07, 0.6), 0.055, rot=(0, 0, 0), stretch=1.5)
    for s in (-1, 1):
        thorn((s * 0.1, 0.0, 0.5), (s * 0.7, -0.1, 1.0), 0.16, 0.025, brass)

    # Gems set into the rim at the sides and the bottom.
    for deg in (160, 20, 214, 326):
        p = on_ring(deg, RING, -0.05)
        gem(p, 0.04, rot=(0, -deg + 90, 0), stretch=1.3)

    # The back: a brass cage over the eyeball. A strap runs from the crown over the back to
    # the bottom of the rim and another across from side to side, both studded with thorns,
    # and where they cross sits a medallion of rings and spikes round a violet gem. Two
    # violet sashes are draped across the back from the upper corners.
    CAGE = R + 0.075  # clear of the eyelids folded back above and below

    def arc(a, m, c, n, r):
        """Points on a sphere of radius r, curving from direction a through m to c."""
        a, m, c = Vector(a).normalized(), Vector(m).normalized(), Vector(c).normalized()
        return [(a.lerp(m, t).lerp(m.lerp(c, t), t)).normalized() * r for t in (i / n for i in range(n + 1))]

    for path in (arc((0, 0.12, 1), (0, 1, 0), (0, 0.12, -1), 12, CAGE),
                 arc((-1, 0.12, 0), (0, 1, 0), (1, 0.12, 0), 12, CAGE)):
        b.tube(path, [0.03] * len(path), seg=4, color=brass)
        for i in range(1, len(path) - 1, 2):
            p = path[i]
            side = (path[i + 1] - path[i - 1]).cross(p).normalized()
            for s in (-1, 1):
                if abs(p.y) < CAGE * 0.9 or i % 4 == 1:  # leave the medallion clear
                    thorn(p + side * s * 0.02, side * s + p.normalized() * 0.6, 0.06, 0.016)
    with b.at(loc=(0, CAGE + 0.01, 0), rot=(90, 0, 0)):  # the medallion faces out of the back (+Y)
        b.cyl(0.15, 0.13, 0.03, seg=12, color=tarnish)
        b.ring(0.13, 0.03, seg=12, width=0.03, loc=(0, 0, -0.02), color=brass)
        b.ring(0.085, 0.025, seg=10, width=0.03, loc=(0, 0, -0.035), color=brass)
        for k in range(8):
            a = 2 * math.pi * (k + 0.5) / 8
            d = Vector((math.cos(a), math.sin(a), 0))
            thorn(d * 0.14 + Vector((0, 0, -0.02)), d + Vector((0, 0, -0.25)), 0.07, 0.018, brass)
    gem((0, CAGE + 0.055, 0), 0.045, rot=(90, 0, 0), stretch=1.3)
    for s in (-1, 1):
        sash = arc((s * 0.8, 0.25, 0.6), (s * 0.35, 1, 0.1), (s * 0.05, 0.4, -0.95), 10, CAGE - 0.012)
        for p0, p1 in zip(sash, sash[1:]):
            out = p0.normalized()
            along = (p1 - p0).normalized()
            side = along.cross(out).normalized() * 0.04
            q = [p0 - side, p0 + side, p1 + side, p1 - side]
            coords = [v + out * 0.008 for v in q] + [v - out * 0.004 for v in q]
            b.poly(coords, [(0, 1, 2, 3), (7, 6, 5, 4), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)],
                   color={"purple": 4, "black": 1})

    # Chains: links hanging from the frame, each ending in a brass cap and a crystal.
    for k, ((deg, length, size), top) in enumerate(zip(pendants, tops)):
        hook = b.cyl(0.03, 0.03, 0.035, seg=6, loc=top, rot=(0, 90, 0), color=tarnish)
        b.weigh([v for v in hook if v.is_valid], {"body": 1.0})
        n = max(3, round(length / 0.055))
        for j in range(n):
            z = top.z - 0.03 - j * (length / n)
            link = b.box((0.024, 0.01, 0.05), (top.x, top.y, z), rot=(0, 0, 90 * (j % 2)), color=brass)
            seg = min(int((top.z - z) / (length + 0.02) * SEGS), SEGS - 1)  # each link rides one bone
            b.weigh([v for v in link if v.is_valid], {f"pendant_{k}_{seg}": 1.0})
        tip = Vector((top.x, top.y, top.z - length - 0.02))
        verts = list(b.cyl(0.04 * size, 0.012, 0.05 * size, seg=6, loc=tip + Vector((0, 0, 0.01)), rot=(180, 0, 0), color=brass))
        verts += gem(tip + Vector((0, 0, -0.07 * size)), 0.045 * size, rot=(0, 0, 30 * k), stretch=1.6)
        b.weigh([v for v in verts if v.is_valid], {f"pendant_{k}_{SEGS - 1}": 1.0})

    # Tattered cloth at each side: strips of violet hanging from behind the frame, of
    # uneven lengths, ragged along their edges and torn at the ends. Each is a thin slab
    # whose outline has a vertex every row, so it bends along its three bones, blending
    # smoothly from one to the next.
    for side in strips:
        for k, (x, y, top_z, length, width) in enumerate(strips[side]):
            rows = 6
            left, right = [], []
            for r in range(rows + 1):
                z = top_z - length * r / rows
                left.append((x - width / 2 + (crng.uniform(-0.012, 0.012) if r else 0.0), z))
                right.append((x + width / 2 + (crng.uniform(-0.012, 0.012) if r else 0.0), z))
            # A torn end: a jagged point or two below the last row.
            bottom = [(x + width * 0.2, top_z - length - crng.uniform(0.02, 0.07)),
                      (x - width * 0.25, top_z - length - crng.uniform(0.0, 0.05))]
            with b.at(loc=(0, y, 0)):
                strip = b.slab(left + bottom[::-1] + right[::-1], 0.01, plane="XZ", color={"purple": 6, "black": 1})
            for v in strip:
                if not v.is_valid:
                    continue
                # u runs 0 to 3 down the strip; each bone weighs most at its middle.
                u = min(max((top_z - v.co.z) / length * SEGS, 0.0), SEGS)
                w = {j: max(0.0, 1.0 - abs(u - (j + 0.5))) for j in range(SEGS)}
                if u < 0.5:
                    w = {0: 1.0}
                elif u > SEGS - 0.5:
                    w = {SEGS - 1: 1.0}
                total = sum(w.values())
                b.weigh([v], {f"cloth_{side}_{k}_{j}": wj / total for j, wj in w.items() if wj > 0})


@asset("enemies")
def enemy_golem(b):
    """Moss-covered rock golem, ~2.6 m."""
    def rock(r, loc, scale=(1, 1, 1), subdiv=1):
        v = b.ico(r, subdiv, loc=loc, scale=scale, rot=(b.rng.uniform(0, 90), 0, b.rng.uniform(0, 90)),
                  color="stone", jit=r * 0.12)
        b.paint(v, lambda f: {"olive": 2, "grass": 1} if f.normal.z > 0.55 else stone_color(f))
    rock(0.75, (0, 0.05, 1.6), (1.25, 0.9, 1.0), 2)
    rock(0.45, (0, 0.05, 0.95), (1.1, 0.9, 0.8))
    rock(0.32, (0, -0.12, 2.3), (1.1, 1.1, 0.9))
    rock(0.3, (0, 0.5, 1.8), (1.2, 0.9, 1.0))  # hunched back
    for s in (-1, 1):
        rock(0.32, (s * 0.25, 0.0, 0.32), (1, 1.2, 1))
        rock(0.2, (s * 0.25, -0.2, 0.1), (1.2, 1, 0.7))  # toes
        rock(0.45, (s * 0.88, 0.05, 1.95))
        rock(0.2, (s * 1.0, 0.0, 2.3), (1, 1, 1.4))  # shoulder spike
        rock(0.38, (s * 1.0, -0.05, 1.4))
        rock(0.44, (s * 1.02, -0.12, 0.88))
        rock(0.2, (s * 1.0, -0.3, 0.6), (1, 1, 0.8))  # knuckles
        rock(0.2, (s * 1.12, -0.28, 0.55), (1, 1, 0.8))
        b.box((0.09, 0.03, 0.05), (s * 0.1, -0.45, 2.33), color="cyan", glow=True)
        b.slab([(0, 0.18), (0.05, 0.0), (0, -0.18), (-0.05, 0.0)], 0.04, loc=(s * 0.55, -0.55, 1.15), rot=(0, 0, s * 15),
               color="cyan", glow=True)
    b.slab([(-0.08, 0.3), (0.06, 0.12), (-0.03, 0.0), (0.08, -0.25), (-0.06, -0.05), (0.02, 0.1)], 0.08,
           loc=(0, -0.62, 1.65), color="cyan", glow=True)
    for loc in ((0.3, -0.55, 1.4), (-0.35, -0.55, 1.9), (0.1, -0.5, 1.1)):  # crystal shards
        b.cyl(0.07, 0, 0.3, seg=4, loc=loc, rot=(-70, 0, b.rng.uniform(0, 90)), color="cyan", glow=True)
    for loc in ((0.5, -0.1, 2.15), (-0.4, 0.2, 2.2), (0.0, 0.1, 2.35)):  # moss tufts / grass
        for k in range(3):
            b.limb((loc[0] + k * 0.03, loc[1], loc[2]), (loc[0] + k * 0.05 - 0.04, loc[1], loc[2] + 0.22), 0.03, 0.0, 3, "lgrass")


@asset("enemies")
def enemy_wolf(b):
    """Feral grey wolf, faces -Y."""
    fur = lambda f: {"stone": 3, "dstone": 2, "lstone": 1} if f.normal.z < 0.5 else {"stone": 2, "lstone": 3, "dstone": 1}
    belly = {"lstone": 3, "stone": 1}
    # body: chest, ribs, waist and haunches as overlapping lumps
    b.ico(0.3, 1, loc=(0, -0.3, 0.84), scale=(1.1, 1.2, 1.05), color=fur, jit=0.025)  # chest
    b.ico(0.27, 1, loc=(0, 0.08, 0.8), scale=(1.05, 1.5, 0.95), color=fur, jit=0.025)  # ribs
    b.ico(0.27, 1, loc=(0, 0.45, 0.78), scale=(1.1, 1.15, 1.0), color=fur, jit=0.025)  # haunch
    b.box((0.3, 0.7, 0.14), (0, 0.0, 0.62), color=belly)
    for y in (-0.5, -0.38, -0.26, -0.14, 0.0, 0.14):  # spiky back ridge
        b.cyl(0.05, 0, 0.12, seg=4, loc=(0, y, 1.02 + (0.06 if y < -0.2 else 0.0)), color="dstone")
    for s in (-1, 1):  # mane ruff
        for k, z in enumerate((0.98, 0.9, 0.82)):
            b.cyl(0.055, 0, 0.18, seg=4, loc=(s * 0.12, -0.5 - k * 0.04, z), rot=(0, s * 20, 0), color="lstone")
    # neck and head
    b.beam((0, -0.4, 0.9), (0, -0.62, 1.0), 0.3, 0.3, color=fur)
    b.box((0.3, 0.34, 0.28), (0, -0.7, 1.0), color=fur, jit=0.01)
    b.box((0.17, 0.3, 0.13), (0, -0.92, 0.94), color="lstone")  # muzzle
    b.box((0.15, 0.2, 0.04), (0, -0.92, 0.855), color="black")
    b.box((0.07, 0.04, 0.05), (0, -1.07, 0.97), color="black")  # nose
    for x in (-0.055, 0.055):
        b.cyl(0.014, 0, 0.05, seg=3, loc=(x, -1.0, 0.875), rot=(180, 0, 0), color="bone")  # fangs
    for s in (-1, 1):
        b.cyl(0.07, 0, 0.18, seg=4, loc=(s * 0.11, -0.62, 1.22), rot=(0, s * 14, 0), color="dstone")  # ears
        b.cyl(0.04, 0, 0.12, seg=4, loc=(s * 0.11, -0.625, 1.2), rot=(0, s * 14, 0), color="flesh")
        b.box((0.06, 0.04, 0.035), (s * 0.085, -0.86, 1.04), color="yellow", glow=True)
        b.box((0.07, 0.03, 0.02), (s * 0.085, -0.86, 1.075), rot=(0, 0, s * -15), color="black")  # angry brow
        # legs: shoulder, forearm, paw (front); thigh, hock, paw (back, bent)
        b.limb((s * 0.15, -0.38, 0.72), (s * 0.15, -0.4, 0.34), 0.085, 0.055, 6, fur)
        b.limb((s * 0.15, -0.4, 0.34), (s * 0.15, -0.44, 0.05), 0.05, 0.045, 6, fur)
        b.box((0.1, 0.16, 0.06), (s * 0.15, -0.5, 0.03), color="dstone")
        for k in (-1, 0, 1):
            b.cyl(0.01, 0, 0.04, seg=3, loc=(s * 0.15 + k * 0.03, -0.585, 0.025), rot=(90, 0, 0), color="bone")
        b.limb((s * 0.15, 0.45, 0.78), (s * 0.17, 0.52, 0.42), 0.11, 0.07, 6, fur)
        b.limb((s * 0.17, 0.52, 0.42), (s * 0.15, 0.4, 0.14), 0.06, 0.045, 6, fur)
        b.limb((s * 0.15, 0.4, 0.14), (s * 0.15, 0.36, 0.04), 0.045, 0.04, 5, fur)
        b.box((0.1, 0.16, 0.06), (s * 0.15, 0.3, 0.03), color="dstone")
    b.tube([(0, 0.62, 0.86), (0, 0.85, 0.82), (0, 1.0, 0.62), (0, 1.06, 0.4)], [0.07, 0.085, 0.07, 0.0], seg=5,
           color=fur)
    b.cyl(0.04, 0, 0.14, seg=4, loc=(0, 0.95, 0.76), color="lstone")


@asset("enemies")
def enemy_shadow_cat(b):
    """Black shadow cat, faces -Y, ~1.4 m tall to its ear tips: a chibi creature with an
    oversized head, huge fennec ears, glowing red crescent eyes that drip, spiky fur
    tufts on its head, cheeks and chest, and a bushy tail curling up over its back.
    It's caught mid-stride, its right forepaw lifted.

    Rigged for animation (rest pose as modeled). Sides are the cat's own: l is +X, r is -X.
      hips (root, at the rump) > chest > neck > head > ear_<side>_0 > ear_<side>_1
      chest > leg_f<side>_0 (shoulder to elbow) > leg_f<side>_1 (to wrist) > paw_f<side>
      hips > leg_b<side>_0 (hip to knee) > leg_b<side>_1 (to hock) > leg_b<side>_2 (to ankle) > paw_b<side>
      hips > tail_0 (root) > ... > tail_5 (tip)
    Everything on the head (eyes, tufts) follows `head`; the chest ruff follows `chest`.
    Joints are skinned half to each neighbouring bone so they bend smoothly."""
    fur = {"black": 3, "gunmetal": 2}
    dark = {"black": 3, "gunmetal": 1}
    inner = {"dsoil": 3, "roof": 1}
    hc, hr = Vector((0, -0.36, 0.8)), Vector((0.29, 0.26, 0.26))

    def on_head(u, depth=1.0):
        """Point on the head's surface in direction u from its center."""
        u = Vector(u).normalized()
        return hc + Vector((u.x * hr.x, u.y * hr.y, u.z * hr.z)) * depth

    def face(x, z, proud=0.012):
        """Point on the front of the head at (x, z), standing `proud` off it."""
        k = 1 - (x / hr.x) ** 2 - ((z - hc.z) / hr.z) ** 2
        return Vector((x, hc.y - hr.y * math.sqrt(max(k, 0.0)) - proud, z))

    # Layout shared by the skeleton and the mesh.
    ears = {side: (on_head((s * 0.6, 0.15, 0.75), 0.85), (-14, s * 42, 0)) for side, s in (("l", 1), ("r", -1))}
    front_legs = {"l": [(0.1, -0.27, 0.44), (0.11, -0.3, 0.26), (0.11, -0.32, 0.08)],
                  "r": [(-0.1, -0.27, 0.44), (-0.12, -0.4, 0.31), (-0.11, -0.52, 0.18)]}  # lifted, same lengths
    back_legs = {}
    for side, s in (("l", 1), ("r", -1)):
        y = 0.2 if s > 0 else 0.24
        back_legs[side] = [(s * 0.11, y, 0.48), (s * 0.13, y + 0.06, 0.3), (s * 0.12, y + 0.09, 0.19),
                           (s * 0.11, y + 0.02, 0.08)]
    tail = [Vector(p) for p in ((0, 0.32, 0.5), (0, 0.47, 0.58), (0, 0.6, 0.8), (0, 0.58, 1.04),
                                (0, 0.42, 1.2), (0, 0.24, 1.2), (0, 0.16, 1.12))]

    def paw_toe(ankle):
        p = Vector(ankle)
        return Vector((p.x, p.y - 0.11, max(p.z - 0.04, 0.04)))

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("hips", (0, 0.3, 0.48), (0, 0.02, 0.46))
    b.bone("chest", (0, 0.02, 0.46), (0, -0.25, 0.5), "hips")
    b.bone("neck", (0, -0.25, 0.5), (0, -0.3, 0.62), "chest")
    b.bone("head", (0, -0.3, 0.62), (0, -0.36, 1.06), "neck")
    for side, (base, rot) in ears.items():
        mid, tip = M(base, rot) @ Vector((0, 0, 0.24)), M(base, rot) @ Vector((0, 0, 0.56))
        b.bone(f"ear_{side}_0", base, mid, "head")
        b.bone(f"ear_{side}_1", mid, tip, f"ear_{side}_0")
    for side, pts in front_legs.items():
        b.bone(f"leg_f{side}_0", pts[0], pts[1], "chest")
        b.bone(f"leg_f{side}_1", pts[1], pts[2], f"leg_f{side}_0")
        b.bone(f"paw_f{side}", pts[2], paw_toe(pts[2]), f"leg_f{side}_1")
    for side, pts in back_legs.items():
        b.bone(f"leg_b{side}_0", pts[0], pts[1], "hips")
        b.bone(f"leg_b{side}_1", pts[1], pts[2], f"leg_b{side}_0")
        b.bone(f"leg_b{side}_2", pts[2], pts[3], f"leg_b{side}_1")
        b.bone(f"paw_b{side}", pts[3], paw_toe(pts[3]), f"leg_b{side}_2")
    for k in range(len(tail) - 1):
        b.bone(f"tail_{k}", tail[k], tail[k + 1], "hips" if k == 0 else f"tail_{k - 1}")

    def spike(p, d, length, width, color=fur):
        """A tuft of fur: a four-sided cone from p, `length` along d."""
        p, d = Vector(p), Vector(d).normalized()
        return b.limb(p, p + d * length, width, 0, 4, color)

    def chain(rings, bones):
        """Skin a tube's rings along a bone chain: rings[i] sits at the joint between
        bones[i - 1] and bones[i], so it bends half with each (the ends follow one bone)."""
        for i, ring in enumerate(rings):
            if i == 0 or i >= len(bones):
                b.weigh(ring, {bones[min(i, len(bones)) - 1 if i else 0]: 1.0})
            else:
                b.weigh(ring, {bones[i - 1]: 0.5, bones[i]: 0.5})

    # Head: a wide ellipsoid that the eyes, ears and tufts are placed on.
    head = list(b.ico(1.0, 2, loc=hc, scale=hr, color=fur, jit=0.008))
    head += b.ico(0.08, 1, loc=(0, -0.59, 0.7), scale=(1.15, 0.8, 0.75), color={"gunmetal": 2, "black": 1})
    head += b.box((0.045, 0.02, 0.028), (0, -0.655, 0.725), color="black")

    # Crescent eyes, open toward +X like the reference, conforming to the head, each
    # dripping glowing red from its lower horn.
    for ex in (-0.125, 0.125):
        ez, rad = 0.82, 0.085
        n = 13
        pts, radii = [], []
        for i in range(n + 1):
            t = i / n
            a = math.radians(55 + 250 * t)
            pts.append(face(ex + rad * math.cos(a), ez + rad * math.sin(a)))
            radii.append(0.027 * math.sin(math.pi * t) ** 0.6 if 0 < i < n else (0.004 if i == 0 else 0.0))
        head += [v for r in b.tube(pts, radii, seg=5, color="red", glow=True) for v in r]
        for a, drop in ((255, 0.08), (290, 0.13)):
            x0 = ex + rad * math.cos(math.radians(a))
            z0 = ez + rad * math.sin(math.radians(a))
            run = [face(x0, z0 - drop * t, 0.008) for t in (0.0, 0.5, 1.0)]
            head += [v for r in b.tube(run, [0.011, 0.008, 0.0], seg=4, color="red", glow=True) for v in r]
            head += b.ico(0.016, 1, loc=run[-1] + Vector((0, 0, -0.008)), scale=(1, 1, 1.3), color="red", glow=True)

    # Huge ears, splayed out and tipped back, with a reddish inner ear and a tuft. Each
    # bends at a third of its height: below that it follows ear_0, above it blends to ear_1.
    for side, (base, rot) in ears.items():
        s = 1 if side == "l" else -1
        ear = []
        with b.at(loc=base, rot=rot):
            # A broad leaf: widest a third of the way up, flattened front to back.
            ear += b.lathe([(0.15, 0.0), (0.19, 0.16), (0.12, 0.36), (0.0, 0.54)], seg=6,
                           scale=(1, 0.32, 1), color=dark)
            ear += b.lathe([(0.1, 0.04), (0.13, 0.17), (0.08, 0.34), (0.0, 0.47)], seg=5,
                           loc=(0, -0.04, 0), scale=(1, 0.22, 1), color=inner)
            ear += spike((0, 0, 0.5), (0, 0.2, 1), 0.07, 0.025, "black")
            head += spike((s * -0.08, -0.02, 0.08), (s * -1, -0.6, 0.6), 0.13, 0.04)
        to_local = M(base, rot).inverted()
        for v in ear:
            if v.is_valid:
                w = smoothstep(0.16, 0.32, (to_local @ v.co).z)
                b.weigh([v], {f"ear_{side}_0": 1 - w, f"ear_{side}_1": w})

    # Spiky fur on the head: bangs falling over the brow, a crown and tufts at the cheeks.
    for k in range(7):
        x = -0.6 + 1.2 * k / 6
        u = Vector((x, -0.55, 0.75))
        d = Vector((x * 0.6, -0.8, -0.25 + b.rng.uniform(-0.1, 0.1)))
        head += spike(on_head(u, 0.92), d, b.rng.uniform(0.13, 0.19), 0.05)
    for k in range(6):
        a = math.radians(-60 + 120 * k / 5)
        u = Vector((math.sin(a) * 0.7, 0.25, 0.9))
        head += spike(on_head(u, 0.9), Vector((math.sin(a), 0.5, 0.9)), b.rng.uniform(0.12, 0.17), 0.05)
    for s in (-1, 1):
        for z in (-0.35, -0.6):
            head += spike(on_head((s * 0.95, -0.25, z), 0.9), (s, -0.25, z * 0.8), b.rng.uniform(0.11, 0.15), 0.045)
    b.weigh([v for v in head if v.is_valid], {"head": 1.0})

    # Neck and a lean body, deep at the chest and tucked at the waist.
    rings = b.tube([(0, -0.3, 0.6), (0, -0.27, 0.5)], [0.15, 0.16], seg=8, color=fur)
    b.weigh(rings[0], {"neck": 0.5, "head": 0.5})
    b.weigh(rings[1], {"neck": 0.5, "chest": 0.5})
    spine = [(0, -0.36, 0.46), (0, -0.3, 0.46), (0, -0.17, 0.46), (0, 0.0, 0.45), (0, 0.15, 0.46),
             (0, 0.27, 0.47), (0, 0.34, 0.48)]
    rings = b.tube(spine, [0.06, 0.14, 0.17, 0.15, 0.15, 0.14, 0.0], seg=8, color=fur)
    b.jitter([v for r in rings[1:-1] for v in r], 0.008)
    for ring, w in zip(rings, ({"chest": 1.0},) * 3 + ({"chest": 0.5, "hips": 0.5},) + ({"hips": 1.0},) * 3):
        b.weigh(ring, w)

    # A ruff of fur round the chest, spikes pointing down and out.
    ruff = []
    for k in range(9):
        a = math.radians(-165 + 150 * k / 8)
        radial = Vector((math.cos(a), math.sin(a), 0))
        p = Vector((0, -0.34, 0.54)) + radial * 0.15
        ruff += spike(p, radial * 0.7 + Vector((0, -0.25, -0.75)), b.rng.uniform(0.13, 0.18), 0.05)
    for s in (-1, 1):
        ruff += spike((s * 0.11, -0.18, 0.58), (s * 0.4, 0.6, 0.6), 0.1, 0.04)
    b.weigh([v for v in ruff if v.is_valid], {"chest": 1.0})

    # Legs: one tube from shoulder or hip to the ankle, ending in a soft round paw. The
    # tube runs on past the ankle to a point inside the paw, following the paw bone, so
    # the leg stays sunk in the paw however far the paw curls.
    def leg(pts, radii, bones, paw):
        p = Vector(pts[-1])
        center = Vector((p.x, p.y - 0.03, max(p.z - 0.04, 0.04) + 0.008))
        inside = [p.lerp(center, 0.6), center + Vector((0, -0.01, -0.025))]
        chain(b.tube(list(pts) + inside, list(radii) + [radii[-1] * 0.85, 0.0], seg=6, color=fur),
              bones + [paw])
        verts = b.ico(0.075, 1, loc=center, scale=(1, 1.3, 0.7), color=fur)
        b.weigh(verts, {paw: 1.0})

    leg(front_legs["l"], [0.09, 0.068, 0.058], ["leg_fl_0", "leg_fl_1"], "paw_fl")
    leg(front_legs["r"], [0.09, 0.068, 0.058], ["leg_fr_0", "leg_fr_1"], "paw_fr")
    for side in ("r", "l"):
        leg(back_legs[side], [0.11, 0.085, 0.06, 0.058], [f"leg_b{side}_0", f"leg_b{side}_1", f"leg_b{side}_2"],
            f"paw_b{side}")

    # The tail: a bushy plume rising from the rump and curling forward over the back,
    # bristling with tufts that sweep toward its tip, which follow the joint they grow from.
    bones = [f"tail_{k}" for k in range(len(tail) - 1)]
    radii = [0.06, 0.09, 0.14, 0.16, 0.15, 0.1, 0.0]
    rings = b.tube(tail, radii, seg=7, color=fur)
    b.jitter([v for r in rings[1:-1] for v in r], 0.02)
    chain(rings, bones)
    for i in range(1, len(tail) - 1):
        t = (tail[i + 1] - tail[i - 1]).normalized()
        side = Vector((1, 0, 0))
        up = t.cross(side).normalized()
        for k in range(6):
            a = 2 * math.pi * (k + 0.5 * (i % 2)) / 6
            radial = side * math.cos(a) + up * math.sin(a)
            tuft = spike(tail[i] + radial * radii[i] * 0.7, radial * 0.75 + t * 0.8,
                         b.rng.uniform(0.12, 0.2) * (0.6 + radii[i] * 3), 0.055)
            b.weigh([v for v in tuft if v.is_valid], {bones[i - 1]: 0.5, bones[i]: 0.5})
    tuft = spike(tail[-2], (tail[-1] - tail[-2]) + Vector((0, -0.05, -0.05)), 0.22, 0.06)
    b.weigh([v for v in tuft if v.is_valid], {bones[-1]: 1.0})


@asset("enemies")
def enemy_turret(b):
    b.lathe([(0.5, 0), (0.5, 0.06), (0.45, 0.18), (0.28, 0.28), (0.25, 0.62)], seg=10, color={"gunmetal": 3, "black": 1})
    b.cyl(0.46, 0.46, 0.06, seg=10, loc=(0, 0, 0.12), color=lambda f: "yellow" if f.index % 2 else "black")
    for k in range(8):  # anchor bolts
        a = math.radians(45 * k)
        b.cyl(0.03, 0.03, 0.04, seg=6, loc=(0.42 * math.cos(a), 0.42 * math.sin(a), 0.2), color="steel")
    b.cyl(0.3, 0.3, 0.05, seg=10, loc=(0, 0, 0.64), color="steel")  # turret ring
    for a in (60, 180, 300):  # hydraulic struts
        r = math.radians(a)
        b.cyl(0.025, 0.025, 0.3, seg=5, loc=(0.2 * math.cos(r), 0.2 * math.sin(r), 0.45), color="chrome")
    with b.at(loc=(0, 0, 0.82)):
        b.box((0.55, 0.6, 0.36), color={"steel": 2, "gunmetal": 1}, cuts=1)
        b.box((0.58, 0.5, 0.06), (0, 0.0, 0.2), color="gunmetal")  # armoured lid
        for x in (-0.2, 0.2):
            b.box((0.02, 0.5, 0.02), (x, 0.0, 0.235), color="black")
        b.box((0.3, 0.05, 0.1), (0, -0.31, 0.08), color="red", glow=True)
        b.box((0.34, 0.03, 0.14), (0, -0.305, 0.08), color="black")
        for y in (0.0, 0.1, 0.2):  # side vents
            for s in (-1, 1):
                b.box((0.01, 0.05, 0.16), (s * 0.28, y, 0.0), color="black")
        for s in (-1, 1):  # armour plates
            b.box((0.04, 0.4, 0.26), (s * 0.3, -0.02, 0.0), color="steel")
        for x in (-0.13, 0.13):
            b.cyl(0.045, 0.045, 0.55, seg=8, loc=(x, -0.5, -0.06), rot=(90, 0, 0), color="black")
            b.cyl(0.07, 0.07, 0.3, seg=8, loc=(x, -0.42, -0.06), rot=(90, 0, 0), color="gunmetal")  # barrel shroud
            for y in (-0.36, -0.44, -0.52):
                b.box((0.145, 0.015, 0.012), (x, y, 0.005), color="black")
            b.cyl(0.06, 0.06, 0.08, seg=8, loc=(x, -0.76, -0.06), rot=(90, 0, 0), color="gunmetal")
            b.cyl(0.032, 0.032, 0.03, seg=6, loc=(x, -0.81, -0.06), rot=(90, 0, 0), color="black")
        b.box((0.08, 0.22, 0.14), (0.0, 0.26, -0.14), color="dbark")  # ammo feed
        b.box((0.04, 0.04, 0.25), (0.2, 0.2, 0.3), color="gunmetal")
        b.cyl(0.1, 0.0, 0.08, seg=8, loc=(0.2, 0.2, 0.46), color="steel")  # little sensor dish
        b.cyl(0.02, 0.02, 0.02, seg=6, loc=(0.2, 0.2, 0.43), color="red", glow=True)
        b.box((0.08, 0.08, 0.06), (-0.18, -0.2, 0.22), color="gunmetal")  # camera
        b.cyl(0.026, 0.026, 0.03, seg=6, loc=(-0.18, -0.25, 0.22), rot=(90, 0, 0), color="cyan", glow=True)


# ============================== VIEWMODEL ==================================
# First-person arms. Hands wear brown leather fingerless gloves (they separate from
# the mostly black guns, and skin-toned fingers read clearly); sleeves are an olive
# field jacket.
#   * grip hands: origin at the centre of a vertical pistol-style grip (grip axis +Z,
#     barrel/forward +Y), fingers wrapping the front, thumb over the top of the far side
#   * support hand: origin at the centre of a horizontal barrel/handguard along +Y,
#     palm underneath, fingers curling up the right side, thumb along the left
#   * forearm: origin at the wrist, running along +Y toward the elbow (0.7 m)
# Each hand's wrist sits where the forearm attaches; the game positions forearms
# from that point toward a shoulder just off-screen.
GLOVE = {"dbark": 3, "wood": 1}


def grip_hand(b, s):
    """s = +1 builds the right hand, -1 its mirror image (left)."""
    b.box((0.03, 0.075, 0.095), (s * 0.03, -0.012, 0.0), color=GLOVE)            # palm / back of hand
    b.box((0.05, 0.026, 0.09), (s * 0.006, -0.04, 0.0), color=GLOVE)             # web against the backstrap
    for i, z in enumerate((0.03, 0.008, -0.014, -0.035)):
        w = 0.018 if i < 3 else 0.015                                            # little finger is thinner
        b.box((0.05, 0.02, w), (s * 0.008, 0.034, z), color="flesh")             # across the front
        b.box((0.018, 0.03, w * 0.95), (-s * 0.024, 0.02, z), color="flesh")     # curled round the far side
        b.box((0.008, 0.02, w * 0.9), (s * 0.034, 0.034, z), color=GLOVE)        # glove edge at the knuckles
    b.box((0.02, 0.052, 0.02), (-s * 0.02, 0.004, 0.047), rot=(0, 0, s * 12), color="flesh")  # thumb
    b.box((0.022, 0.03, 0.024), (-s * 0.006, -0.03, 0.044), color=GLOVE)          # thumb base
    b.box((0.058, 0.055, 0.06), (s * 0.022, -0.058, -0.036), rot=(-25, 0, 0), color=GLOVE)  # wrist


@asset("viewmodel")
def hand_right_grip(b):
    grip_hand(b, 1)


@asset("viewmodel")
def hand_left_grip(b):
    grip_hand(b, -1)


@asset("viewmodel")
def hand_left_support(b):
    b.box((0.06, 0.09, 0.022), (-0.012, 0.0, -0.042), rot=(0, -20, 0), color=GLOVE)  # palm under the barrel
    for y in (-0.03, -0.01, 0.01, 0.03):
        b.box((0.018, 0.017, 0.036), (0.036, y, -0.02), rot=(0, -12, 0), color="flesh")  # up the right side
        b.box((0.016, 0.016, 0.022), (0.03, y, 0.016), rot=(0, 30, 0), color="flesh")    # curling over the top
    b.box((0.018, 0.055, 0.018), (-0.04, 0.018, 0.0), rot=(0, 0, -8), color="flesh")    # thumb along the left
    b.box((0.03, 0.035, 0.03), (-0.04, -0.02, -0.02), color=GLOVE)                      # thumb base
    b.box((0.058, 0.06, 0.05), (-0.034, -0.062, -0.052), rot=(-15, 0, 0), color=GLOVE)  # wrist


@asset("viewmodel")
def forearm(b):
    b.lathe([(0.032, 0.0), (0.035, 0.05)], seg=6, rot=(-90, 0, 0), color="black")       # glove cuff
    b.lathe([(0.04, 0.04), (0.046, 0.3), (0.054, 0.7)], seg=6, rot=(-90, 0, 0),
            color={"olive": 3, "dgrass": 1})                                              # jacket sleeve
    b.lathe([(0.05, 0.2), (0.05, 0.26)], seg=6, rot=(-90, 0, 0), color="dgrass")          # rolled cuff band


# =============================== AMMO ======================================
# Single rounds for the HUD ammo counter, one per ammo type. Each stands upright on
# its base (origin at the bottom centre) and is real-world scale.
@asset("ammo")
def ammo_round_bullet(b):
    b.lathe([(0.0145, 0), (0.0145, 0.004), (0.012, 0.006), (0.013, 0.05)], seg=6, color="brass")  # rim + case
    b.lathe([(0.013, 0.05), (0.0115, 0.058), (0.007, 0.075), (0, 0.085)], seg=6, color="orange")  # bullet


@asset("ammo")
def ammo_round_shell(b):
    b.lathe([(0.0145, 0), (0.0145, 0.004), (0.0135, 0.005), (0.0135, 0.02)], seg=8, color="brass")  # head
    b.lathe([(0.013, 0.02), (0.013, 0.07), (0.011, 0.074), (0, 0.074)], seg=8, color="red")         # hull
    b.lathe([(0.0132, 0.03), (0.0132, 0.036)], seg=8, color="roof")                                  # crimp ring


@asset("ammo")
def ammo_round_rocket(b):
    b.lathe([(0.03, 0.03), (0.04, 0.05), (0.04, 0.3)], seg=8, color="gunmetal")      # nozzle + body
    b.lathe([(0.041, 0.24), (0.041, 0.265)], seg=8, color="yellow")                    # warning band
    b.lathe([(0.04, 0.3), (0.03, 0.36), (0.012, 0.4), (0, 0.41)], seg=8, color="red")  # warhead
    for a in (0, 90, 180, 270):
        with b.at(rot=(0, 0, a)):
            b.slab([(0.035, 0.0), (0.075, 0.0), (0.07, 0.04), (0.035, 0.1)], 0.008, plane="XZ",
                   color="steel")                                                      # tail fins


@asset("ammo")
def ammo_round_cell(b):
    b.box((0.05, 0.05, 0.016), (0, 0, 0.008), color="steel")               # base cap
    b.box((0.044, 0.044, 0.07), (0, 0, 0.051), color="gunmetal")            # casing
    b.box((0.03, 0.046, 0.05), (0, 0, 0.051), color="cyan", glow=True)      # charge window
    b.box((0.05, 0.05, 0.012), (0, 0, 0.092), color="steel")                # top cap
    b.cyl(0.008, 0.008, 0.014, seg=6, loc=(0, 0, 0.105), color="chrome")   # terminal


# ============================== PORTALS ====================================
# Kept last so adding it doesn't shift the random seeds of the assets above.
@asset("scenery")
def portal(b):
    """Stone ring gate on a low dais, facing -Y (+Z in glTF); walk through either side.
    The membrane filling the ring (center 0.885 m up, radius 1.45 m) uses the PS1_Portal
    material, so engines can swap in a shimmering see-through shader for it. The ring is
    sunk into a low dais with gently sloped sides you walk up, so the way through is a
    flat floor about 2.5 m wide; its lowest stones, buried completely, are left out."""
    cz, r = 0.16 + 1.45 / 2, 1.45
    b.cyl(2.5, 2.0, 0.16, seg=10, loc=(0, 0, 0.08), rot=(0, 0, 18), color={"stone": 3, "dstone": 1})
    for x in (-1.9, 1.9):  # buttresses bracing the ring's foot
        b.box((0.55, 0.9, 0.9), (x, 0, 0.55), color={"lstone": 2, "stone": 1}, jit=0.03)
    seg = 14
    with b.at(loc=(0, 0, cz), rot=(90, 0, 0)):
        for k in range(seg):
            a = 360 * (k + 0.5) / seg
            top = abs(a - 90) < 360 / seg
            if math.sin(math.radians(a)) < -0.85:
                continue
            with b.at(rot=(0, 0, a)):
                size = (0.5, 2 * (r + 0.25) * math.tan(math.pi / seg) * 1.04, 0.62 if top else 0.5)
                b.box(size, (r + 0.25, 0, 0), color={"lstone": 3, "stone": 1} if k % 2 else {"stone": 2, "lstone": 1},
                      jit=0.012)
                if k % 2 == 0 and not top:  # rune studs on both faces
                    for side in (-1, 1):
                        b.box((0.16, 0.12, 0.06), (r + 0.27, 0, side * 0.27), color="yellow", glow=True)
        b.box((0.7, 0.55, 0.75), (0, r + 0.32, 0), color="lstone", jit=0.02)  # keystone
        b.box((0.26, 0.2, 0.8), (0, r + 0.36, 0), color="yellow", glow=True)  # gold, pulsed in game
        # Membrane: a flat 20-gon disc of one-sided faces; the engine draws it double-sided.
        n = 20
        coords = [(0, 0, 0)] + [(r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n), 0)
                                 for k in range(n)]
        b.poly(coords, [(0, 1 + k, 1 + (k + 1) % n) for k in range(n)], color="cyan", glow="portal")



@asset("scenery")
def conex(b):
    """20 ft military CONEX shipping container (6.06 x 2.44 x 2.59 m), long along X,
    cargo doors at the +X end. Corrugated olive-drab walls inside a dark steel frame."""
    L, W, H = 6.06, 2.44, 2.59
    body = {"olive": 8, "dirt": 1}  # the odd rust-stained panel
    # The wall behind the ribs is dark so the grooves between them read as shadow.
    b.box((L - 0.2, W - 0.12, H - 0.24), (0, 0, H / 2), color="dsoil")
    # Corrugation: vertical ribs standing proud of the long walls and the closed end.
    n = 20
    for k in range(n):
        x = -L / 2 + 0.3 + (L - 0.6) * (k + 0.5) / n
        for sy in (-1, 1):
            b.box((0.15, 0.05, H - 0.3), (x, sy * (W / 2 - 0.06), H / 2), color=body)
    for k in range(7):
        y = -W / 2 + 0.25 + (W - 0.5) * (k + 0.5) / 7
        b.box((0.05, 0.15, H - 0.3), (-L / 2 + 0.06, y, H / 2), color=body)
    b.box((L - 0.3, W - 0.3, 0.04), (0, 0, H - 0.1), color="olive")  # roof panel
    # Frame: corner posts, top and bottom rails, with corner castings at every corner.
    frame = "dgrass"
    for sx in (-1, 1):
        for sy in (-1, 1):
            b.box((0.16, 0.16, H), (sx * (L / 2 - 0.08), sy * (W / 2 - 0.08), H / 2), color=frame)
            for z in (0.06, H - 0.06):
                b.box((0.19, 0.17, 0.12), (sx * (L / 2 - 0.09), sy * (W / 2 - 0.085), z), color="gunmetal")
    for sy in (-1, 1):
        b.box((L - 0.3, 0.12, 0.16), (0, sy * (W / 2 - 0.06), 0.08), color=frame)
        b.box((L - 0.3, 0.12, 0.12), (0, sy * (W / 2 - 0.06), H - 0.06), color=frame)
        for x in (-0.9, 0.9):  # forklift pockets
            b.box((0.36, 0.02, 0.1), (x, sy * (W / 2 - 0.005), 0.08), color="black")
    for sx in (-1, 1):
        b.box((0.12, W - 0.3, 0.16), (sx * (L / 2 - 0.06), 0, 0.08), color=frame)
        b.box((0.12, W - 0.3, 0.2), (sx * (L / 2 - 0.06), 0, H - 0.1), color=frame)
    # Cargo doors: two leaves, each with two locking bars, cam keepers and a handle.
    dx = L / 2 - 0.04
    for side in (-1, 1):
        y0 = side * (W / 4 - 0.02)
        b.box((0.04, W / 2 - 0.2, H - 0.42), (dx, y0, H / 2), color="olive")
        for k in range(4):  # shallow horizontal door corrugation
            b.box((0.03, W / 2 - 0.28, 0.12), (dx + 0.03, y0, 0.55 + k * 0.5), color=body)
        for y in (y0 - side * 0.22, y0 + side * 0.22):
            b.cyl(0.022, 0.022, H - 0.36, seg=6, loc=(dx + 0.08, y, H / 2), color="steel")
            for z in (0.25, H - 0.25):
                b.box((0.06, 0.08, 0.08), (dx + 0.06, y, z), color="gunmetal")
            b.box((0.05, 0.03, 0.32), (dx + 0.11, y + side * 0.1, 1.15), rot=(0, 0, 0), color="steel")
        for z in (0.5, 1.3, 2.1):  # hinges on the outer edge
            b.box((0.06, 0.1, 0.14), (dx + 0.03, side * (W / 2 - 0.16), z), color="gunmetal")
    b.box((0.02, 0.3, 0.18), (dx + 0.06, -W / 4, 1.75), color="white")  # data plate
    b.box((0.03, 0.04, H - 0.4), (dx + 0.02, 0, H / 2), color="black")  # seam between leaves


@asset("scenery")
def gas_can(b):
    """20 L steel jerry can (0.35 x 0.17 x 0.47 m body) in red, broad faces toward +-Y.
    The filler neck sits on the chamfered top -X corner with a flexible spout clamped on;
    three carry handles span the rest of the top."""
    W, D, H = 0.345, 0.165, 0.43
    ch = 0.085  # size of the chamfer under the filler neck
    outline = [(-W / 2 + 0.02, 0), (W / 2 - 0.02, 0), (W / 2, 0.02), (W / 2, H - 0.02),
               (W / 2 - 0.02, H), (-W / 2 + ch, H), (-W / 2, H - ch), (-W / 2, 0.02)]

    def inset(pts, d):
        return [(x - math.copysign(d, x), z + (d if z < H / 2 else -d)) for x, z in pts]

    # Two nested slabs give the body softened edges; the welded seam runs round the middle.
    b.slab(outline, D - 0.03, color="red")
    b.slab(inset(outline, 0.015), D, color="red")
    b.slab(inset(outline, -0.006), 0.012, color="roof")

    # Raised stampings on both broad faces: the classic X, a panel where it crosses and a
    # bar across the top. The ridge sides are darker so the pattern reads in flat colors.
    ridge = lambda f: "red" if abs(f.normal.y) > 0.9 else "roof"
    cx, cz, pw, ph = 0.01, 0.2, 0.08, 0.1  # center panel

    def bar(sy, x0, z0, x1, z1, w=0.026):
        dx, dz = x1 - x0, z1 - z0
        b.box((math.hypot(dx, dz) + w, 0.018, w), ((x0 + x1) / 2, sy * (D / 2), (z0 + z1) / 2),
              rot=(0, -math.degrees(math.atan2(dz, dx)), 0), color=ridge)

    for sy in (-1, 1):
        for x0, z0, px, pz in ((-W / 2 + 0.045, 0.045, -1, -1), (W / 2 - 0.045, 0.045, 1, -1),
                               (-W / 2 + 0.05, H - 0.1, -1, 1), (W / 2 - 0.045, H - 0.1, 1, 1)):
            bar(sy, x0, z0, cx + px * pw / 2, cz + pz * ph / 2)
        bar(sy, cx - pw / 2, cz - ph / 2, cx + pw / 2, cz - ph / 2)
        bar(sy, cx - pw / 2, cz + ph / 2, cx + pw / 2, cz + ph / 2)
        bar(sy, cx - pw / 2, cz - ph / 2, cx - pw / 2, cz + ph / 2)
        bar(sy, cx + pw / 2, cz - ph / 2, cx + pw / 2, cz + ph / 2)
        bar(sy, -W / 2 + 0.06, H - 0.06, W / 2 - 0.035, H - 0.06)
        b.cyl(0.032, 0.032, 0.016, seg=10, loc=(0.07, sy * (D / 2 + 0.002), H - 0.11),
              rot=(90, 0, 0), color=ridge)  # capacity boss

    # Three carry handles, each a bar across the top on two welded legs.
    for x in (-0.03, 0.055, 0.14):
        b.cyl(0.011, 0.011, D - 0.02, seg=6, loc=(x, 0, H + 0.035), rot=(90, 0, 0), color="red")
        for sy in (-1, 1):
            b.box((0.02, 0.018, 0.04), (x, sy * (D / 2 - 0.02), H + 0.016), color="roof")
    b.box((0.2, 0.02, 0.018), (0.055, 0, H + 0.005), color="roof")  # spine under the handles

    # Filler neck on the chamfer, pointing up and out at 45 degrees, with the clamp ring
    # and the flipped-open cap (cam lever out) standing on its hinge at the neck's +X side.
    n = Vector((-math.sqrt(0.5), 0, math.sqrt(0.5)))  # out of the chamfer
    t = Vector((math.sqrt(0.5), 0, math.sqrt(0.5)))   # along the chamfer, toward +X
    base = Vector((-W / 2 + ch / 2, 0, H - ch / 2))
    b.cyl(0.026, 0.026, 0.045, seg=8, loc=base + n * 0.015, rot=(0, -45, 0), color="red")
    b.cyl(0.032, 0.032, 0.014, seg=8, loc=base + n * 0.032, rot=(0, -45, 0), color="steel")
    b.box((0.03, 0.02, 0.05), base + n * 0.03 + Vector((0, 0.035, 0)), rot=(0, -45, 0), color="chrome")  # clamp
    hinge = base + n * 0.035 + t * 0.034
    b.box((0.016, 0.03, 0.02), hinge, rot=(0, 45, 0), color="gunmetal")
    b.cyl(0.033, 0.033, 0.014, seg=8, loc=hinge + n * 0.034 + t * 0.008, rot=(0, 45, 0), color="red")
    b.cyl(0.02, 0.02, 0.006, seg=6, loc=hinge + n * 0.034, rot=(0, 45, 0), color="black")  # seal
    b.box((0.065, 0.028, 0.012), hinge + n * 0.04 + t * 0.02, rot=(0, 45, 0), color="red")  # cam lever

    # Flexible spout: a ribbed chrome hose rising out of the neck and arcing over to -X,
    # ending in a straight nozzle that points down and out.
    p0 = base + n * 0.035
    ctrl = [p0, p0 + n * 0.09, p0 + Vector((-0.07, 0, 0.18)), p0 + Vector((-0.2, 0, 0.1))]
    pts = []
    for k in range(25):
        t = k / 24
        u = 1 - t
        pts.append(ctrl[0] * u ** 3 + ctrl[1] * 3 * u * u * t + ctrl[2] * 3 * u * t * t + ctrl[3] * t ** 3)
    b.tube(pts, [0.015 if k % 2 else 0.018 for k in range(25)], seg=6, color="chrome")
    tip = pts[-1] + (pts[-1] - pts[-2]).normalized() * 0.09
    b.limb(pts[-1], tip, 0.017, 0.015, seg=6, color="chrome")
    b.limb(tip, tip + (tip - pts[-1]).normalized() * 0.01, 0.015, 0.012, seg=6, color="steel")


def leafy(f):
    """Foliage color: shaded underneath, mixed greens on top (as on tree_oak)."""
    return {"dgrass": 1} if f.normal.z < -0.3 else {"grass": 3, "lgrass": 1, "dgrass": 1, "olive": 1}


@asset("scenery")
def bush_short(b):
    """Knee-high leafy shrub (about 1.1 m across, 0.65 m tall): a dome of foliage clumps
    over a few woody stems, with ragged leaf sprigs breaking up the outline and a
    scattering of red berries."""
    for k in range(5):  # stems splaying out from the root
        a = 2 * math.pi * (k + b.rng.uniform(-0.2, 0.2)) / 5
        b.limb((0, 0, 0), (0.3 * math.cos(a), 0.3 * math.sin(a), 0.3), 0.035, 0.02, 4, "dbark")
    clumps = [((0, 0, 0.36), 0.36)]
    for k in range(6):
        a = 2 * math.pi * (k + b.rng.uniform(-0.25, 0.25)) / 6
        d = b.rng.uniform(0.28, 0.38)
        clumps.append(((d * math.cos(a), d * math.sin(a), b.rng.uniform(0.2, 0.3)), b.rng.uniform(0.2, 0.26)))
    for loc, r in clumps:
        b.ico(r, 1, loc=loc, scale=(1, 1, 0.85), rot=(b.rng.uniform(0, 90), 0, b.rng.uniform(0, 90)),
              color=leafy, jit=0.05, floor=0.02)
    for _ in range(10):  # leaf sprigs poking out of the dome
        a, tilt = b.rng.uniform(0, 2 * math.pi), b.rng.uniform(20, 70)
        p = Vector((0.42 * math.cos(a) * math.sin(math.radians(tilt)), 0.42 * math.sin(a) * math.sin(math.radians(tilt)),
                    0.16 + 0.4 * math.cos(math.radians(tilt))))
        b.box((0.16, 0.07, 0.01), p, rot=(b.rng.uniform(-30, 30), -tilt, math.degrees(a)),
              color={"lgrass": 2, "grass": 1})
    for _ in range(9):  # berries
        a, z = b.rng.uniform(0, 2 * math.pi), b.rng.uniform(0.18, 0.5)
        rr = 0.5 - 0.3 * (z - 0.18) / 0.32
        b.ico(0.028, 1, loc=(rr * math.cos(a), rr * math.sin(a), z), color="red")


@asset("scenery")
def bush_tall(b):
    """Head-high shrub (about 1.9 m across, 2 m tall): a vase of woody stems fanning out
    from the root, leafy from knee height to a full crown, with the stems showing only
    at the very bottom."""
    for k in range(7):
        a = 2 * math.pi * (k + b.rng.uniform(-0.2, 0.2)) / 7
        out = Vector((math.cos(a), math.sin(a), 0))
        lean = b.rng.uniform(0.45, 0.6)
        top = out * lean + Vector((0, 0, b.rng.uniform(1.3, 1.6)))
        mid = out * lean * 0.6 + Vector((0, 0, 0.6))
        b.limb((0, 0, 0), mid, 0.045, 0.035, 4, "dbark")
        b.limb(mid, top, 0.035, 0.02, 4, "dbark")
        # Foliage all the way up each stem: small low, fuller toward the tip.
        for t, r in ((0.25, 0.26), (0.55, 0.32), (0.8, 0.34), (1.0, 0.36)):
            p = mid * min(t / 0.6, 1.0) if t <= 0.6 else mid.lerp(top, (t - 0.6) / 0.4)
            c = p + out * 0.08 + Vector((0, 0, 0.08))
            r *= b.rng.uniform(0.9, 1.1)
            b.ico(r, 1, loc=c, rot=(b.rng.uniform(0, 90), 0, b.rng.uniform(0, 90)), color=leafy, jit=0.06,
                  floor=0.12)
            # A leaf sprig standing out of the clump's outer face breaks up the outline.
            sa = a + b.rng.uniform(-0.6, 0.6)
            b.box((0.22, 0.08, 0.01), c + Vector((math.cos(sa), math.sin(sa), 0.3)).normalized() * r * 0.95,
                  rot=(b.rng.uniform(-30, 30), -b.rng.uniform(10, 40), math.degrees(sa)),
                  color={"lgrass": 2, "grass": 1})
    b.limb((0, 0, 0), (0.05, -0.04, 1.5), 0.05, 0.025, 4, "dbark")  # leader up the middle
    for loc, r in (((0.05, -0.04, 1.55), 0.45), ((0, 0, 0.9), 0.5), ((0, 0, 0.45), 0.42)):  # fill the heart
        b.ico(r, 1, loc=loc, rot=(30, 0, 40), color=leafy, jit=0.08)


@asset("terrain")
def terrain_creek(b):
    """Creek running along X through an 8x8 m tile: a channel about 4 m wide at the water
    line and 0.75 m deep, meandering gently between grassy banks. Its ends match from tile
    to tile (and the side edges sit at height 0 like every tile). The water is a flat sheet
    0.4 m down (PS1_Water, with flow UVs, for an engine's flowing-water shader); rocks of
    every size fill it: boulders on the banks, stones breaking the surface and pebbles
    on the gravel bed."""
    depth, full, edge, water = 0.75, 1.25, 2.7, -0.4
    noise = make_noise(b.rng, 0.3)

    def bend(x):  # the channel's sideways meander; 0 at both ends so tiles line up
        return 0.45 * math.sin(math.pi * x / (TILE / 2))

    def h(x, y):
        d = abs(y - bend(x))
        channel = -depth * (1 - smoothstep(full, edge, d))
        bed = 0.06 * math.sin(x * 2.3 + y * 1.7) * (1 - smoothstep(0, full, d))  # ripples in the gravel
        return channel + bed + noise(x, y) * edge_window(x, y) * smoothstep(edge, edge + 0.6, d)

    def color(f):
        c = f.calc_center_median()
        if c.z < water - 0.1:
            return {"dsoil": 2, "dirt": 2, "dstone": 1, "sand": 1}  # gravel bed
        if c.z < -0.08:
            return {"dirt": 3, "dsoil": 1, "olive": 1, "stone": 1}  # wet, muddy banks
        return GRASS
    terrain(b, h, color, jit=0.03, seg=24)

    # Water: a flat strip along the channel, tucked into the banks on both sides.
    nx, ny, half = 16, 4, 2.15
    coords, faces = [], []
    for i in range(nx + 1):
        x = -TILE / 2 + TILE * i / nx
        for j in range(ny + 1):
            coords.append((x, bend(x) - half + 2 * half * j / ny, water))
    for i in range(nx):
        for j in range(ny):
            a = i * (ny + 1) + j
            faces.append((a, a + ny + 1, a + ny + 2, a + 1))
    b.poly(coords, faces, color="water", glow="water")

    def rock(x, y, r, z=None, squash=0.7):
        z = h(x, y) + r * squash * 0.35 if z is None else z
        b.ico(r, 1, loc=(x, y, z), scale=(1.2, 1.0, squash), rot=(0, 0, b.rng.uniform(0, 180)),
              color=lambda f: {"lgrass": 1, "olive": 2} if f.normal.z > 0.75 and z + r * squash > -0.1
              else {"stone": 3, "lstone": 2, "dstone": 1}, jit=r * 0.18)

    # Boulders on the banks, half in the water.
    for x, side, r in ((-2.6, 1, 0.75), (1.4, -1, 0.85), (3.3, 1, 0.55), (-0.5, 1, 0.45), (-3.4, -1, 0.5)):
        y = bend(x) + side * b.rng.uniform(1.6, 2.0)
        rock(x, y, r)
    # Stones breaking the surface mid-stream (the water piles up around these).
    for x, off, r in ((-1.6, -0.3, 0.32), (0.4, 0.5, 0.28), (2.3, -0.6, 0.36), (-3.0, 0.7, 0.22), (1.1, -0.1, 0.2)):
        rock(x, bend(x) + off, r, z=-depth + r * 0.9, squash=0.9)
    # Cobbles and pebbles on the bed, under the water.
    for _ in range(40):
        x = b.rng.uniform(-3.8, 3.8)
        y = bend(x) + b.rng.uniform(-1.5, 1.5)
        r = b.rng.choice((0.06, 0.08, 0.1, 0.13, 0.17))
        b.ico(r, 1, loc=(x, y, h(x, y) + r * 0.3), scale=(1.3, 1.0, 0.55), rot=(0, 0, b.rng.uniform(0, 180)),
              color={"lstone": 2, "stone": 2, "sand": 1, "dstone": 1})


# Defined after the terrain so adding it didn't reseed (and change) any earlier model.
@asset("scenery")
def barbed_wire(b):
    """Loose roll of rusty barbed wire lying flat (about 1.4 m across, 0.4 m tall): one
    long wire wound round and round in uneven, wobbling loops that bunch into a thick,
    lumpy ring around an open middle. The last loops have sprung free and lie spread on
    the ground toward -X, ending in a short loose tail; barbs stud the whole length."""
    WR = 0.011  # wire radius, far thicker than real wire so it still reads at PS1 resolution
    wire = {"steel": 3, "dirt": 2, "chrome": 1, "wood": 1}  # galvanized grey patched with rust

    # Each turn gets its own spot in the ring's cross-section (distance out from the middle
    # and height, slumped toward the ground), an off-center shift, a tilt and some lumps;
    # the wire eases from one turn's shape to the next as it winds.
    def key(r, z, off, tilt, lump):
        a, t, ph = (b.rng.uniform(0, 2 * math.pi) for _ in range(3))
        return (r, z, Vector((math.cos(a), math.sin(a))) * off, Vector((math.cos(t), math.sin(t))) * tilt,
                lump, ph)

    keys = [key(b.rng.uniform(0.32, 0.56), 0.03 + 0.3 * b.rng.random() ** 1.3, b.rng.uniform(0, 0.07),
                b.rng.uniform(0.02, 0.1), b.rng.uniform(0.02, 0.06)) for _ in range(22)]
    # Sprung loops: wider, shifted toward -X and lying on the ground.
    for r, cx in ((0.6, -0.2), (0.68, -0.3)):
        k = key(r, 0.02, 0, 0.015, 0.02)
        keys.append((k[0], k[1], Vector((cx, b.rng.uniform(-0.05, 0.05))), *k[3:]))

    per = 13  # points per turn
    pts = []
    for i in range((len(keys) - 1) * per + 1):
        s = i / per
        k0, k1 = keys[min(int(s), len(keys) - 1)], keys[min(int(s) + 1, len(keys) - 1)]
        f = smoothstep(0, 1, s - int(s))
        r, z, c, t, lump = (k0[j] + (k1[j] - k0[j]) * f for j in range(5))
        ph = k0[5] if f < 0.5 else k1[5]
        th = 2 * math.pi * s
        h = z + t.x * math.cos(th) + t.y * math.sin(th) + lump * math.sin(3 * th + ph)
        pts.append(Vector((c.x + r * math.cos(th), c.y + r * math.sin(th), max(h, WR))))
    # The loose end: a short tail kinking off across the ground.
    d = (pts[-1] - pts[-2]).normalized()
    for _ in range(5):
        d = (d + Vector((b.rng.uniform(-0.4, 0.4), b.rng.uniform(-0.4, 0.4), 0))).normalized()
        pts.append(pts[-1] + d * 0.09)
        pts[-1].z = WR
    b.tube(pts, [WR] * (len(pts) - 1) + [0.0], seg=3, color=wire)

    # Barbs: a little X of two spikes across the wire every 30 cm or so. Each spike is a
    # thin double-ended pyramid on a triangle.
    def spike(p, u, d, half=0.03, w=0.006):
        v = d.cross(u)
        mid = [p + (v * math.cos(a) + d * math.sin(a)) * w for a in (0, 2.1, 4.2)]
        b.poly([p + u * half, p - u * half, *mid],
               [(0, 2, 3), (0, 3, 4), (0, 4, 2), (1, 3, 2), (1, 4, 3), (1, 2, 4)], color=wire)

    run = 0.0
    for p0, p1 in zip(pts, pts[1:]):
        seg = p1 - p0
        run += seg.length
        if run < 0.3:
            continue
        run = b.rng.uniform(-0.04, 0.04)
        d = seg.normalized()
        u = Matrix.Rotation(b.rng.uniform(0, math.pi), 3, d) @ d.orthogonal().normalized()
        spike(p1, u, d)
        spike(p1, d.cross(u), d)


# Defined last so adding it didn't reseed (and change) any earlier model.
@asset("enemies")
def enemy_lynx_ranger(b):
    """Chibi lynx kit in a ranger's coat, faces -Y, about 1.7 m tall to its ear tips:
    an oversized head with huge splayed ears (dark, pink inside, fringed with tan fur and
    tipped dark purple), half-lidded amber eyes and a smug little smirk, a cream muzzle
    and cheek fluff, and a dark crest with tan locks. It wears a navy coat, open at the
    front over grey legs, with gold edging and a scalloped gold hem, a rolled collar over
    a white shirt, a gold medallion on its chest, a leather bandolier, a hip belt with a
    gold buckle and pouches, and leather shoulder guards. Furry dark sleeves with navy
    bracers end in white paws; it stands on big grey toed feet.

    Rigged for animation (rest pose as modeled, arms hanging). Sides are its own: l is +X.
      hips (root, at the waist) > chest > head > ear_<side>_0 > ear_<side>_1
      chest > arm_<side>_0 (shoulder to elbow) > arm_<side>_1 (to the wrist) > hand_<side>
      hips > leg_<side>_0 (hip to knee) > leg_<side>_1 (to the ankle) > foot_<side>
    The coat's skirt, belt and pouches follow `hips`; the torso blends from `hips` to
    `chest` up the waist, and the collar, straps, medallion and shoulder guards follow
    `chest`. Everything on the head follows `head`, and joints blend across neighbours."""
    navy = {"dwater": 3, "water": 1}
    gold = "yellow"
    leather = {"dbark": 2, "wood": 1}
    dark_fur = {"dstone": 2, "gunmetal": 1, "stone": 1}
    tan_fur = {"lsand": 2, "sand": 2, "bone": 1}

    def spike(p, d, length, width, color):
        """A tuft of fur: a four-sided cone from p, `length` along d."""
        p, d = Vector(p), Vector(d).normalized()
        return b.limb(p, p + d * length, width, 0, 4, color)

    # Layout shared by the skeleton and the mesh.
    hc, hr = Vector((0, -0.02, 1.04)), Vector((0.27, 0.23, 0.22))  # the head

    def on_head(u, depth=1.0):
        u = Vector(u).normalized()
        return hc + Vector((u.x * hr.x, u.y * hr.y, u.z * hr.z)) * depth

    sides = {"l": 1, "r": -1}
    ears = {side: (on_head((s * 0.55, 0.12, 0.8), 0.85), (-14, s * 48, 0)) for side, s in sides.items()}
    arms = {side: [Vector((s * 0.215, 0.0, 0.76)), Vector((s * 0.275, -0.03, 0.6)), Vector((s * 0.285, -0.07, 0.47)),
                   Vector((s * 0.29, -0.1, 0.36))] for side, s in sides.items()}
    legs = {side: [Vector((s * 0.09, 0.0, 0.42)), Vector((s * 0.1, -0.01, 0.24)), Vector((s * 0.105, -0.03, 0.09)),
                   Vector((s * 0.11, -0.17, 0.04))] for side, s in sides.items()}

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("hips", (0, 0, 0.42), (0, 0, 0.6))
    b.bone("chest", (0, 0, 0.6), (0, 0, 0.84), "hips")
    b.bone("head", (0, -0.02, 0.86), (0, -0.02, 1.2), "chest")
    for side, (base, rot) in ears.items():
        mid, tip = M(base, rot) @ Vector((0, 0, 0.24)), M(base, rot) @ Vector((0, 0, 0.66))
        b.bone(f"ear_{side}_0", base, mid, "head")
        b.bone(f"ear_{side}_1", mid, tip, f"ear_{side}_0")
    for side, j in arms.items():
        b.bone(f"arm_{side}_0", j[0], j[1], "chest")
        b.bone(f"arm_{side}_1", j[1], j[2], f"arm_{side}_0")
        b.bone(f"hand_{side}", j[2], j[3], f"arm_{side}_1")
    for side, j in legs.items():
        b.bone(f"leg_{side}_0", j[0], j[1], "hips")
        b.bone(f"leg_{side}_1", j[1], j[2], f"leg_{side}_0")
        b.bone(f"foot_{side}", j[2], j[3], f"leg_{side}_1")

    def mark():
        return len(b.bm.verts)

    def since(m):
        """The vertices made since mark() returned m."""
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def skin(m, bone):
        b.weigh(since(m), {bone: 1.0})

    def skin_waist(m):
        """Follows `hips` below the waist and `chest` above it, blending between."""
        for v in since(m):
            w = smoothstep(0.55, 0.68, v.co.z)
            b.weigh([v], {"hips": 1 - w, "chest": w})

    def skin_chain(m, joints, bones):
        """Skins to the nearest bone of a chain, blending across each joint."""
        for v in since(m):
            best = None
            for i, (a, c) in enumerate(zip(joints, joints[1:])):
                d = c - a
                t = min(max((v.co - a).dot(d) / d.length_squared, 0.0), 1.0)
                dist = (v.co - (a + d * t)).length
                if best is None or dist < best[0]:
                    best = (dist, i, t)
            _, i, t = best
            w = {bones[i]: 1.0}
            if t > 0.85 and i + 1 < len(bones):
                k = (t - 0.85) / 0.3
                w = {bones[i]: 1 - k, bones[i + 1]: k}
            elif t < 0.15 and i > 0:
                k = (0.15 - t) / 0.3
                w = {bones[i]: 1 - k, bones[i - 1]: k}
            b.weigh([v], w)

    def shell(rows, half_open, seg, thick, color, lower=None):
        """A coat panel: a thick surface of revolution round Z through `rows` of
        (z, radius) from top to bottom, open at the front by `half_open` radians each side
        of -Y (0: closed all round). lower(angle) drops the last two rows (the hem and the
        band above it), for a shaped hem."""
        bm, closed = b.bm, half_open <= 0
        n = seg if closed else seg + 1
        angles = [half_open + (2 * math.pi - 2 * half_open) * k / seg for k in range(n)]
        outer, inner = [], []
        for i, (z, r) in enumerate(rows):
            o, n_ = [], []
            for a in angles:
                zz = z - (lower(a) if lower and i >= len(rows) - 2 else 0.0)
                d = Vector((math.sin(a), -math.cos(a), 0))
                o.append(bm.verts.new(b.P @ (d * r + Vector((0, 0, zz)))))
                n_.append(bm.verts.new(b.P @ (d * (r - thick) + Vector((0, 0, zz)))))
            outer.append(o)
            inner.append(n_)
        faces = []
        for i in range(len(rows) - 1):
            for k in range(seg):
                k1 = (k + 1) % n
                faces.append(bm.faces.new((outer[i][k], outer[i][k1], outer[i + 1][k1], outer[i + 1][k])))
                faces.append(bm.faces.new((inner[i][k], inner[i + 1][k], inner[i + 1][k1], inner[i][k1])))
        for row_o, row_i in ((outer[0], inner[0]), (outer[-1], inner[-1])):
            for k in range(seg):
                k1 = (k + 1) % n
                faces.append(bm.faces.new((row_o[k], row_i[k], row_i[k1], row_o[k1])))
        if not closed:
            for k in (0, n - 1):
                for i in range(len(rows) - 1):
                    faces.append(bm.faces.new((outer[i][k], outer[i + 1][k], inner[i + 1][k], inner[i][k])))
        bmesh.ops.recalc_face_normals(bm, faces=faces)
        return b.paint([v for r in outer + inner for v in r], color)

    # Legs and big toed feet, mostly hidden under the coat.
    for side, s in sides.items():
        m = mark()
        b.tube(legs[side][:3], [0.075, 0.068, 0.062], seg=7, color={"lstone": 2, "white": 1})
        b.ico(0.09, 1, loc=(s * 0.11, -0.07, 0.055), scale=(1.0, 1.35, 0.62), color={"lstone": 2, "white": 2})
        for t in (-1, 0, 1):
            b.ico(0.032, 1, loc=(s * 0.11 + t * 0.042, -0.18, 0.04), scale=(1, 1.1, 0.9),
                  color={"white": 2, "lstone": 1})
        skin_chain(m, legs[side], [f"leg_{side}_0", f"leg_{side}_1", f"foot_{side}"])

    # The coat's skirt, open at the front, flaring from the hips to a scalloped hem that
    # hangs lower behind. The hem band and the front edges are gold, the lining dark.
    def hem_drop(a):
        back = (1 - math.cos(a)) / 2
        return 0.05 * back + 0.035 * abs(math.sin(a * 5))

    def skirt_color(f):
        c = f.calc_center_median()
        a = math.atan2(c.x, -c.y)
        radial = Vector((c.x, c.y, 0)).normalized()
        if f.normal.dot(radial) < -0.3:
            return "dwater"  # lining
        if c.z < 0.17 - hem_drop(a) or abs(a) < 0.44:
            return gold
        return navy

    skirt = [(0.5, 0.215), (0.34, 0.28), (0.18, 0.35), (0.13, 0.37)]
    m = mark()
    shell(skirt, 0.36, 22, 0.022, skirt_color, lower=hem_drop)
    skin(m, "hips")

    def skirt_r(z):
        """The skirt's radius at height z (above the hem)."""
        for (z0, r0), (z1, r1) in zip(skirt, skirt[1:]):
            if z1 <= z <= z0:
                return r0 + (r1 - r0) * (z0 - z) / (z0 - z1)
        return skirt[0][1]

    # Torso, a little deeper than wide, with gold lapel edges down to the waist.
    m = mark()
    b.lathe([(0.0, 0.42), (0.205, 0.44), (0.215, 0.6), (0.195, 0.74), (0.14, 0.84), (0.0, 0.87)],
                    seg=12, scale=(1, 0.88, 1), color=navy)
    for s in (-1, 1):
        b.beam((s * 0.11, -0.16, 0.81), (s * 0.035, -0.19, 0.5), 0.026, 0.02, color=gold)
    b.prism(0.12, 0.02, 0.12, loc=(0, -0.155, 0.86), rot=(-90 + 15, 180, 0), color="white")  # shirt front
    skin_waist(m)

    # A rolled collar of the coat, sitting on the shoulders round the neck.
    m = mark()
    b.lathe([(0.12, 0.82), (0.2, 0.83), (0.235, 0.875), (0.2, 0.93), (0.14, 0.94), (0.12, 0.9)],
            seg=12, scale=(1, 0.92, 1), color=navy)
    skin(m, "chest")

    # Hip belt with a big gold buckle and a pouch at each side.
    m = mark()
    b.lathe([(0.212, 0.4), (0.222, 0.41), (0.222, 0.47), (0.212, 0.48)], seg=12, scale=(1, 0.9, 1),
            color=leather)
    b.box((0.09, 0.02, 0.07), (0, -0.205, 0.44), color=gold)
    b.box((0.05, 0.022, 0.035), (0, -0.207, 0.44), color="dbark")
    for s in (-1, 1):
        b.box((0.09, 0.08, 0.11), (s * 0.22, -0.11, 0.38), rot=(0, 0, s * 35), color=leather, cuts=1)
        b.box((0.095, 0.085, 0.04), (s * 0.22, -0.11, 0.43), rot=(0, 0, s * 35), color="wood")
        b.box((0.025, 0.012, 0.025), (s * 0.245, -0.165, 0.415), rot=(0, 0, s * 35), color=gold)
    skin(m, "hips")

    # A bandolier from the right shoulder to the left hip, studded gold, and a strap
    # from the left shoulder holding the medallion.
    m = mark()
    strap = [(-0.17, -0.1, 0.8), (-0.1, -0.18, 0.7), (0.06, -0.19, 0.58), (0.19, -0.13, 0.48)]
    for p0, p1 in zip(strap, strap[1:]):
        b.beam(p0, p1, 0.05, 0.018, color=leather)
    for p in strap[1:3]:
        b.box((0.03, 0.02, 0.03), Vector(p) + Vector((0, -0.012, 0)), color=gold)
    b.beam((0.17, -0.1, 0.8), (0.05, -0.19, 0.7), 0.04, 0.016, color=leather)
    skin_waist(m)

    # The medallion: a gold-rimmed navy disc with a gold leaf on it.
    m = mark()
    b.limb((0, -0.16, 0.68), (0, -0.215, 0.68), 0.078, 0.078, seg=12, color=gold)
    b.limb((0, -0.21, 0.68), (0, -0.222, 0.68), 0.06, 0.06, seg=12, color="dwater")
    with b.at(loc=(0, -0.224, 0.68)):
        b.box((0.018, 0.01, 0.07), (0, 0, 0.0), color=gold)
        for s in (-1, 1):
            b.box((0.014, 0.01, 0.05), (s * 0.022, 0, 0.008), rot=(0, s * 40, 0), color=gold)
            b.box((0.012, 0.01, 0.035), (s * 0.02, 0, -0.028), rot=(0, s * -50, 0), color=gold)
    skin(m, "chest")

    # The back of the coat: a gold diamond and gold arcs above the hem.
    m = mark()
    b.box((0.05, 0.02, 0.05), (0, skirt_r(0.39), 0.39), rot=(0, 45, 0), color=gold)
    for k in range(-2, 3):
        a0, a1 = math.pi + (k - 0.5) * 0.42, math.pi + (k + 0.5) * 0.42
        pts = []
        for t in (0.0, 0.5, 1.0):
            a = a0 + (a1 - a0) * t
            z = 0.27 + (0.035 if t == 0.5 else 0.0)
            r = skirt_r(z) + 0.004
            pts.append(Vector((math.sin(a) * r, -math.cos(a) * r, z)))
        for p0, p1 in zip(pts, pts[1:]):
            b.beam(p0, p1, 0.016, 0.012, color=gold)
        b.ico(0.014, 0, loc=pts[0], color=gold)
    skin(m, "hips")

    # Shoulder guards with a gold buckle, then furry dark sleeves with navy bracers
    # (gold-edged) and tan tufts, ending in white paws.
    for side, s in sides.items():
        m = mark()
        b.ico(1.0, 1, loc=(s * 0.21, 0.0, 0.79), scale=(0.11, 0.12, 0.075), color=leather)
        b.box((0.035, 0.03, 0.025), (s * 0.24, -0.09, 0.8), color=gold)
        skin(m, "chest")
        m = mark()
        sh, el, wr = arms[side][:3]
        b.tube([sh, el, wr], [0.08, 0.07, 0.066], seg=7, color=dark_fur)
        b.limb(el.lerp(wr, 0.3), wr, 0.077, 0.074, seg=7, color=navy)
        b.limb(wr + (el - wr).normalized() * 0.01, wr - (el - wr).normalized() * 0.005, 0.081, 0.081, seg=7, color=gold)
        for t in (0.25, 0.55):
            p = sh.lerp(el, t)
            spike(p + Vector((s * 0.06, 0, 0)), (s * 1, 0.2, -0.5), 0.09, 0.035, tan_fur)
        spike(el + Vector((s * 0.06, 0.02, 0)), (s * 1, 0.3, -0.2), 0.08, 0.03, tan_fur)
        for k in range(4):
            a = 2 * math.pi * k / 4 + 0.4
            d = Vector((math.cos(a), math.sin(a), 0))
            spike(wr + d * 0.05 + Vector((0, 0, -0.01)), d + Vector((0, 0, -0.6)), 0.06, 0.03, "white")
        b.ico(0.075, 1, loc=(s * 0.29, -0.085, 0.41), scale=(1, 1.05, 0.95), color={"white": 3, "lstone": 1})
        for t in (-1, 0, 1):
            b.ico(0.027, 0, loc=(s * 0.29 + t * 0.03, -0.15, 0.385), color="white")
        skin_chain(m, arms[side], [f"arm_{side}_0", f"arm_{side}_1", f"hand_{side}"])

    # Head: a big ellipsoid, shaded by region: cream muzzle and cheeks, tan round the
    # eyes, a dark crown and a tan-brown back.
    head_start = mark()

    def face(x, z, proud=0.0):
        """Point on the front of the head at (x, z) and the head's normal there."""
        k = 1 - (x / hr.x) ** 2 - ((z - hc.z) / hr.z) ** 2
        p = Vector((x, hc.y - hr.y * math.sqrt(max(k, 0.0)), z))
        n = Vector(((p.x - hc.x) / hr.x ** 2, (p.y - hc.y) / hr.y ** 2, (p.z - hc.z) / hr.z ** 2)).normalized()
        return p + n * proud, n

    def head_color(f):
        c = f.calc_center_median() - hc
        u = Vector((c.x / hr.x, c.y / hr.y, c.z / hr.z))
        if u.y > 0.25:
            return {"sand": 3, "lsand": 1}
        if u.y < -0.5 and u.z < -0.05:
            return {"white": 3, "bone": 1}
        if u.y < -0.3 and 0.15 < u.z < 0.5 and 0.2 < abs(u.x) < 0.6:
            return {"white": 2, "bone": 1}  # brow patches
        if u.y < -0.35 and u.z < 0.15:
            return {"sand": 2, "lsand": 1} if abs(u.x) > 0.2 else {"bone": 2, "white": 1}
        return dark_fur

    b.ico(1.0, 2, loc=hc, scale=hr, color=head_color, jit=0.006)

    # Muzzle, nose and a lopsided smirk.
    mc, mr = Vector((0, -0.215, 0.945)), Vector((0.12, 0.075, 0.07))
    b.ico(1.0, 1, loc=mc, scale=mr, color={"white": 3, "bone": 1})
    b.ico(1.0, 1, loc=(0, -0.29, 0.975), scale=(0.032, 0.022, 0.022), color={"dirt": 2, "dbark": 1})
    smirk = []
    for x, dz in ((-0.05, 0.0), (-0.02, -0.012), (0.015, -0.01), (0.055, 0.01)):
        k = 1 - (x / mr.x) ** 2 - ((0.925 + dz - mc.z) / mr.z) ** 2
        smirk.append(Vector((x, mc.y - mr.y * math.sqrt(max(k, 0.0)) - 0.003, 0.925 + dz)))
    b.tube(smirk, [0.004, 0.007, 0.007, 0.004], seg=4, color="dbark")

    # Half-lidded amber eyes: a gold iris, a big pupil and a glint, under a heavy dark lid
    # lined in black.
    for s in (-1, 1):
        p, n = face(s * 0.115, 1.015)
        b.limb(p - n * 0.012, p + n * 0.012, 0.064, 0.058, seg=10, color="bone")
        b.limb(p + n * 0.006, p + n * 0.016, 0.05, 0.046, seg=10, color=gold)
        b.limb(p + n * 0.012, p + n * 0.02, 0.03, 0.026, seg=8, color="black")
        b.ico(0.011, 1, loc=p + n * 0.022 + Vector((s * -0.012, 0, 0.014)), color="white")
        lid = [face(s * x, 1.015 + z, 0.012)[0] for x, z in ((0.05, 0.022), (0.1, 0.045), (0.15, 0.04), (0.185, 0.02))]
        b.tube(lid, [0.018, 0.032, 0.03, 0.012], seg=6, color=dark_fur)
        liner = [face(s * x, 1.015 + z, 0.018)[0] for x, z in ((0.05, 0.012), (0.1, 0.024), (0.15, 0.022), (0.2, 0.03))]
        b.tube(liner, [0.008, 0.011, 0.01, 0.0], seg=4, color="black")
        # A white brow tuft above each eye.
        q, m = face(s * 0.11, 1.1)
        spike(q, m + Vector((s * 0.6, 0, 0.5)), 0.08, 0.035, {"white": 2, "bone": 1})

    # Cheek fluff sweeping out and down at the sides of the face.
    for s in (-1, 1):
        for k in range(5):
            z = 0.9 + 0.03 * k + b.rng.uniform(-0.01, 0.01)
            q = on_head((s * 0.95, -0.3 + b.rng.uniform(-0.1, 0.1), (z - hc.z) / hr.z), 0.93)
            d = Vector((s * 1, b.rng.uniform(-0.4, 0.1), -0.45 + 0.15 * k + b.rng.uniform(-0.15, 0.15)))
            spike(q, d, b.rng.uniform(0.09, 0.16), b.rng.uniform(0.05, 0.065), {"white": 2, "lsand": 2, "sand": 1})

    # A dark crest on top streaked with tan, tan locks falling over the brow, and tan
    # fluff on the back of the head.
    for k in range(7):
        x = -0.36 + 0.12 * k
        q = on_head((x, b.rng.uniform(-0.15, 0.25), 1.0), 0.93)
        d = Vector((x * 1.2, 0.5 + b.rng.uniform(-0.3, 0.3), 1.0))
        spike(q, d, b.rng.uniform(0.08, 0.14), b.rng.uniform(0.05, 0.065),
              tan_fur if k in (2, 5) else {"dstone": 2, "purple": 1, "gunmetal": 1})
    for x in (-0.07, 0.0, 0.08):
        q = on_head((x * 3, -0.6, 0.75), 0.97)
        spike(q, (x * 2, -0.7, -0.55), 0.1, 0.04, tan_fur)
    for k in range(5):
        a = math.radians(-60 + 120 * k / 4)
        q = on_head((math.sin(a), 0.8, -0.1 + 0.2 * (k % 2)), 0.93)
        spike(q, (math.sin(a) * 0.6, 1.0, -0.5), b.rng.uniform(0.07, 0.11), 0.05, {"sand": 2, "lsand": 1})

    skin(head_start, "head")

    # Huge ears splayed up and out: dark outside with a tan-brown base, pink inside,
    # fringed with long tan fur along their edges and tipped with dark purple tufts.
    # Each bends a third of the way up: below that it follows ear_0, above it ear_1.
    for side, s in sides.items():
        base, rot = ears[side]
        m = mark()
        with b.at(loc=base, rot=rot):
            prof = [(0.17, 0.0), (0.2, 0.16), (0.15, 0.36), (0.07, 0.54), (0.0, 0.66)]
            to_local = (b.P).inverted()

            def ear_color(f):
                z = (to_local @ f.calc_center_median()).z
                if z > 0.45:
                    return {"purple": 2, "dstone": 1}
                return {"dstone": 1, "purple": 1, "dirt": 1} if z > 0.3 else {"sand": 3, "lsand": 1}

            b.lathe(prof, seg=7, scale=(1, 0.3, 1), color=ear_color)
            b.lathe([(0.12, 0.05), (0.15, 0.17), (0.1, 0.35), (0.0, 0.52)], seg=6,
                    loc=(0, -0.042, 0), scale=(1, 0.2, 1), color="flesh")
            for i in range(1, 8):
                for edge in (-1, 1):
                    z = 0.07 * i + b.rng.uniform(-0.02, 0.02)
                    r = next(p[0] + (q[0] - p[0]) * (z - p[1]) / (q[1] - p[1])
                             for p, q in zip(prof, prof[1:]) if p[1] <= z <= q[1])
                    # The outer edge (away from the head) carries the long fringe.
                    outer = edge == 1
                    length = (0.08 + 0.1 * math.sin(math.pi * i / 8)) * (1.0 if outer else 0.6)
                    length *= b.rng.uniform(0.75, 1.2)
                    spike((edge * r * 0.95, 0, z), (edge * 0.8, b.rng.uniform(-0.25, 0.25), 0.9 + 0.1 * i), length,
                          b.rng.uniform(0.04, 0.06), tan_fur if i < 6 else {"purple": 1, "dstone": 1, "sand": 1})
            for k in range(3):
                spike((0, 0, 0.6), ((k - 1) * 0.35, 0.15, 1), 0.13 - 0.02 * abs(k - 1), 0.035,
                      {"purple": 2, "dstone": 1})
            spike((0, -0.04, 0.12), (0, -0.6, 0.8), 0.14, 0.05, {"lsand": 2, "white": 1})  # inner-ear tuft
        to_local = M(base, rot).inverted()
        for v in since(m):
            w = smoothstep(0.16, 0.32, (to_local @ v.co).z)
            b.weigh([v], {f"ear_{side}_0": 1 - w, f"ear_{side}_1": w})


# Defined last so adding it didn't reseed (and change) any earlier model.
@asset("enemies")
def enemy_jellyfish(b):
    """A sky jellyfish, about 1.6 m across its bell and 3 m tall with its tentacles, with
    its origin at the middle of the bell's rim (hover it in game). The domed bell shades
    from pinkish violet on top through blue round its sides to a glowing orange band
    (PS1_Glow) above a scalloped rim of pale lappets, with ribs running down it. Under it
    hang four frilly oral arms, pale lavender and studded with bulbs, curling at their
    ends, and eight long pale ribbon tentacles from just inside the rim.

    Rigged so it can pulse and its hangings can swing: `body` (the root) carries `bell`,
    which the game scales to pulse the bell, and every hanging as a chain of bones, top to
    bottom: `arm_<k>_0` .. `arm_<k>_4` for the oral arms (k = 0 to 3) and `tentacle_<k>_0`
    .. `tentacle_<k>_3` for the tentacles (k = 0 to 7). Each chain hangs straight down at
    rest in equal segments, and is skinned smoothly along its bones."""
    BELL_R, BELL_H = 0.8, 0.72
    ARM_LEN, ARM_BONES, ARM_ROOT_R = 2.0, 5, 0.13
    TENT_LEN, TENT_BONES, TENT_ROOT_R = 2.5, 4, 0.62
    pale = {"white": 3, "lstone": 2, "chrome": 1}

    arm_roots = [Vector((math.cos(a) * ARM_ROOT_R, math.sin(a) * ARM_ROOT_R, 0.12))
                 for a in (math.radians(45 + 90 * k) for k in range(4))]
    tent_roots = [Vector((math.cos(a) * TENT_ROOT_R, math.sin(a) * TENT_ROOT_R, 0.03))
                  for a in (math.radians(22.5 + 45 * k) for k in range(8))]

    def chain_points(root, length, n):
        return [root + Vector((0, 0, -length * j / n)) for j in range(n + 1)]

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("body", (0, 0, 0), (0, 0, 0.4))
    b.bone("bell", (0, 0, 0), (0, 0, BELL_H), "body")
    for k, root in enumerate(arm_roots):
        pts = chain_points(root, ARM_LEN, ARM_BONES)
        for j in range(ARM_BONES):
            b.bone(f"arm_{k}_{j}", pts[j], pts[j + 1], "body" if j == 0 else f"arm_{k}_{j - 1}")
    for k, root in enumerate(tent_roots):
        pts = chain_points(root, TENT_LEN, TENT_BONES)
        for j in range(TENT_BONES):
            b.bone(f"tentacle_{k}_{j}", pts[j], pts[j + 1], "body" if j == 0 else f"tentacle_{k}_{j - 1}")

    def mark():
        return len(b.bm.verts)

    def since(m):
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def skin_hanging(m, top, length, bones):
        """Skins a hanging chain by height: each vertex to the bone at its depth below
        `top`, blending into the next across each joint."""
        n = len(bones)
        for v in since(m):
            s = min(max((top - v.co.z) / length * n, 0.0), n - 1e-6)
            j, f = int(s), s - int(s)
            if f > 0.8 and j + 1 < n:
                k = (f - 0.8) / 0.4
                b.weigh([v], {bones[j]: 1 - k, bones[j + 1]: k})
            elif f < 0.2 and j > 0:
                k = (0.2 - f) / 0.4
                b.weigh([v], {bones[j]: 1 - k, bones[j - 1]: k})
            else:
                b.weigh([v], {bones[j]: 1.0})

    # The bell: a broad dome over a shallow hollow underneath, drawn with its own soft
    # material (PS1_Jelly) that the game shades from pink to blue toward its edges. Its
    # palette colors are a fallback: bands from a pinkish crown through violet to blue
    # round the sides, ribbed with alternating shades, and pale underneath.
    def bell_color(f):
        c = f.calc_center_median()
        if f.normal.z < -0.3 and c.z < 0.25:
            return "lstone"  # the underside
        rib = int((math.degrees(math.atan2(c.y, c.x)) + 371.25) / 22.5) % 2
        if c.z > 0.62:
            return "flesh"
        if c.z > 0.5:
            return "purple" if rib else "flesh"
        if c.z > 0.36:
            return "purple" if rib else "water"
        return "sky" if rib else "water"

    m = mark()
    dome = [(BELL_R * math.sin(math.radians(a)), 0.12 + (BELL_H - 0.12) * math.cos(math.radians(a)))
            for a in (0, 18, 34, 48, 61, 72, 82, 90)]
    b.lathe(dome + [(0.79, 0.06), (0.74, 0.03), (0.6, 0.08), (0.35, 0.14), (0.0, 0.16)], seg=16,
            color=bell_color, glow="jelly")
    # The glowing band and the scalloped rim of pale lappets below it.
    band = b.lathe([(0.802, 0.135), (0.81, 0.11), (0.795, 0.075)], seg=16, color="orange", glow=True)
    # Just the ring: its end caps would show as a glowing disc under the bell.
    bmesh.ops.delete(b.bm, geom=list({f for v in band for f in v.link_faces if len(f.verts) > 4}),
                     context="FACES_ONLY")
    for k in range(32):
        a = 2 * math.pi * (k + 0.5) / 32
        b.ico(0.05, 1, loc=(math.cos(a) * 0.765, math.sin(a) * 0.765, 0.045), scale=(1, 1.1, 0.8),
              rot=(0, 0, math.degrees(a)), color="white" if k % 2 else "lstone")
    b.weigh(since(m), {"bell": 1.0})

    # Oral arms: thick, frilly, lumpy columns, studded with bulbs, curling at the ends.
    for k, root in enumerate(arm_roots):
        m = mark()
        out = Vector((root.x, root.y, 0)).normalized()
        side = Vector((-out.y, out.x, 0))
        pts, radii = [], []
        for i in range(13):
            t = i / 12
            curl = smoothstep(0.75, 1.0, t)
            p = root + Vector((0, 0, -ARM_LEN * t)) + out * (0.05 * math.sin(t * 9 + k) + 0.12 * t + 0.2 * curl) \
                + side * 0.06 * math.sin(t * 7 + k * 2) + Vector((0, 0, 0.18 * curl))
            pts.append(p)
            radii.append(0.12 * (1 - 0.6 * t) if i < 12 else 0.0)
        rings = b.tube(pts, radii, seg=6, color=pale)
        b.jitter([v for r in rings[1:-1] for v in r], 0.02)
        for i in range(1, 12):
            for q in range(3 if i < 9 else 2):
                a = b.rng.uniform(0, 2 * math.pi)
                d = out * math.cos(a) + side * math.sin(a)
                size = b.rng.uniform(0.04, 0.075) * (1.1 - 0.4 * i / 12)
                b.ico(size, 1, loc=pts[i] + d * radii[i] * 0.9 + Vector((0, 0, b.rng.uniform(-0.06, 0.06))),
                      color={"white": 2, "sky": 1, "chrome": 1})
        skin_hanging(m, root.z, ARM_LEN, [f"arm_{k}_{j}" for j in range(ARM_BONES)])

    # Tentacles: long pale ribbons from just inside the rim, wavering a little, each with a
    # few small beads near its end.
    for k, root in enumerate(tent_roots):
        m = mark()
        out = Vector((root.x, root.y, 0)).normalized()
        side = Vector((-out.y, out.x, 0))
        length = TENT_LEN * b.rng.uniform(0.85, 1.0)
        pts = [root + Vector((0, 0, -length * i / 10)) + side * 0.04 * math.sin(i * 1.3 + k)
               + out * 0.03 * math.sin(i * 0.9 + k * 1.7) for i in range(11)]
        b.tube(pts, [0.024 * (1 - 0.6 * i / 10) if i < 10 else 0.0 for i in range(11)], seg=4,
               color={"bone": 2, "white": 2, "lsand": 1})
        for i in (6, 8, 9):
            if b.rng.random() < 0.6:
                b.ico(0.028, 0, loc=pts[i] + side * 0.02, color={"white": 1, "sky": 1})
        skin_hanging(m, root.z, TENT_LEN, [f"tentacle_{k}_{j}" for j in range(TENT_BONES)])


@asset("enemies")
def enemy_dachshund(b):
    """Red smooth-haired dachshund, faces -Y, about 0.55 m tall to the top of its head and
    1.45 m from nose to tail tip: a long low body with a deep chest, short sturdy legs,
    a long muzzle with a black nose, big soft ears hanging past its jaw and a thin tail
    sweeping back and curving up at the end.

    Rigged for animation (rest pose as modeled, standing square). Sides are its own: l is +X.
      hips (root, at the rump) > chest > neck > head > ear_<side>
      chest > leg_f<side>_0 (shoulder to elbow) > leg_f<side>_1 (to wrist) > paw_f<side>
      hips > leg_b<side>_0 (hip to hock) > leg_b<side>_1 (to ankle) > paw_b<side>
      hips > tail_0 (root) > ... > tail_3 (tip)
    The body blends from `hips` to `chest` along the back, so the spine can flex; the
    claws follow their paws, and everything on the head follows `head`."""
    coat = "orange"  # one solid red coat all over

    # Layout shared by the skeleton and the mesh.
    sides = {"l": 1, "r": -1}
    spine = [Vector((0, 0.36, 0.3)), Vector((0, 0.06, 0.28)), Vector((0, -0.3, 0.3)),
             Vector((0, -0.47, 0.46)), Vector((0, -0.69, 0.465))]  # rump, mid-back, withers, skull, nose
    ears = {side: (Vector((s * 0.082, -0.47, 0.54)), Vector((s * 0.098, -0.5, 0.345))) for side, s in sides.items()}
    front = {side: [Vector((s * 0.085, -0.25, 0.25)), Vector((s * 0.095, -0.24, 0.13)),
                    Vector((s * 0.09, -0.28, 0.055)), Vector((s * 0.1, -0.36, 0.026))] for side, s in sides.items()}
    hind = {side: [Vector((s * 0.09, 0.28, 0.22)), Vector((s * 0.095, 0.37, 0.11)),
                   Vector((s * 0.095, 0.35, 0.05)), Vector((s * 0.095, 0.27, 0.026))] for side, s in sides.items()}
    tail = [Vector(p) for p in ((0, 0.39, 0.33), (0, 0.5, 0.31), (0, 0.6, 0.29), (0, 0.69, 0.3), (0, 0.75, 0.35))]

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("hips", spine[0], spine[1])
    b.bone("chest", spine[1], spine[2], "hips")
    b.bone("neck", spine[2], spine[3], "chest")
    b.bone("head", spine[3], spine[4], "neck")
    for side, (top, tip) in ears.items():
        b.bone(f"ear_{side}", top, tip, "head")
    for side in sides:
        j = front[side]
        b.bone(f"leg_f{side}_0", j[0], j[1], "chest")
        b.bone(f"leg_f{side}_1", j[1], j[2], f"leg_f{side}_0")
        b.bone(f"paw_f{side}", j[2], j[3], f"leg_f{side}_1")
        j = hind[side]
        b.bone(f"leg_b{side}_0", j[0], j[1], "hips")
        b.bone(f"leg_b{side}_1", j[1], j[2], f"leg_b{side}_0")
        b.bone(f"paw_b{side}", j[2], j[3], f"leg_b{side}_1")
    for k in range(len(tail) - 1):
        b.bone(f"tail_{k}", tail[k], tail[k + 1], "hips" if k == 0 else f"tail_{k - 1}")

    def mark():
        return len(b.bm.verts)

    def since(m):
        """The vertices made since mark() returned m."""
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def skin(m, bone):
        b.weigh(since(m), {bone: 1.0})

    def skin_chain(m, joints, bones):
        """Skins to the nearest bone of a chain, blending across each joint."""
        for v in since(m):
            best = None
            for i, (a, c) in enumerate(zip(joints, joints[1:])):
                d = c - a
                t = min(max((v.co - a).dot(d) / d.length_squared, 0.0), 1.0)
                dist = (v.co - (a + d * t)).length
                if best is None or dist < best[0]:
                    best = (dist, i, t)
            _, i, t = best
            w = {bones[i]: 1.0}
            if t > 0.85 and i + 1 < len(bones):
                k = (t - 0.85) / 0.3
                w = {bones[i]: 1 - k, bones[i + 1]: k}
            elif t < 0.15 and i > 0:
                k = (0.15 - t) / 0.3
                w = {bones[i]: 1 - k, bones[i - 1]: k}
            b.weigh([v], w)

    def oval_tube(sections, seg=8, color=coat):
        """Tube through `sections` of (center, half-width, half-height): an oval cross
        section, widest across X. A half-width of 0 closes it to a point."""
        rings = b.tube([c for c, _, _ in sections], [1.0 if w > 0 else 0.0 for _, w, _ in sections],
                       seg=seg, color=color)
        for ring, (c, w, h) in zip(rings, sections):
            c = b.P @ Vector(c)
            for v in ring:
                d = v.co - c
                v.co = c + Vector((d.x * w, d.y * w, d.z * h))
        return rings

    # Body: a long barrel, deep at the chest (its keel low between the front legs), tucked
    # up under the loins and rounding off over the rump. It follows `hips` behind the
    # middle of the back and `chest` in front of it, blending between.
    m = mark()
    oval_tube([((0, -0.37, 0.31), 0.09, 0.11), ((0, -0.31, 0.27), 0.13, 0.15),
               ((0, -0.18, 0.25), 0.14, 0.16), ((0, -0.02, 0.27), 0.13, 0.13),
               ((0, 0.14, 0.29), 0.12, 0.11), ((0, 0.28, 0.3), 0.125, 0.115),
               ((0, 0.38, 0.3), 0.09, 0.09), ((0, 0.42, 0.3), 0.0, 0.0)], seg=10, color=coat)
    for v in since(m):
        w = smoothstep(-0.08, 0.16, v.co.y)
        b.weigh([v], {"chest": 1 - w, "hips": w})

    # Neck, rising forward out of deep in the chest and on up inside the skull, so it never
    # parts from either as the head turns. It follows `chest` at its root, bends along
    # `neck`, and its upper part (where it meets and runs into the skull) follows `head`.
    m = mark()
    oval_tube([((0, -0.2, 0.28), 0.09, 0.1), ((0, -0.3, 0.3), 0.1, 0.12), ((0, -0.4, 0.38), 0.088, 0.1),
               ((0, -0.46, 0.45), 0.075, 0.08), ((0, -0.5, 0.5), 0.06, 0.06)], seg=8, color=coat)
    root, top = spine[2], spine[3]
    for v in since(m):
        t = (v.co - root).dot(top - root) / (top - root).length_squared
        head = smoothstep(0.55, 0.9, t)
        chest = smoothstep(0.35, 0.0, t)
        b.weigh([v], {k: w for k, w in (("chest", chest), ("neck", 1 - head - chest), ("head", head)) if w > 0})

    # Head: a domed skull, then a long tapering muzzle with a stop at the brow, the lower
    # jaw tucked in under it, and a big black nose at the tip.
    m = mark()
    hc = Vector((0, -0.49, 0.5))
    b.ico(1, 1, loc=hc, scale=(0.085, 0.09, 0.08), color=coat)
    oval_tube([((0, -0.53, 0.5), 0.055, 0.05), ((0, -0.6, 0.48), 0.042, 0.04),
               ((0, -0.67, 0.465), 0.032, 0.03), ((0, -0.69, 0.462), 0.0, 0.0)], seg=8, color=coat)
    oval_tube([((0, -0.52, 0.455), 0.04, 0.025), ((0, -0.6, 0.445), 0.03, 0.02),
               ((0, -0.655, 0.44), 0.0, 0.0)], seg=6, color=coat)
    b.ico(0.02, 1, loc=(0, -0.685, 0.468), scale=(1.1, 0.8, 0.8), color="black")
    b.box((0.05, 0.08, 0.006), (0, -0.62, 0.452), color="dsoil")  # the line of the mouth

    # Eyes: dark and set to the sides of the stop, under a soft brow.
    for s in (-1, 1):
        b.ico(0.016, 1, loc=(s * 0.042, -0.545, 0.525), color="black")
        b.ico(0.004, 0, loc=(s * 0.046, -0.557, 0.533), color="white")
        b.box((0.03, 0.02, 0.012), (s * 0.04, -0.54, 0.545), rot=(0, s * -15, 0), color=coat)
    skin(m, "head")

    # Ears: long soft flaps set high at the back of the skull, hanging past the jaw and
    # turned a little forward. They're hinged at the top, blending into `head` there.
    for side, s in sides.items():
        m = mark()
        flap = [(Vector((s * 0.082, -0.47, 0.54)), 0.03), (Vector((s * 0.096, -0.475, 0.49)), 0.054),
                (Vector((s * 0.102, -0.485, 0.42)), 0.06), (Vector((s * 0.1, -0.495, 0.37)), 0.045),
                (Vector((s * 0.098, -0.5, 0.345)), 0.0)]
        rings = b.tube([p for p, _ in flap], [w for _, w in flap], seg=8, color=coat)
        for ring, (p, w) in zip(rings, flap):
            for v in ring:  # pressed flat against the side of the head
                v.co.x = p.x + (v.co.x - p.x) * 0.016 / max(w, 1e-6)
        for v in since(m):
            w = smoothstep(0.47, 0.53, v.co.z) * 0.8
            b.weigh([v], {f"ear_{side}": 1 - w, "head": w})

    # Legs: short and sturdy. The front ones come out from under the deep chest, bowed in
    # a little at the wrist, their paws turned slightly out; the back ones from muscular
    # thighs, angled back to the hock and then straight down.
    for side, s in sides.items():
        j = front[side]
        m = mark()
        b.tube([j[0], j[1], j[2], (s * 0.095, -0.3, 0.035)], [0.05, 0.04, 0.032, 0.03], seg=6, color=coat)
        skin_chain(m, [j[0] + Vector((0, 0, 0.1))] + j, ["chest", f"leg_f{side}_0", f"leg_f{side}_1", f"paw_f{side}"])
        m = mark()
        b.ico(1, 1, loc=(s * 0.1, -0.31, 0.026), rot=(0, 0, s * -12), scale=(0.042, 0.062, 0.03),
              color=coat, floor=0.0)
        for k in (-1, 0, 1):  # claws
            b.box((0.008, 0.014, 0.009), (s * 0.1 + k * 0.016 - s * k * 0.004, -0.358, 0.01), color="black")
        skin(m, f"paw_f{side}")

        j = hind[side]
        m = mark()
        b.ico(1, 1, loc=(s * 0.085, 0.27, 0.24), scale=(0.06, 0.1, 0.1), color=coat)
        b.tube([j[0], j[1], j[2], (s * 0.095, 0.335, 0.035)], [0.045, 0.032, 0.03, 0.028], seg=6, color=coat)
        skin_chain(m, [j[0] + Vector((0, -0.08, 0.12))] + j, ["hips", f"leg_b{side}_0", f"leg_b{side}_1", f"paw_b{side}"])
        m = mark()
        b.ico(1, 1, loc=(s * 0.095, 0.32, 0.026), scale=(0.04, 0.058, 0.028), color=coat, floor=0.0)
        for k in (-1, 0, 1):
            b.box((0.008, 0.014, 0.009), (s * 0.095 + k * 0.015, 0.272, 0.01), color="black")
        skin(m, f"paw_b{side}")

    # Tail: thin and tapering, sweeping back and a little down from the rump, then curving
    # up at the end.
    m = mark()
    b.tube(tail, [0.034, 0.027, 0.02, 0.013, 0.0], seg=6, color=coat)
    skin_chain(m, [spine[0] + Vector((0, -0.06, 0))] + tail, ["hips"] + [f"tail_{k}" for k in range(len(tail) - 1)])


@asset("scenery")
def ruins_gate(b):
    """An overgrown standing-stone gateway, faces -Y, about 5.1 m wide and 3.9 m tall:
    two pillars of rough pale stone blocks, each with a glowing cyan rune channel
    cracked with light down its front, carry a heavy split lintel and two capstones over
    a 2 m wide opening with corbelled corners. Ivy spills over the top, front and back,
    and trails down the stones on both sides, and flagstones sunk in moss pave the
    threshold, with a carved marker stone and rubble in front."""
    stone = {"lstone": 7, "stone": 1}
    W = 0.35  # how far each pillar stands out from the middle beyond a 1.3 m opening

    def block(x0, x1, z0, z1, y0=-0.42, y1=0.42, rot=(0, 0, 0), color=stone):
        """A rough stone block spanning these ranges, chipped a little at the corners."""
        return b.box((x1 - x0, y1 - y0, z1 - z0), ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2), rot=rot,
                     color=color, cuts=1, jit=0.03)

    # Left pillar: a tall slab in two courses, and an outer stone leaning against it.
    with b.at((-W, 0, 0)):
        block(-1.75, -0.65, 0.0, 1.45)
        block(-1.72, -0.66, 1.45, 2.75, y0=-0.4, y1=0.43)
        block(-2.3, -1.72, 0.0, 2.4, y0=-0.34, y1=0.34, rot=(0, -4, 0))

    # Right pillar: a stack of smaller blocks on the inner side, set slightly in and out,
    # beside a tall outer slab in two courses.
    with b.at((W, 0, 0)):
        for i, (z0, z1) in enumerate(((0.0, 0.62), (0.62, 1.22), (1.22, 1.82), (1.82, 2.32), (2.32, 2.75))):
            d = 0.03 if i % 2 else -0.02
            block(0.64 + d, 1.06, z0, z1, y0=-0.4 - d, y1=0.4)
        block(1.06, 1.95, 0.0, 1.32)
        block(1.08, 1.96, 1.32, 2.75, y0=-0.43, y1=0.41)

    # The lintel, split into two great blocks of slightly different heights, and two
    # capstones laid on top, one tipped a little.
    block(-2.05 - W, 0.08, 2.75, 3.35, y0=-0.46, y1=0.44)
    block(0.08, 2.05 + W, 2.75, 3.32, y0=-0.44, y1=0.46)
    block(-1.85 - W, -0.05, 3.35, 3.85, y0=-0.4, y1=0.38, rot=(0, 2, 0))
    block(0.02, 1.92 + W, 3.33, 3.88, y0=-0.38, y1=0.4, rot=(0, -1.5, 0))

    # Corbels: wedges in the opening's top corners, rounding it off.
    for s in (-1, 1):
        b.box((0.42, 0.78, 0.42), (s * (0.66 + W), 0, 2.72), rot=(0, 45, 0), color=stone, jit=0.02)
        b.box((0.24, 0.76, 0.24), (s * (0.5 + W), 0, 2.72), rot=(0, 45, 0), color=stone, jit=0.02)

    def zigzag(x, z0, z1, wander, y, width, color, glow=False, forks=0):
        """A jagged line up a face (at depth y) from z0 to z1 about x, with forks
        branching off it."""
        n = max(3, int((z1 - z0) / 0.18))
        pts = [Vector((x + (b.rng.uniform(-wander, wander) if 0 < i < n else 0), y, z0 + (z1 - z0) * i / n))
               for i in range(n + 1)]
        for p0, p1 in zip(pts, pts[1:]):
            b.beam(p0, p1, width, 0.012, color=color, glow=glow)
        for _ in range(forks):
            p0 = b.rng.choice(pts[1:-1])
            p1 = p0 + Vector((b.rng.choice((-1, 1)) * wander * 1.2, 0, b.rng.uniform(0.08, 0.2)))
            b.beam(p0, p1, width * 0.8, 0.012, color=color, glow=glow)

    # Rune channels: a dark recess down the front of each pillar holding a glowing cyan
    # seam, crackling with jagged white light.
    for x in (-1.2 - W, 1.5 + W):
        b.box((0.3, 0.06, 2.2), (x, -0.43, 1.42), color="dstone")
        b.box((0.2, 0.04, 2.08), (x, -0.45, 1.42), color="cyan", glow=True)
        zigzag(x, 0.4, 2.44, 0.065, -0.474, 0.034, "white", glow=True, forks=5)

    # Cracks across the stones' faces.
    for x, z0, z1 in ((-0.85 - W, 0.3, 1.2), (-1.55 - W, 1.7, 2.6), (-2.05 - W, 0.4, 1.6), (0.8 + W, 1.3, 2.2),
                      (1.85 + W, 0.2, 1.0), (-1.0, 2.85, 3.3), (1.2, 2.8, 3.25), (0.5, 3.4, 3.8)):
        zigzag(x, z0, z1, 0.07, -0.47 if z0 < 2.75 else -0.48, 0.016, "dstone", forks=1)

    # Threshold: a bed of moss, through the gate and out in front, paved with worn
    # flagstones, some missing.
    moss = {"olive": 3, "grass": 2, "dgrass": 1}
    b.cyl(1.0, 0.95, 0.06, seg=12, loc=(0, -0.75, 0.03), scale=(2.05 + W, 1.55, 1), color=moss, jit=0.02)
    for y in (-2.0, -1.45, -0.9, -0.35, 0.2):
        x = -1.9 - W + b.rng.uniform(0.0, 0.3)
        while x < 1.9 + W:
            w = b.rng.uniform(0.45, 0.75)
            inside = abs(x + w / 2) < 0.6 + W or y < -0.5  # in the opening, or out in front
            ring = ((x + w / 2) / (2.1 + W)) ** 2 + ((y + 0.75) / 1.6) ** 2 < 1.0
            if inside and ring and b.rng.random() < 0.8:
                b.box((w - 0.08, b.rng.uniform(0.42, 0.52), 0.1), (x + w / 2, y + b.rng.uniform(-0.04, 0.04), 0.06),
                      rot=(0, 0, b.rng.uniform(-6, 6)), color={"lstone": 4, "stone": 2}, jit=0.015)
            x += w

    # A marker stone in front, carved with two rows of worn letters.
    with b.at((-1.55 - W, -1.75, 0), (0, 0, 14)):
        b.ico(1, 1, loc=(0, 0, 0.3), scale=(0.55, 0.22, 0.5), color=stone, jit=0.02, floor=0.0)
        for row, z in ((0, 0.5), (1, 0.33)):
            for k in range(4 - row):
                x = -0.24 + k * 0.15 + row * 0.07
                b.beam((x, -0.22, z - 0.05), (x + b.rng.uniform(-0.03, 0.03), -0.22, z + 0.05), 0.022, 0.02, color="dstone")
                b.beam((x - 0.03, -0.22, z + b.rng.uniform(-0.03, 0.04)), (x + 0.04, -0.22, z + b.rng.uniform(-0.03, 0.04)),
                       0.02, 0.02, color="dstone")

    # Rubble: fallen blocks and stones to the right, and pebbles strewn about.
    b.ico(0.42, 1, loc=(2.2 + W, -1.25, 0.22), scale=(1.1, 0.9, 0.8), color=stone, jit=0.07, floor=0.0)
    b.ico(0.28, 1, loc=(2.55 + W, -0.6, 0.12), color=stone, jit=0.05, floor=0.0)
    b.box((0.45, 0.35, 0.3), (1.75 + W, -1.95, 0.13), rot=(4, 0, 25), color=stone, jit=0.03)
    for _ in range(9):
        a = b.rng.uniform(0, 2 * math.pi)
        r = b.rng.uniform(1.9, 2.6)
        b.ico(b.rng.uniform(0.06, 0.12), 0, loc=(math.cos(a) * (r * 1.1 + W), -0.75 + math.sin(a) * r * 0.8, 0.03),
              color=STONE, jit=0.02, floor=0.0)

    # Ivy: leafy masses spilling over the lintel and capstones, vines trailing down the
    # stones from them, front and back, and clumps at the pillars' feet. Each leaf is a
    # low four-sided pyramid, tipped every which way.
    leafy = {"grass": 3, "dgrass": 2, "lgrass": 2}

    def leaf(p, size):
        rot = (b.rng.uniform(-70, 70), b.rng.uniform(-70, 70), b.rng.uniform(0, 360))
        b.cyl(size, 0, size * 0.5, seg=4, loc=p, rot=rot, color=leafy)

    def clump(p, radius, n, size=0.2):
        p = Vector(p)
        for _ in range(n):
            q = p + Vector([b.rng.uniform(-radius, radius) for _ in range(3)]) * 0.8
            q.z = max(q.z, size * 1.2)  # however it tips, no leaf sinks below the ground
            leaf(q, size * b.rng.uniform(0.8, 1.2))

    def vine(top, length, y, lean=0.0):
        """A vine trailing down a face (at depth y: negative the front, positive the
        back) from `top`, a leaf pair every step standing off the face."""
        p = Vector((top[0], y, top[1]))
        out = -0.04 if y < 0 else 0.04
        steps = int(length / 0.14)
        for i in range(steps):
            q = p + Vector((b.rng.uniform(-0.05, 0.05) + lean, 0, -0.14))
            b.beam(p, q, 0.025, 0.025, color="olive")
            for s in (-1, 1):
                if b.rng.random() < 0.85:
                    size = 0.17 * (1.0 - 0.35 * i / steps)
                    leaf(q + Vector((s * size * 0.8, out, b.rng.uniform(-0.03, 0.03))), size)
            p = q

    def masses(x0, x1, z, y, chance=0.8):
        x = x0
        while x < x1:
            if b.rng.random() < chance:
                clump((x, y, z), 0.2, 6)
            x += b.rng.uniform(0.16, 0.28)

    # Front: over the capstones and the lintel's front edge, and trailing down the faces.
    masses(-1.8 - W, -0.1, 3.86, -0.25)
    masses(0.1, 1.85 + W, 3.9, -0.25)
    masses(-1.95 - W, 1.95 + W, 3.36, -0.48)
    for top, length, y, lean in (((-0.72 - W, 2.75), 2.2, -0.47, 0.004), ((-1.62 - W, 2.75), 0.9, -0.47, 0.0),
                                 ((0.62 + W, 2.7), 1.6, -0.45, 0.0), ((1.92 + W, 2.75), 1.3, -0.47, 0.01),
                                 ((-0.3, 3.3), 0.6, -0.49, 0.0), ((1.0, 3.3), 0.5, -0.49, 0.0),
                                 ((-2.2 - W, 2.35), 1.0, -0.38, -0.01)):
        vine(top, length, y, lean)
    # Back: over the capstones' and the lintel's back edges, and down the backs of the
    # pillars.
    masses(-1.8 - W, -0.1, 3.86, 0.25, 0.7)
    masses(0.1, 1.85 + W, 3.9, 0.25, 0.7)
    masses(-1.95 - W, 1.95 + W, 3.34, 0.48)
    for top, length, y, lean in (((-0.8 - W, 2.75), 1.9, 0.47, 0.006), ((-1.5 - W, 2.75), 1.4, 0.47, -0.004),
                                 ((0.75 + W, 2.75), 2.1, 0.45, -0.004), ((1.6 + W, 2.75), 1.1, 0.46, 0.0),
                                 ((-0.6, 3.3), 0.5, 0.49, 0.0), ((0.4, 3.3), 0.7, 0.49, 0.0),
                                 ((1.2, 3.3), 0.45, 0.49, 0.0), ((-2.2 - W, 2.35), 1.3, 0.38, -0.01)):
        vine(top, length, y, lean)
    # Clumps at the feet, front and back (none in the opening, which stays clear to walk
    # through), and out among the flagstones and rubble.
    for p in ((-1.1 - W, -0.55, 0.12), (1.2 + W, -0.55, 0.12), (1.95 + W, -0.55, 0.15),
              (-2.15 - W, -0.45, 0.12), (-1.3 - W, -2.05, 0.08), (2.0 + W, -1.55, 0.1), (1.3, -2.15, 0.05),
              (-1.2 - W, 0.55, 0.12), (1.4 + W, 0.55, 0.12), (-2.3 - W, 0.45, 0.1)):
        clump(p, 0.28, 9, 0.2)


@asset("enemies")
def enemy_lovebird(b):
    """Rosy-faced (peach-faced) lovebird in flight, faces -Y, life size: 0.18 m from beak
    to tail tip and 0.37 m across its spread wings, with its origin at the middle of its
    body (hover it in game). A stocky bright green bird with a big round head, a red
    forehead fading to salmon-pink cheeks and throat, a white ring round each dark eye
    and a pale hooked beak. Its rump is blue. Its wings are spread wide and flat, every
    flight feather its own piece: green and blue coverts over green-and-blue secondaries
    and grey-brown primaries fanning out to the tip. Its short tail is a fan of green and
    blue feathers, and its grey-brown feet hang under its belly.

    Rigged for a flying animation (rest pose as modeled, wings spread level). Sides are
    its own: l is +X.
      body (root, at the middle of the body) > head
      body > wing_<side>_0 (shoulder to elbow) > wing_<side>_1 (to the wrist) > wing_<side>_2 (to the tip of the hand)
      body > tail_0 (root) > tail_1 (tip)
      body > leg_<side> (hip to ankle)
    Each feather follows the bone it grows from, blended across the joint when it grows
    near one, so the wing folds and flaps without gaps. The tail feathers bend from
    tail_0 into tail_1, so spreading or bending the tail curls them smoothly."""
    S = 0.01  # laid out in centimeters
    sides = {"l": 1, "r": -1}

    def cm(*p):
        return Vector(p) * S

    # Wing joints (left side; the right mirrors in X): shoulder, elbow, wrist, hand tip.
    wing = [Vector((2.0, -0.8, 1.4)), Vector((5.0, 0.0, 1.7)), Vector((8.5, -1.0, 1.8)), Vector((11.0, -0.3, 1.8))]
    tail = [Vector((0, 5.0, -0.4)), Vector((0, 7.5, -0.8)), Vector((0, 11.5, -1.3))]
    hips = {side: (Vector((s * 1.0, -0.8, -1.6)), Vector((s * 1.1, -1.8, -3.7))) for side, s in sides.items()}
    head_c = Vector((0, -5.2, 1.5))

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("body", cm(0, 0, 0), cm(0, -3, 0.4))
    b.bone("head", cm(0, -3.6, 0.8), cm(0, -7.0, 1.9), "body")
    for side, s in sides.items():
        j = [cm(p.x * s, p.y, p.z) for p in wing]
        b.bone(f"wing_{side}_0", j[0], j[1], "body")
        b.bone(f"wing_{side}_1", j[1], j[2], f"wing_{side}_0")
        b.bone(f"wing_{side}_2", j[2], j[3], f"wing_{side}_1")
    b.bone("tail_0", cm(*tail[0]), cm(*tail[1]), "body")
    b.bone("tail_1", cm(*tail[1]), cm(*tail[2]), "tail_0")
    for side, (hip, ankle) in hips.items():
        b.bone(f"leg_{side}", cm(*hip), cm(*ankle), "body")
    b.P = M(scale=S)  # the geometry is laid out in centimeters too

    def mark():
        return len(b.bm.verts)

    def since(m):
        """The vertices made since mark() returned m."""
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def local(f):
        """A face's center in the centimeter layout."""
        return f.calc_center_median() / S

    def oval_tube(sections, seg=8, color="toxic"):
        """Tube through `sections` of (center, half-width, half-height): an oval cross
        section, widest across X. A half-width of 0 closes it to a point."""
        rings = b.tube([c for c, _, _ in sections], [1.0 if w > 0 else 0.0 for _, w, _ in sections],
                       seg=seg, color=color)
        for ring, (c, w, h) in zip(rings, sections):
            c = b.P @ Vector(c)
            for v in ring:
                d = v.co - c
                v.co = c + Vector((d.x * w, d.y * w, d.z * h))
        return rings

    def feather(root, u, length, width, color, thick=0.1, droop=0.2):
        """A flat feather from `root` along the unit vector `u`, lying in the plane of u
        and the horizontal (its flat side up), rounded at the tip and drooping a little
        toward it. Returns its vertices."""
        root, u = Vector(root), Vector(u).normalized()
        v = u.cross(Vector((0, 0, 1)))
        if v.length < 1e-6:
            v = Vector((1, 0, 0))
        v.normalize()
        n = v.cross(u)
        if n.z < 0:
            n = -n
        outline = [(0, -0.3), (0.5, -0.5), (0.94, -0.26), (0.94, 0.26), (0.5, 0.5), (0, 0.3)]
        top = [root + u * length * a + v * width * c - n * droop * a * a for a, c in outline]
        coords = top + [p - n * thick for p in top]
        k = len(outline)
        faces = [tuple(range(k)), tuple(range(2 * k - 1, k - 1, -1))]
        faces += [(i, (i + 1) % k, k + (i + 1) % k, k + i) for i in range(k)]
        return b.poly(coords, faces, color=color)

    # Body: a plump egg, deepest at the breast, tapering back to the rump and running
    # forward up into the head. Green all over, with a blue rump above the tail and the
    # salmon pink of the throat spilling onto the upper breast. It follows `body`, and
    # its front, inside the neck, blends into `head`.
    def body_color(f):
        c = local(f)
        if c.y > 3.0 and c.z > 0.2:
            return "cyan"
        if c.y < -2.6 and c.z < 1.0:
            return "flesh"
        return {"toxic": 8, "lgrass": 1}
    m = mark()
    oval_tube([((0, 6.0, -0.4), 0.4, 0.35), ((0, 5.6, -0.35), 0.9, 0.8), ((0, 4.3, -0.2), 1.8, 1.6),
               ((0, 2.4, -0.1), 2.5, 2.4), ((0, 0.0, 0.0), 2.8, 2.8), ((0, -2.4, 0.3), 2.6, 2.7),
               ((0, -3.9, 0.9), 2.3, 2.4), ((0, -4.8, 1.3), 0.0, 0.0)], seg=10, color=body_color)
    for v in since(m):
        w = smoothstep(-3.0, -4.4, v.co.y / S)
        b.weigh([v], {k: x for k, x in (("body", 1 - w), ("head", w)) if x > 0})

    # Head: big and round. A red forehead and fore-crown, salmon-pink cheeks and throat,
    # green behind; a white ring round each dark eye; a pale hooked beak.
    def head_color(f):
        c = local(f) - head_c
        if c.y < -0.3 and c.z > 0.3 or c.y < -1.2 and c.z > -0.2:
            return "orange"
        if c.y < 0.6 and c.z <= 0.3:
            return "flesh"
        return {"toxic": 8, "lgrass": 1}
    m = mark()
    def on_head(x, y, z):
        return tuple(head_c + Vector((x, y, z)))
    b.ico(1, 2, loc=head_c, scale=(2.3, 2.4, 2.3), color=head_color)
    for s in (-1, 1):
        b.ico(0.72, 1, loc=on_head(s * 1.9, -0.95, 0.55), scale=(0.35, 1, 1), color="white")
        b.ico(0.5, 1, loc=on_head(s * 2.05, -1.0, 0.55), scale=(0.5, 1, 1), color="black")
        b.ico(0.13, 0, loc=on_head(s * 2.2, -1.25, 0.75), color="white")
    oval_tube([(on_head(0, -1.6, 0.4), 0.85, 0.95), (on_head(0, -2.5, 0.1), 0.7, 0.75),
               (on_head(0, -3.1, -0.6), 0.45, 0.5), (on_head(0, -3.0, -1.4), 0.2, 0.2),
               (on_head(0, -2.7, -1.7), 0.0, 0.0)], seg=6, color="bone")
    oval_tube([(on_head(0, -1.4, -0.9), 0.75, 0.6), (on_head(0, -2.3, -1.0), 0.5, 0.4),
               (on_head(0, -2.6, -0.8), 0.0, 0.0)], seg=6, color="bone")
    b.weigh(since(m), {"head": 1.0})

    # Tail: a blue upper-tail covert over a short fan of eight feathers, green in the
    # middle and blue at the sides, sloping back and a little down. Each feather bends
    # from `tail_0` into `tail_1` along its length.
    m = mark()
    oval_tube([((0, 3.4, 0.6), 1.6, 1.0), ((0, 5.4, 0.2), 1.3, 0.6), ((0, 7.2, -0.3), 0.8, 0.3),
               ((0, 8.2, -0.6), 0.0, 0.0)], seg=8, color="cyan")
    oval_tube([((0, 3.6, -1.2), 1.4, 0.9), ((0, 5.6, -1.0), 1.1, 0.5), ((0, 7.0, -1.1), 0.0, 0.0)],
              seg=8, color="toxic")
    fan = 8
    for k in range(fan):
        x = (k + 0.5) / fan * 2 - 1  # -1 at the right edge to 1 at the left
        a = math.radians(24 * x)
        u = Vector((math.sin(a), math.cos(a), -0.12))
        length = 6.6 - 1.2 * abs(x)
        root = tail[0] + Vector((x * 0.6, 0, -0.04 * abs(x)))
        color = "toxic" if abs(x) < 0.3 else ("cyan" if abs(x) < 0.8 else {"cyan": 1, "lgrass": 1})
        feather(root, u, length, 1.5, color, droop=0.4)
    for v in since(m):
        y = v.co.y / S
        w1 = smoothstep(6.6, 8.6, y)
        w0 = smoothstep(3.8, 5.2, y) - w1
        b.weigh([v], {k: x for k, x in (("body", 1 - w0 - w1), ("tail_0", w0), ("tail_1", w1)) if x > 0})

    # Wings, spread wide and level. A slim leading edge runs out along the bones, and
    # under rows of green and blue coverts the flight feathers fan out behind it: the
    # secondaries along the forearm, green shading to blue toward the wrist, and the long
    # grey-brown primaries from the hand, swinging round from back to out to make the tip.
    def chain_point(p):
        """A point on the wing's bones: 0 is the shoulder, 1 the elbow, 2 the wrist, 3 the tip."""
        i = min(int(p), 2)
        return i, p - i, wing[i].lerp(wing[i + 1], p - i)

    def wing_weights(side, i, t):
        bones = [f"wing_{side}_{k}" for k in range(3)]
        prev = bones[i - 1] if i > 0 else "body"
        if t > 0.8 and i < 2:
            k = (t - 0.8) / 0.4
            return {bones[i]: 1 - k, bones[i + 1]: k}
        if t < 0.2:
            k = (0.2 - t) / 0.4
            return {bones[i]: 1 - k, prev: k}
        return {bones[i]: 1.0}

    primary_len = [6.0, 6.4, 6.8, 7.1, 7.4, 7.6, 7.6, 7.3, 6.8]
    for side, s in sides.items():
        def grow(p, angle, length, width, color, lift=0.0, droop=0.2):
            """A feather at `p` along the bones, `angle` degrees round from straight back
            toward the tip, skinned to the bones at its root."""
            i, t, root = chain_point(p)
            a = math.radians(angle)
            m = mark()
            feather(Vector((root.x * s, root.y, root.z + lift)), (s * math.sin(a), math.cos(a), 0),
                    length, width, color, droop=droop)
            b.weigh(since(m), wing_weights(side, i, t))

        # The leading edge, from inside the body's shoulder out to the hand's tip, skinned
        # to the nearest bone and blended across each joint.
        m = mark()
        pts = [Vector((0.8, -0.6, 1.2))] + wing
        oval_tube([((p.x * s, p.y, p.z), r, r * 0.5) for p, r in
                   zip(pts, (1.1, 0.8, 0.55, 0.4, 0.0))], seg=6, color="toxic")
        joints = [cm(p.x * s, p.y, p.z) for p in pts]
        bones = ["body"] + [f"wing_{side}_{k}" for k in range(3)]
        for v in since(m):
            best = None
            for i, (a, c) in enumerate(zip(joints, joints[1:])):
                d = c - a
                t = min(max((v.co - a).dot(d) / d.length_squared, 0.0), 1.0)
                dist = (v.co - (a + d * t)).length
                if best is None or dist < best[0]:
                    best = (dist, i, t)
            _, i, t = best
            w = {bones[i]: 1.0}
            if t > 0.8 and i + 1 < len(bones):
                k = (t - 0.8) / 0.4
                w = {bones[i]: 1 - k, bones[i + 1]: k}
            elif t < 0.2 and i > 0:
                k = (0.2 - t) / 0.4
                w = {bones[i]: 1 - k, bones[i - 1]: k}
            b.weigh([v], w)

        # Flight feathers, outermost (lowest) first so each lies over the one beyond it.
        for k in range(9):
            q = 8 - k
            grow(2.0 + 0.98 * q / 8, 18 + 64 * q / 8, primary_len[q], 1.6,
                 {"lstone": 2, "sand": 2, "lsand": 1}, lift=-0.05 - 0.03 * k, droop=0.35)
        for k in range(9):
            q = 8 - k
            x = q / 8
            color = "toxic" if x < 0.35 else ({"toxic": 1, "cyan": 1} if x < 0.7 else {"cyan": 2, "lgrass": 1})
            grow(0.35 + 1.6 * x, -6 + 18 * x, 4.6 + 0.8 * x, 1.8, color, lift=-0.1 - 0.03 * k)
        # Coverts over the bases of the flight feathers: greater coverts and primary
        # coverts, then a short row of lesser coverts along the front of the arm.
        for k in range(6):
            x = k / 5
            grow(2.05 + 0.85 * x, 22 + 45 * x, 3.3, 1.5, {"toxic": 2, "cyan": 1}, lift=0.14, droop=0.15)
        for k in range(9):
            x = k / 8
            grow(0.4 + 1.55 * x, -4 + 16 * x, 2.9, 1.6, {"toxic": 3, "cyan": 1, "lgrass": 1}, lift=0.2, droop=0.15)
        for k in range(7):
            x = k / 6
            grow(0.5 + 2.2 * x, -2 + 30 * x, 1.8, 1.5, {"toxic": 4, "lgrass": 1}, lift=0.3, droop=0.1)

    # Legs: green feathered thighs tucked into the belly, and short grey-brown legs
    # hanging down and a little forward, each with two toes forward and two back, curled.
    for side, s in sides.items():
        hip, ankle = hips[side]
        m = mark()
        b.ico(0.9, 1, loc=(s * 1.1, -0.7, -2.0), scale=(0.9, 1.2, 1), color="toxic")
        b.tube([hip + Vector((0, 0, 0.3)), hip.lerp(ankle, 0.5), ankle], [0.4, 0.3, 0.3], seg=5, color="lwood")
        for dx, dy, dz in ((0.35, -1.3, -0.3), (-0.15, -1.25, -0.35), (0.4, 1.0, -0.4), (-0.1, 1.05, -0.3)):
            toe = ankle + Vector((s * dx, dy, dz))
            mid = ankle.lerp(toe, 0.55) + Vector((0, 0, 0.2))
            b.tube([ankle, mid, toe, toe + Vector((0, 0, -0.35))], [0.22, 0.18, 0.12, 0.0], seg=4,
                   color="lwood")
        for v in since(m):
            w = smoothstep(-1.9, -2.6, v.co.z / S)
            b.weigh([v], {k: x for k, x in (("body", 1 - w), (f"leg_{side}", w)) if x > 0})



@asset("enemies")
def enemy_treant(b):
    """A little treant, faces -Y, about 1.75 m tall to the tips of its sprouts: a hollow
    stump of a body that is all head, its front a mask of pale cracked planks with big
    glowing orange eyes under scowling brows and a wide glowing grin of jagged plank
    teeth. The planks rise above its brow into a broken crown, the hollow is full of moss
    with three leafy sprouts and a little white flower growing out of it, and a vine
    trails down one cheek. Behind, it's rough dark bark with moss hanging over the top of
    its back in thick fingers and mossy ribs down its round belly. Long knotty arms hang
    from its sides to big hands with four hooked pale claws each, mossy cuffs round the
    wrists and vines wound up the forearms; it squats on short bowed legs with mossy
    ankles and spiked toes.

    Rigged for animation (rest pose as modeled, arms hanging). Sides are its own: l is +X.
      body (root, up through the stump) > sprout_<k> (k = 0 centre, 1 at -X, 2 at +X)
      body > arm_<side>_0 (shoulder to elbow) > arm_<side>_1 (to the wrist) > hand_<side>
           > claw_<side>_<k> (k = 0 to 2 from the outside in, 3 the thumb)
      body > leg_<side>_0 (hip to knee) > leg_<side>_1 (to the ankle) > foot_<side>
    The stump, its face, crown and moss follow `body`; each sprout and its leaves follow
    their bone, blending into `body` at the root. Limbs blend across their joints."""
    bark = {"wood": 3, "dbark": 2}
    face = {"lwood": 5, "sand": 1}
    moss = {"olive": 3, "grass": 2, "lgrass": 1}
    leafc = {"toxic": 3, "lgrass": 1}
    claw = {"lwood": 3, "sand": 1}
    sides = {"l": 1, "r": -1}

    # The stump: an oval lathe, narrow at the chin and widening to the crown.
    DY = 0.82  # depth over width
    prof = [(0.0, 0.37), (0.17, 0.375), (0.27, 0.42), (0.33, 0.52), (0.355, 0.68), (0.37, 0.86),
            (0.385, 1.05), (0.4, 1.22), (0.41, 1.36), (0.36, 1.37), (0.0, 1.3)]

    def R(z):
        for (r0, z0), (r1, z1) in zip(prof[1:], prof[2:9]):
            if z <= z1:
                return r0 + (r1 - r0) * max(z - z0, 0) / (z1 - z0)
        return prof[8][0]

    def surf(a, z, off=0.0):
        """The point on the stump at angle a (degrees from -Y toward +X), height z,
        `off` out from its surface."""
        r, s, c = R(z), math.sin(math.radians(a)), math.cos(math.radians(a))
        return Vector((r * s, -r * DY * c, z)) + normal(a) * off

    def normal(a):
        s, c = math.sin(math.radians(a)), math.cos(math.radians(a))
        return Vector((s, -c / DY, 0)).normalized()

    # Layout shared by the skeleton and the mesh.
    arm = {side: [Vector((s * 0.33, 0.02, 1.0)), Vector((s * 0.62, 0.06, 0.82)),
                  Vector((s * 0.7, -0.1, 0.52)), Vector((s * 0.72, -0.16, 0.42))] for side, s in sides.items()}
    leg = {side: [Vector((s * 0.17, 0.03, 0.46)), Vector((s * 0.27, -0.04, 0.26)),
                  Vector((s * 0.29, 0.0, 0.11)), Vector((s * 0.3, -0.12, 0.05))] for side, s in sides.items()}
    sprouts = [[Vector(p) for p in ((0.0, 0.02, 1.3), (0.02, 0.0, 1.5), (0.06, 0.04, 1.75))],
               [Vector(p) for p in ((-0.3, 0.0, 1.32), (-0.42, -0.02, 1.42), (-0.6, -0.02, 1.5))],
               [Vector(p) for p in ((0.3, 0.04, 1.32), (0.4, 0.04, 1.5), (0.58, 0.06, 1.62))]]

    def claw_path(side, k):
        s, h = sides[side], arm[side][3]
        if k == 3:  # the thumb, on the inside, hooking forward and in
            p = h + Vector((-s * 0.07, -0.06, -0.02))
            return [p, p + Vector((-s * 0.06, -0.08, -0.06)), p + Vector((-s * 0.08, -0.15, -0.16)),
                    p + Vector((-s * 0.06, -0.15, -0.26))]
        o = 1 - k  # 1 outside, 0 middle, -1 inside
        p = h + Vector((s * 0.06 * o, -0.05, -0.06))
        dx, fl = s * 0.07 * o, s * 0.05  # fanned out, and all flaring outward
        return [p, p + Vector((dx * 0.7 + fl * 0.4, -0.09, -0.07)), p + Vector((dx * 1.4 + fl, -0.14, -0.21)),
                p + Vector((dx * 1.8 + fl * 1.4, -0.1, -0.36)), p + Vector((dx * 1.7 + fl, 0.0, -0.47 + 0.04 * abs(o)))]

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("body", (0, 0, 0.42), (0, 0, 1.25))
    for k, sp in enumerate(sprouts):
        b.bone(f"sprout_{k}", sp[0], sp[-1], "body")
    for side in sides:
        j = arm[side]
        b.bone(f"arm_{side}_0", j[0], j[1], "body")
        b.bone(f"arm_{side}_1", j[1], j[2], f"arm_{side}_0")
        b.bone(f"hand_{side}", j[2], j[3], f"arm_{side}_1")
        for k in range(4):
            c = claw_path(side, k)
            b.bone(f"claw_{side}_{k}", c[0], c[-1], f"hand_{side}")
        j = leg[side]
        b.bone(f"leg_{side}_0", j[0], j[1], "body")
        b.bone(f"leg_{side}_1", j[1], j[2], f"leg_{side}_0")
        b.bone(f"foot_{side}", j[2], j[3], f"leg_{side}_1")

    def mark():
        return len(b.bm.verts)

    def since(m):
        """The vertices made since mark() returned m."""
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def skin(m, bone):
        b.weigh(since(m), {bone: 1.0})

    def skin_chain(m, joints, bones):
        """Skins to the nearest bone of a chain, blending across each joint."""
        for v in since(m):
            best = None
            for i, (a, c) in enumerate(zip(joints, joints[1:])):
                d = c - a
                t = min(max((v.co - a).dot(d) / d.length_squared, 0.0), 1.0)
                dist = (v.co - (a + d * t)).length
                if best is None or dist < best[0]:
                    best = (dist, i, t)
            _, i, t = best
            w = {bones[i]: 1.0}
            if t > 0.85 and i + 1 < len(bones):
                k = (t - 0.85) / 0.3
                w = {bones[i]: 1 - k, bones[i + 1]: k}
            elif t < 0.15 and i > 0:
                k = (0.15 - t) / 0.3
                w = {bones[i]: 1 - k, bones[i - 1]: k}
            b.weigh([v], w)

    def plank(p, up, out, w, th, cut_top=0.0, cut_bot=0.0, color=face, glow=False):
        """A board from p along `up` (its length), `w` wide across and `th` thick toward
        `out`, sunk a little into what it lies on. cut_top / cut_bot drop one corner of its
        top / raise one of its bottom, by their size, on the side their sign picks, so the
        ends look snapped off."""
        length = up.length
        u = up.normalized()
        n = (out - u * out.dot(u)).normalized()
        t = u.cross(n)
        coords = []
        for z, cut in ((0.0, cut_bot), (length, -cut_top)):
            for s, d in ((-1, -0.3), (1, -0.3), (1, 1), (-1, 1)):
                dz = cut if (s > 0) == (cut > 0) else 0.0
                coords.append(p + t * s * w / 2 + n * d * th + u * (z + dz))
        return b.poly(coords, [(0, 1, 2, 3), (7, 6, 5, 4), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3),
                               (3, 7, 4, 0)], color=color, glow=glow)

    def leaf(p, d, length, width, color=leafc):
        """A leaf from p pointing along d, folded a little along its midrib."""
        d = Vector(d).normalized()
        side = d.cross(Vector((0, 0, 1)))
        side = side.normalized() if side.length > 1e-3 else Vector((1, 0, 0))
        n = side.cross(d)
        if n.z < 0:
            n = -n
        p = Vector(p)
        outline = [(0, 0, 0), (0.35, 0.5, -0.15), (0.75, 0.38, -0.1), (1, 0, 0), (0.75, -0.38, -0.1),
                   (0.35, -0.5, -0.15)]
        pts = [p + d * (a * length) + side * (c * width) + n * (e * width) for a, c, e in outline]
        coords = pts + [q - n * 0.006 for q in pts]
        faces = [(0, 1, 2, 3), (0, 3, 4, 5), (9, 8, 7, 6), (11, 10, 9, 6)]
        faces += [(i, i + 6, (i + 1) % 6 + 6, (i + 1) % 6) for i in range(6)]
        return b.poly(coords, faces, color=color)

    def sprig(p, d, n, length, rng_spread=40):
        """A short stem from p along d with n leaves fanned at its end."""
        p, d = Vector(p), Vector(d).normalized()
        tip = p + d * length
        b.limb(p, tip, 0.012, 0.007, 4, "grass")
        for k in range(n):
            a = math.radians((k - (n - 1) / 2) * rng_spread)
            side = d.cross(Vector((0, 0, 1)))
            side = side.normalized() if side.length > 1e-3 else Vector((1, 0, 0))
            ld = (d * math.cos(a) + side * math.sin(a) + Vector((0, 0, 0.3))).normalized()
            leaf(tip, ld, 0.12 * b.rng.uniform(0.85, 1.15), 0.075)

    # ---- The stump, with everything on it following `body` ----
    m = mark()
    b.lathe(prof, seg=16, scale=(1, DY, 1), color=lambda f: (moss if f.normal.z > 0.5 else bark), jit=0.008)

    # Bark ribs round the back, mossy over the round belly.
    for a in range(108, 253, 12):
        a += b.rng.uniform(-3, 3)
        z0, z1 = 0.44 + b.rng.uniform(0, 0.06), 1.1 + b.rng.uniform(0, 0.12)
        pts = [surf(a, z0 + (z1 - z0) * t, 0.005) for t in (0, 0.25, 0.5, 0.75, 1)]
        b.tube(pts, [0.012, 0.026, 0.03, 0.026, 0.012], seg=4,
               color=moss if abs(a - 180) < 50 else {"dbark": 1, "olive": 1})

    # Moss hanging over the top of the back in thick fingers.
    b.ico(1, 1, loc=surf(180, 1.3, -0.04), scale=(0.3, 0.12, 0.1), color=moss, jit=0.01)
    for a in (138, 153, 167, 181, 195, 209, 223):
        z1 = b.rng.uniform(0.88, 1.06)
        pts = [surf(a, 1.36 + 0.02, -0.02)] + [surf(a + b.rng.uniform(-3, 3), 1.36 - (1.36 - z1) * t, 0.03)
                                             for t in (0.3, 0.65, 1.0)] + [surf(a, z1 - 0.04, 0.01)]
        b.tube(pts, [0.055, 0.06, 0.055, 0.045, 0.0], seg=6, color=moss)

    # A broken crown of bark shards round the back and sides of the rim.
    for a in range(96, 265, 13):
        a += b.rng.uniform(-3, 3)
        z0 = 1.12 + b.rng.uniform(0, 0.06)
        top = 1.42 + b.rng.uniform(0.0, 0.16)
        p0 = surf(a, z0)
        lean = normal(a) * 0.05
        plank(p0, Vector((0, 0, top - z0)) + lean, normal(a), 0.13, 0.045,
              cut_top=b.rng.choice((-1, 1)) * b.rng.uniform(0.04, 0.12), color={"wood": 2, "dbark": 1, "lwood": 1})

    # The face: columns of pale planks, broken across by the grin and by cracks, rising
    # above the brow into jagged points. The grin glows in the gaps between its teeth.
    mouth_half = 46
    for a in (-82, -64, -45, -27, -9, 9, 27, 45, 64, 82):
        a += b.rng.uniform(-1.5, 1.5)
        w = R(0.9) * math.radians(18) * 1.06
        out = normal(a)
        chin = 0.42 if abs(a) < 50 else 0.5 + (abs(a) - 50) * 0.004
        top = 1.36 + b.rng.uniform(0.04, 0.22) + (0.06 if abs(abs(a) - 27) < 5 else 0)
        crack = b.rng.uniform(0.98, 1.12)

        def run(z0, z1, ct=0.0, cb=0.0, a=a, w=w, out=out):
            p0, p1 = surf(a, z0), surf(a, min(z1, 1.36))
            up = p1 - p0
            if z1 > 1.36:
                up += Vector((0, 0, z1 - 1.36)) + out * 0.04
            plank(p0, up, out, w, 0.04, ct, cb)

        if abs(a) <= mouth_half:
            lo = 0.6 + 0.000022 * a * a  # the grin curls up at its corners
            hi = lo + 0.085 - 0.00001 * a * a
            run(chin, lo, ct=b.rng.choice((-1, 1)) * b.rng.uniform(0.01, 0.035))
            run(hi, crack, cb=b.rng.choice((-1, 1)) * b.rng.uniform(0.01, 0.03))
            p0 = surf(a, lo - 0.02, 0.012)
            plank(p0, surf(a, hi + 0.02, 0.012) - p0, out, w * 1.08, 0.012, color="orange", glow=True)
            # A jagged tooth down from above and another up from below, off to either side.
            for da, z0, z1 in ((-4, hi + 0.01, hi - 0.045), (5, lo - 0.01, lo + 0.04)):
                p0, p1 = surf(a + da, z0, 0.03), surf(a + da + b.rng.uniform(-2, 2), z1, 0.03)
                b.limb(p0, p1, 0.024, 0.0, 4, face)
        else:
            run(chin, crack)
        run(crack + 0.012, top, ct=b.rng.choice((-1, 1)) * b.rng.uniform(0.04, 0.12))

    # Eyes: deep dark sockets, each with a big glowing orb and a hot yellow core, under a
    # heavy brow plank slanting down toward the middle in a scowl.
    for s in (-1, 1):
        a, z = s * 23, 0.88
        n = normal(a)
        b.ico(1, 1, loc=surf(a, z, 0.03), rot=(0, 0, a), scale=(0.105, 0.045, 0.095), color="dsoil")
        b.ico(0.074, 1, loc=surf(a, z, 0.045), color="orange", glow=True)
        b.ico(0.036, 1, loc=surf(a, z, 0.1) + Vector((0, 0, 0.005)), color="yellow", glow=True)
        p0 = surf(s * 44, z + 0.15, 0.045)
        p1 = surf(s * 6, z + 0.06, 0.055)
        b.beam(p0, p1, 0.06, color=face)
        p0 = surf(s * 42, z - 0.1, 0.04)
        p1 = surf(s * 7, z - 0.09, 0.045)
        b.beam(p0, p1, 0.04, color=face)

    # Moss on the cheeks and round the rim, a vine trailing down its left cheek, and the
    # mossy hollow at the top.
    for a, z, sc in ((-58, 1.22, 0.08), (55, 1.0, 0.07), (70, 0.78, 0.06), (-66, 0.66, 0.05), (34, 1.32, 0.06)):
        b.ico(1, 1, loc=surf(a, z, 0.03), rot=(0, 0, a), scale=(sc, sc * 0.4, sc * 0.8), color=moss, jit=0.01)
    vine = [surf(a, z, 0.05) for a, z in ((58, 1.38), (66, 1.2), (74, 1.02), (70, 0.84), (60, 0.66), (64, 0.5))]
    b.tube(vine, [0.022] * 5 + [0.0], seg=5, color="grass")
    sprig(surf(66, 1.2, 0.06), normal(66) + Vector((0, 0, 0.6)), 2, 0.06)
    sprig(surf(-96, 1.25, 0.04), normal(-96) + Vector((0, 0, 0.8)), 2, 0.06)
    b.ico(1, 1, loc=(0, 0, 1.33), scale=(0.34, 0.27, 0.09), color=moss, jit=0.012)

    # A little white flower on the moss.
    fc = Vector((-0.06, -0.2, 1.38))
    for k in range(5):
        a = 2 * math.pi * k / 5
        b.ico(1, 0, loc=fc + Vector((math.cos(a), math.sin(a), 0)) * 0.025, scale=(0.022, 0.022, 0.008),
              color="white")
    b.ico(0.012, 0, loc=fc + Vector((0, 0, 0.008)), color="yellow")
    skin(m, "body")

    # ---- Sprouts: leafy stems out of the hollow, bending from their roots ----
    for k, sp in enumerate(sprouts):
        m = mark()
        b.tube(sp, [0.018, 0.014, 0.006], seg=5, color="grass")
        tip = sp[-1]
        n_leaves = 6 if k == 0 else 4
        for i in range(n_leaves):
            t = 0.35 + 0.65 * i / (n_leaves - 1)
            seg = min(int(t * 2), 1)
            p = sp[seg].lerp(sp[seg + 1], t * 2 - seg)
            d = (sp[-1] - sp[0]).normalized()
            ang = math.radians(i * 137.5)
            out = Vector((math.cos(ang), math.sin(ang), 0))
            out = (out - d * out.dot(d)).normalized()
            ld = (out + d * 0.55).normalized()
            size = 1.25 if k == 0 else 1.0
            b.limb(p, p + ld * 0.04, 0.006, 0.004, 3, "grass")
            leaf(p + ld * 0.04, ld, 0.17 * size * b.rng.uniform(0.85, 1.1), 0.11 * size)
        leaf(tip, (tip - sp[1]).normalized() + Vector((0, -0.2, 0)), 0.18, 0.11)
        root = sp[0]
        for v in since(m):
            w = smoothstep(0.02, 0.12, (v.co - root).length)
            b.weigh([v], {k2: x for k2, x in (("body", 1 - w), (f"sprout_{k}", w)) if x > 0})

    # ---- Arms: long and knotty, from the sides of the stump ----
    for side, s in sides.items():
        j = arm[side]
        m = mark()
        b.ico(1, 1, loc=j[0] + Vector((s * 0.04, 0, 0.01)), scale=(0.1, 0.1, 0.11), color=bark, jit=0.01)
        b.tube([j[0], j[0].lerp(j[1], 0.5) + Vector((0, 0, 0.02)), j[1]], [0.09, 0.085, 0.07], seg=7, color=bark)
        b.ico(1, 1, loc=j[1], scale=(0.085, 0.08, 0.08), color=bark, jit=0.012)  # knobbly elbow
        b.tube([j[1], j[1].lerp(j[2], 0.5), j[2], j[3]], [0.07, 0.065, 0.075, 0.07], seg=7, color=bark)
        # A mossy cuff at the wrist and another at the shoulder, with a few leaves.
        d = (j[2] - j[1]).normalized()
        b.limb(j[2] - d * 0.07, j[2] + d * 0.02, 0.095, 0.1, 8, moss)
        b.limb(j[0] + (j[1] - j[0]) * 0.32, j[0] + (j[1] - j[0]) * 0.45, 0.1, 0.09, 8, moss)
        sprig(j[2] - d * 0.03 + Vector((s * 0.08, 0, 0.02)), Vector((s * 1, -0.3, 0.9)), 2, 0.05)
        # A vine wound up the forearm.
        pts = []
        for i in range(9):
            t = i / 8
            c = j[1].lerp(j[2], t)
            side_v = d.cross(Vector((0, 1, 0))).normalized()
            up_v = d.cross(side_v)
            a = t * 2.4 * math.pi
            pts.append(c + (side_v * math.cos(a) + up_v * math.sin(a)) * 0.072)
        b.tube(pts, [0.016] * 8 + [0.0], seg=4, color="grass")
        # The hand: a gnarled knot the claws grow out of.
        b.ico(1, 1, loc=j[3] + Vector((0, -0.01, -0.02)), scale=(0.12, 0.12, 0.1), color=bark, jit=0.012)
        skin_chain(m, [j[0] - Vector((s * 0.15, 0, 0))] + j, ["body", f"arm_{side}_0", f"arm_{side}_1", f"hand_{side}"])
        # Claws: long pale hooks, knobbled at the knuckle.
        for k in range(4):
            c = claw_path(side, k)
            m = mark()
            b.ico(0.055 if k < 3 else 0.045, 1, loc=c[0], color=bark)
            radii = ([0.05, 0.045, 0.036, 0.02, 0.0] if k < 3 else [0.04, 0.034, 0.022, 0.0])
            b.tube(c, radii, seg=6, color=claw)
            skin(m, f"claw_{side}_{k}")

    # ---- Legs: short and bowed, with mossy ankles and spiked toes ----
    for side, s in sides.items():
        j = leg[side]
        m = mark()
        b.tube([j[0] + Vector((0, 0, 0.06)), j[0], j[1]], [0.09, 0.095, 0.075], seg=7, color=bark)
        b.ico(1, 1, loc=j[1], scale=(0.08, 0.08, 0.075), color=bark, jit=0.01)  # knee
        b.tube([j[1], j[2], j[2] - Vector((0, 0, 0.04))], [0.072, 0.075, 0.08], seg=7, color=bark)
        b.limb(j[2] - Vector((0, 0, 0.02)), j[2] + Vector((0, 0, 0.07)), 0.1, 0.09, 8, moss)
        skin_chain(m, [j[0] + Vector((-s * 0.1, 0, 0.2))] + j[:3], ["body", f"leg_{side}_0", f"leg_{side}_1"])
        m = mark()
        b.ico(1, 1, loc=(s * 0.29, -0.04, 0.05), scale=(0.11, 0.14, 0.07), color=bark, floor=0.0, jit=0.008)
        for dx in (-0.055, 0.0, 0.055):  # spiked toes, and a spur at the heel
            p = Vector((s * 0.29 + dx * 1.1, -0.15, 0.035))
            b.limb(p, p + Vector((dx * 0.5, -0.07, -0.025)), 0.032, 0.0, 5, claw)
        p = Vector((s * 0.29, 0.07, 0.04))
        b.limb(p, p + Vector((0, 0.07, -0.03)), 0.028, 0.0, 5, claw)
        skin(m, f"foot_{side}")

@asset("enemies")
def enemy_pumpkin_crab(b):
    """A pumpkin crab for Halloween, faces -Y, about 2.3 m across its legs and 1.6 m tall to
    the tip of its hat: a crab whose shell is a big lobed pumpkin of stony orange rind,
    carved on its front with a glowing face (slanted triangle eyes, a nose and a wide
    jagged grin, each cut with a dark rim round a hot orange glow and a yellow core) and
    glowing cracks down the grooves of its sides. Bony horns curve up all over its back,
    and from wire hooks on six of them hang little glowing jack-o'-lanterns on strings,
    with cobweb strands slung between the horns. A battered, droopy witch's hat with a
    buckled band sits askew on top, its crumpled tip curling over. Two huge spiny claws
    reach forward, glowing inside the jaw between their toothed fingers, and it stands on
    eight spiky legs with pale pointed tips.

    Rigged for animation (rest pose as modeled). Sides are its own: l is +X.
      body (root, up through the shell) > hat (brim to the middle of the cone) > hat_tip
      body > lantern_<k> (k = 0 to 5: from the hook down to the lantern, hanging)
      body > arm_<side>_0 (shoulder to elbow) > arm_<side>_1 (to the wrist)
           > claw_<side> (wrist to the hinge of the jaw) > pincer_<side> (the upper finger)
      body > leg_<side>_<k>_0 (hip to knee) > leg_<side>_<k>_1 (knee to toe), k = 0 at the
           front to 3; each toe is its bone's tail, on the ground.
    The shell, its face, horns and belly follow `body`; the hat bends from `hat` into
    `hat_tip`; each lantern and its string follow their bone. Limbs blend across their
    joints, and the claw's palm and lower finger follow `claw_<side>`."""
    rind = {"lwood": 4, "wood": 2, "orange": 1}
    shell = {"lwood": 3, "wood": 2, "sand": 1}
    horn = {"bone": 3, "lsand": 1}
    tipc = {"bone": 2, "lsand": 1, "lwood": 1}
    hatc = {"dbark": 3, "wood": 1}
    sides = {"l": 1, "r": -1}

    # The pumpkin: lobed, flattened top and bottom with a dimple at each, its stem axis
    # tipped back so the carved face looks forward and a little up.
    PC = Vector((0.0, 0.04, 0.84))
    RX, RY, RZ = 0.62, 0.54, 0.4
    LOBES = 10
    tilt = Matrix.Rotation(math.radians(-12), 3, "X")

    def pk_local(a, t):
        ar = math.radians(a)
        ang = t * math.pi / 2
        g = 0.5 - 0.5 * math.cos(LOBES * ar)  # 0 on a lobe, 1 in a groove
        r = max(math.cos(ang), 0.0) ** 0.7 * (1 - 0.08 * g * g)
        z = math.sin(ang) * RZ * (1 - 0.35 * smoothstep(0.75, 1.0, abs(t)))
        return Vector((RX * r * math.sin(ar), -RY * r * math.cos(ar), z))

    def pk_normal(a, t):
        p = pk_local(a, t)
        return tilt @ Vector((p.x / RX ** 2, p.y / RY ** 2, p.z / RZ ** 2)).normalized()

    def pk(a, t, off=0.0):
        """The point on the shell at angle a (degrees from -Y toward +X) and height t (-1
        at the bottom to 1 at the top), `off` out from its surface."""
        return PC + tilt @ pk_local(a, t) + pk_normal(a, t) * off

    # Layout shared by the skeleton and the mesh.
    arm = {side: [Vector((s * 0.32, -0.34, 0.6)), Vector((s * 0.76, -0.5, 0.74)), Vector((s * 0.66, -0.84, 0.5))]
           for side, s in sides.items()}

    def claw_frame(s):
        """The claw's own frame at the wrist: x along the claw (forward, in and down), z up."""
        f = Vector((-s * 0.45, -1.0, -0.42)).normalized()
        u = (Vector((0, 0, 1)) - f * f.z).normalized()
        sd = f.cross(u)
        rot = [math.degrees(x) for x in Matrix((f, -sd, u)).transposed().to_euler()]
        return rot, M(arm["l" if s > 0 else "r"][2], rot)

    HINGE = (0.46, 0.0, 0.11)

    def dactyl_tip(s):
        return (0.9, -s * 0.11, 0.0)

    legs = {}
    for side, s in sides.items():
        for k, y in enumerate((-0.2, -0.02, 0.15, 0.3)):
            hip = Vector((s * 0.4, y, 0.52))
            knee = Vector((s * 0.88, y * 1.5 - 0.04, 0.8 - 0.03 * k))
            toe = Vector((s * 1.3, y * 2.2 - 0.05, 0.0))
            legs[side, k] = (hip, knee, toe)

    # Hat: its base sits in the dimple on top, tipped back and to its right.
    HB = PC + tilt @ Vector((-0.03, 0.13, 0.31))
    HROT, HS = (-20, -10, 15), 1.35
    HM = M(HB, HROT, HS)
    hat_mid, hat_end = Vector((0.03, 0.07, 0.34)), Vector((0.25, 0.2, 0.38))

    # Horns: (angle, height, length). Lanterns hang from hooks on the ones in LANTERNS.
    horns = [(-68, 0.5, 0.3), (66, 0.55, 0.32), (-108, 0.62, 0.36), (112, 0.6, 0.34), (-148, 0.66, 0.32),
             (150, 0.7, 0.3), (180, 0.35, 0.26), (-40, 0.74, 0.22), (42, 0.72, 0.24), (-88, 0.05, 0.2),
             (90, 0.0, 0.2), (-130, 0.15, 0.22), (132, 0.2, 0.2), (-58, -0.25, 0.14), (60, -0.2, 0.15),
             (165, -0.1, 0.18), (-165, 0.0, 0.18)]
    LANTERNS = [(0, 0.2), (1, 0.15), (2, 0.24), (3, 0.18), (11, 0.14), (12, 0.2)]  # (horn, string length)

    def horn_path(a, t, ln):
        base = pk(a, t, -0.03)
        d = (pk_normal(a, t) + Vector((0, 0, 0.9 if t > 0.3 else 0.4))).normalized()
        return [base, base + d * ln * 0.5, base + d * ln + Vector((0, 0, ln * 0.12))]

    def hook(i):
        """Where lantern i's string hangs from: the end of a wire hook out from its horn."""
        h, ln = LANTERNS[i]
        a, t, l = horns[h]
        p = horn_path(a, t, l)
        mid = p[0].lerp(p[2], 0.6)
        n = pk_normal(a, t)
        out = Vector((n.x, n.y, 0)).normalized()
        return mid, mid + out * 0.08 + Vector((0, 0, 0.06)), mid + out * 0.15 + Vector((0, 0, 0.04)), ln

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("body", (0, 0, 0.5), (0, 0, 1.0))
    b.bone("hat", HM @ Vector((0, 0, 0)), HM @ hat_mid, "body")
    b.bone("hat_tip", HM @ hat_mid, HM @ hat_end, "hat")
    for i in range(len(LANTERNS)):
        _, _, hang, ln = hook(i)
        b.bone(f"lantern_{i}", hang, hang - Vector((0, 0, ln)), "body")
    for side, s in sides.items():
        S, E, W = arm[side]
        _, MW = claw_frame(s)
        b.bone(f"arm_{side}_0", S, E, "body")
        b.bone(f"arm_{side}_1", E, W, f"arm_{side}_0")
        b.bone(f"claw_{side}", W, MW @ Vector(HINGE), f"arm_{side}_1")
        b.bone(f"pincer_{side}", MW @ Vector(HINGE), MW @ Vector(dactyl_tip(s)), f"claw_{side}")
        for k in range(4):
            hip, knee, toe = legs[side, k]
            b.bone(f"leg_{side}_{k}_0", hip, knee, "body")
            b.bone(f"leg_{side}_{k}_1", knee, toe, f"leg_{side}_{k}_0")

    def mark():
        return len(b.bm.verts)

    def since(m):
        """The vertices made since mark() returned m."""
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def skin(m, bone):
        b.weigh(since(m), {bone: 1.0})

    def skin_chain(m, joints, bones):
        """Skins to the nearest bone of a chain, blending across each joint."""
        for v in since(m):
            best = None
            for i, (a, c) in enumerate(zip(joints, joints[1:])):
                d = c - a
                t = min(max((v.co - a).dot(d) / d.length_squared, 0.0), 1.0)
                dist = (v.co - (a + d * t)).length
                if best is None or dist < best[0]:
                    best = (dist, i, t)
            _, i, t = best
            w = {bones[i]: 1.0}
            if t > 0.85 and i + 1 < len(bones):
                k = (t - 0.85) / 0.3
                w = {bones[i]: 1 - k, bones[i + 1]: k}
            elif t < 0.15 and i > 0:
                k = (0.15 - t) / 0.3
                w = {bones[i]: 1 - k, bones[i - 1]: k}
            b.weigh([v], w)

    def carve(cols, off_in, off_out, color, glow=False, k=1.0, centre=(0, 0)):
        """A slab set into the shell from off_in to off_out (meters out from its surface),
        filling between a top and a bottom edge: cols are (a, t_top, t_bottom) from one end
        to the other, and an edge may meet the other at either end. k scales it about
        `centre` (a, t)."""
        ac, tc = centre
        coords, faces, seen = [], [], set()
        ids = []
        for a, tt, tb in cols:
            a, tt, tb = ac + (a - ac) * k, tc + (tt - tc) * k, tc + (tb - tc) * k
            col = []
            for off in (off_out, off_in):
                coords.append(pk(a, tt, off))
                top = len(coords) - 1
                if tt - tb > 1e-4:
                    coords.append(pk(a, tb, off))
                col += [top, len(coords) - 1]
            ids.append(col)  # top out, bottom out, top in, bottom in

        def face(*ix):
            f = []
            for i in ix:
                if i not in f:
                    f.append(i)
            if len(f) >= 3 and frozenset(f) not in seen:
                seen.add(frozenset(f))
                faces.append(tuple(f))

        for (to0, bo0, ti0, bi0), (to1, bo1, ti1, bi1) in zip(ids, ids[1:]):
            face(to0, to1, bo1, bo0)
            face(ti0, bi0, bi1, ti1)
            face(to0, ti0, ti1, to1)
            face(bo0, bo1, bi1, bi0)
        for to, bo, ti, bi in (ids[0], ids[-1]):
            face(to, bo, bi, ti)
        return b.poly(coords, faces, color=color, glow=glow)

    def glowing_cut(cols, centre, core=0.68):
        """A carved hole: a dark cut edge round a hot orange glow with a yellow core."""
        carve(cols, -0.03, 0.008, "dsoil", k=1.26, centre=centre)
        carve(cols, -0.03, 0.014, "orange", True, centre=centre)
        carve(cols, -0.03, 0.019, "yellow", True, k=core, centre=centre)

    # ---- The shell, with everything on it following `body` ----
    m = mark()
    NA = 4 * LOBES
    ts = [-0.88, -0.7, -0.5, -0.3, -0.1, 0.1, 0.3, 0.5, 0.68, 0.84, 0.94]
    coords = [pk(0, -1)] + [pk(360 * j / NA, t) for t in ts for j in range(NA)] + [pk(0, 1)]
    faces = [(0, 1 + (j + 1) % NA, 1 + j) for j in range(NA)]
    for i in range(len(ts) - 1):
        for j in range(NA):
            j1 = (j + 1) % NA
            faces.append((1 + i * NA + j, 1 + i * NA + j1, 1 + (i + 1) * NA + j1, 1 + (i + 1) * NA + j))
    top = len(coords) - 1
    faces += [(1 + (len(ts) - 1) * NA + j, 1 + (len(ts) - 1) * NA + (j + 1) % NA, top) for j in range(NA)]
    b.jitter(b.poly(coords, faces, color=rind), 0.006)

    # The carved face: angry slanted eyes, a little nose and a wide jagged grin.
    for s in (-1, 1):
        cols = []
        for i in range(7):
            u = i / 6
            bot = 0.28 - 0.24 * u / 0.55 if u < 0.55 else 0.04 + 0.48 * (u - 0.55) / 0.45
            cols.append((s * (9 + 35 * u), 0.28 + 0.24 * u, bot))
        glowing_cut(cols, (s * 28, 0.3))
    glowing_cut([(a, 0.0, -0.16 * (1 - abs(a) / 8)) for a in (-8, -4, 0, 4, 8)], (0, -0.05), core=0.55)
    cols = []
    n = 28
    for i in range(n):
        a = -54 + 108 * i / (n - 1)
        mid = -0.36 + 0.2 * (a / 54) ** 2
        h = 0.24 * math.sqrt(max(1 - (a / 54) ** 2, 0.0))
        top, bot = mid + h / 2, mid - h / 2
        if 2 < i < n - 3 and i % 5 == 2:
            top -= 0.55 * h  # a tooth down from above
        elif 2 < i < n - 3 and i % 5 == 4:
            bot += 0.55 * h  # and one up from below
        cols.append((a, top, bot))
    glowing_cut(cols, (0, -0.3), core=0.62)

    # Glowing cracks down the grooves of its sides and back.
    for g, t0, t1 in ((90, -0.45, 0.2), (-90, -0.35, 0.3), (126, -0.1, 0.45), (-126, -0.2, 0.35),
                      (162, -0.3, 0.3), (-162, -0.4, 0.15)):
        carve([(g - 1.8, t1, t0 + 0.12), (g, t1 + 0.06, t0), (g + 1.8, t1 - 0.04, t0 + 0.06)], -0.02, 0.006,
              "orange", True)

    # Knobbly scales over the upper shell, clear of the face.
    for t in (0.3, 0.55, 0.75):
        for a in range(-168, 180, 26 if t < 0.7 else 34):
            a += b.rng.uniform(-5, 5) + (13 if t == 0.55 else 0)
            if abs(a) < 62 and t < 0.7:
                continue
            b.ico(1, 0, loc=pk(a, t, 0.0), scale=b.rng.uniform(0.03, 0.045), color={"wood": 1, "lwood": 2},
                  jit=0.006)

    # The belly under it all, and its mouthparts under the grin.
    b.ico(1, 1, loc=(0, 0.05, 0.5), scale=(0.44, 0.38, 0.15), color={"wood": 2, "lwood": 1}, jit=0.01)
    b.ico(1, 1, loc=(0, -0.34, 0.46), scale=(0.16, 0.08, 0.06), color={"flesh": 2, "wood": 1})

    # Horns curving up all over its back, each from a knobbly collar.
    tips = []
    for a, t, ln in horns:
        p = horn_path(a, t, ln)
        r = 0.055 * ln / 0.3 + 0.02
        b.ico(1, 0, loc=p[0] + pk_normal(a, t) * 0.02, scale=r * 1.5, color=shell, jit=0.008)
        b.tube(p, [r, r * 0.55, 0.0], seg=5, color=horn)
        tips.append(p[2])
    # Cobweb strands slung between the horns, sagging.
    for i, j in ((2, 4), (3, 5), (0, 2), (4, 6), (7, 8)):
        p, q = tips[i].lerp(tips[j], 0.0) - Vector((0, 0, 0.03)), tips[j] - Vector((0, 0, 0.03))
        b.tube([p, p.lerp(q, 0.5) - Vector((0, 0, 0.08)), q], [0.005, 0.005, 0.005], seg=3, color="lsand")
    # The wire hooks the lanterns hang from.
    for i in range(len(LANTERNS)):
        p0, p1, p2, _ = hook(i)
        b.tube([p0, p1, p2 + Vector((0, 0, 0.01))], [0.01, 0.009, 0.008], seg=4, color="dsoil")
    skin(m, "body")

    # ---- Lanterns: little glowing jack-o'-lanterns on strings ----
    for i in range(len(LANTERNS)):
        _, _, hang, ln = hook(i)
        c = hang - Vector((0, 0, ln))
        m = mark()
        b.beam(hang, c + Vector((0, 0, 0.05)), 0.007, color="dsoil")
        b.lathe([(0.0, -0.045), (0.04, -0.04), (0.056, -0.01), (0.05, 0.025), (0.0, 0.035)], seg=6,
                loc=c, rot=(0, 0, b.rng.uniform(0, 60)), scale=1.3, color="orange", glow=True)
        b.limb(c + Vector((0, 0, 0.025)), c + Vector((0.008, 0, 0.055)), 0.012, 0.008, 4, "dbark")
        skin(m, f"lantern_{i}")

    # ---- The hat: a droopy, ragged brim and a crumpled cone curling over at the tip ----
    with b.at(HB, HROT, HS):
        m = mark()
        na, rs = 18, [0.17, 0.27, 0.37, 0.46]
        rag = [b.rng.uniform(-0.07, 0.03) for _ in range(na)]
        coords = []
        for under in (False, True):
            for i, r in enumerate(rs):
                u = i / (len(rs) - 1)
                for k in range(na):
                    a = 2 * math.pi * k / na
                    rr = r * (1 + rag[k] * u)
                    z = -0.07 * u * u + 0.03 * u * math.sin(3 * a + 0.7) + 0.015 * u * math.sin(7 * a)
                    z -= (0.03 - 0.018 * u) if under else 0.0
                    coords.append((rr * math.cos(a), rr * math.sin(a), z))
        L = len(rs) * na
        faces = []
        for k in range(na):
            k1 = (k + 1) % na
            for i in range(len(rs) - 1):
                faces.append((i * na + k, i * na + k1, (i + 1) * na + k1, (i + 1) * na + k))
                faces.append((L + (i + 1) * na + k, L + (i + 1) * na + k1, L + i * na + k1, L + i * na + k))
            o = (len(rs) - 1) * na
            faces.append((o + k, o + k1, L + o + k1, L + o + k))
            faces.append((k, L + k, L + k1, k1))
        b.poly(coords, faces, color=hatc)
        # Band and buckle.
        b.limb((0, 0, 0.015), (0, 0, 0.075), 0.2, 0.19, 9, "dsoil")
        b.box((0.09, 0.03, 0.075), (0.0, -0.195, 0.045), rot=(0, 0, 0), color="brass")
        b.box((0.05, 0.034, 0.04), (0.0, -0.195, 0.045), color="dsoil")
        cone = [(0, 0, -0.01), (0, 0, 0.1), (0.01, 0.03, 0.22), hat_mid, (0.07, 0.13, 0.44), (0.13, 0.2, 0.5),
                (0.2, 0.24, 0.49), (0.25, 0.24, 0.43), hat_end, (0.22, 0.17, 0.37)]
        mc = mark()
        rings = b.tube(cone, [0.19, 0.165, 0.13, 0.095, 0.065, 0.045, 0.034, 0.025, 0.018, 0.0], seg=8, color=hatc)
        b.jitter([v for r in rings[1:-1] for v in r], 0.008)
        skin(m, "hat")
        for i, ring in enumerate(rings):
            b.weigh(ring, {"hat": 1.0} if i < 3 else {"hat": 0.5, "hat_tip": 0.5} if i == 3 else {"hat_tip": 1.0})
        # A little brass charm on a ring hanging off the tip.
        m = mark()
        tip = Vector(cone[-1])
        b.limb(tip, tip + Vector((0.0, 0.0, -0.05)), 0.006, 0.006, 4, "brass")
        b.ring(0.018, 0.006, 6, loc=tip + Vector((0, 0, -0.07)), rot=(90, 0, 0), color="brass")
        skin(m, "hat_tip")

    # ---- Claws: huge and spiny, glowing inside the jaw ----
    for side, s in sides.items():
        S, E, W = arm[side]
        rot, MW = claw_frame(s)
        m = mark()
        b.tube([S, S.lerp(E, 0.5) + Vector((0, 0, 0.03)), E], [0.085, 0.09, 0.075], seg=7, color=shell)
        b.ico(1, 1, loc=E, scale=0.085, color=shell, jit=0.01)  # elbow
        b.tube([E, E.lerp(W, 0.5), W], [0.075, 0.075, 0.09], seg=7, color=shell)
        for p, d in ((S.lerp(E, 0.4), (s * 0.3, 0, 1)), (S.lerp(E, 0.75), (s * 0.5, 0.2, 1)),
                     (E.lerp(W, 0.5), (s * 0.8, 0, 0.6))):
            p = p + Vector(d).normalized() * 0.06
            b.limb(p, p + Vector(d).normalized() * 0.1, 0.03, 0.0, 5, horn)
        skin_chain(m, [S - Vector((s * 0.2, 0, 0)), S, E, W, MW @ Vector(HINGE)],
                   ["body", f"arm_{side}_0", f"arm_{side}_1", f"claw_{side}"])
        with b.at(W, rot):
            # The palm and the lower finger, with spines along the outside and teeth along
            # the finger's top. Local x runs along the claw, z up; the outside is y = s.
            m = mark()
            b.ico(1, 1, loc=(0.0, 0, 0), scale=0.11, color=shell, jit=0.01)
            b.ico(1, 1, loc=(0.26, 0, 0.0), scale=(0.3, 0.17, 0.2), color=shell, jit=0.012)
            for a in (0.1, 0.24, 0.38):
                b.limb((a, s * 0.06, 0.15), (a + 0.05, s * 0.11, 0.29), 0.035, 0.0, 5, horn)
                b.limb((a + 0.04, s * 0.15, 0.0), (a + 0.08, s * 0.25, 0.03), 0.026, 0.0, 5, horn)
            b.ico(1, 1, loc=(0.52, 0.0, 0.03), scale=(0.1, 0.08, 0.07), color="orange", glow=True)
            b.ico(1, 0, loc=(0.22, -s * 0.16, 0.02), scale=(0.1, 0.02, 0.05), color="orange", glow=True)
            b.tube([(0.48, 0, -0.05), (0.64, -s * 0.03, -0.09), (0.78, -s * 0.07, -0.09), (0.9, -s * 0.11, -0.03)],
                   [0.09, 0.07, 0.045, 0.0], seg=6, color=shell)
            for a in (0.6, 0.7, 0.79):
                y = -s * (0.03 + (a - 0.6) * 0.3)
                b.limb((a, y, -0.06), (a + 0.012, y, 0.0), 0.022, 0.0, 4, horn)
            skin(m, f"claw_{side}")
            # The upper finger, which opens.
            m = mark()
            b.tube([(0.44, 0, 0.12), (0.62, -s * 0.03, 0.15), (0.78, -s * 0.07, 0.1), dactyl_tip(s)],
                   [0.085, 0.065, 0.04, 0.0], seg=6, color=shell)
            for a in (0.58, 0.68, 0.77):
                y = -s * (0.03 + (a - 0.6) * 0.3)
                z = 0.15 - 0.3 * max(a - 0.62, 0) - 0.05
                b.limb((a, y, z), (a + 0.012, y, z - 0.06), 0.02, 0.0, 4, horn)
            b.limb((0.4, s * 0.04, 0.2), (0.47, s * 0.08, 0.31), 0.03, 0.0, 5, horn)
            skin(m, f"pincer_{side}")

    # ---- Legs: eight spiky legs with pale pointed tips ----
    for side, s in sides.items():
        for k in range(4):
            hip, knee, toe = legs[side, k]
            ankle = knee.lerp(toe, 0.62) + Vector((s * 0.05, 0, 0))
            m = mark()
            b.tube([hip, hip.lerp(knee, 0.5) + Vector((0, 0, 0.05)), knee], [0.09, 0.088, 0.075], seg=6, color=shell)
            b.ico(1, 1, loc=knee, scale=0.085, color=shell, jit=0.008)
            b.tube([knee, knee.lerp(ankle, 0.5) + Vector((s * 0.02, 0, 0)), ankle], [0.078, 0.072, 0.058], seg=6,
                   color=shell)
            b.ico(1, 0, loc=ankle, scale=0.06, color=shell)
            b.tube([ankle, ankle.lerp(toe, 0.5) + Vector((s * 0.03, 0, 0)), toe], [0.056, 0.036, 0.0], seg=6,
                   color=tipc)
            for p, d in ((hip.lerp(knee, 0.45), (s * 0.2, 0, 1)), (knee.lerp(ankle, 0.5), (s * 1, 0, 0.3))):
                d = Vector(d).normalized()
                p = p + d * 0.05
                b.limb(p, p + d * 0.08, 0.024, 0.0, 4, horn)
            skin_chain(m, [hip - Vector((s * 0.15, 0, 0)), hip, knee, toe],
                       ["body", f"leg_{side}_{k}_0", f"leg_{side}_{k}_1"])


@asset("scenery")
def grass_patch(b):
    """A clump of meadow grass to carpet grassy ground: about 0.9 m across and 0.2-0.45 m
    tall, thick in the middle and thinning out at the edge so neighbouring clumps blend
    into one another. Each blade is a thin, tapering strip bent over partway up in a
    random direction, darker green at its base and lighter toward the tip, with a few
    olive and dry ones among them. Blades are two-sided (a front and a back face) so they
    show from every side without a double-sided material, at 6 triangles each (336 in
    all), so thousands can fill a meadow."""
    base = {"grass": 3, "dgrass": 2, "olive": 1}
    tip = {"lgrass": 4, "grass": 2, "olive": 1}
    dry = {"olive": 2, "sand": 1}
    bm = b.bm
    for i in range(56):
        # Denser toward the middle; shorter toward the edge.
        r = 0.45 * math.sqrt(b.rng.random()) ** 1.3
        a = b.rng.uniform(0, 2 * math.pi)
        p = Vector((r * math.cos(a), r * math.sin(a), 0.0))
        h = b.rng.uniform(0.2, 0.45) * (1.0 - 0.45 * r / 0.45)
        w = b.rng.uniform(0.03, 0.05)
        face = b.rng.uniform(0, 2 * math.pi)  # the way the blade's flat side faces
        across = Vector((math.cos(face), math.sin(face), 0.0))
        lean = Vector((-math.sin(face), math.cos(face), 0.0)) * b.rng.choice((-1, 1))
        out = Vector((math.cos(a), math.sin(a), 0.0)) * (r / 0.45)  # edge blades splay out
        bend = (lean * b.rng.uniform(0.1, 0.45) + out * 0.25) * h
        mid = p + Vector((0, 0, h * 0.55)) + bend * 0.3
        top = p + Vector((0, 0, h)) + bend
        side = across * (w / 2)
        pts = [p - side, p + side, mid + side * 0.7, mid - side * 0.7, top]
        n = across.cross(Vector((0, 0, 1))).normalized() * 0.002
        withered = b.rng.random() < 0.06
        for sgn in (1, -1):
            vs = [bm.verts.new(b.P @ (q + n * sgn)) for q in pts]
            lower = bm.faces.new(vs[:4] if sgn > 0 else vs[3::-1])
            upper = bm.faces.new((vs[3], vs[2], vs[4]) if sgn > 0 else (vs[2], vs[3], vs[4]))
            lower[b.pal] = IDX[b._resolve(dry if withered else base, lower)]
            upper[b.pal] = IDX[b._resolve(dry if withered else tip, upper)]


@asset("scenery")
def rock_mossy_pile(b):
    """A heap of mossy boulders, about 3.4 m across and 2.9 m tall to the tips of its
    leaves: big grey stones, rounded blocks chiselled into flat facets, stacked in three
    tiers under a crowning stone split in two, with rounded cobbles packed round the
    foot. Olive-green moss cushions every upward face and creeps over the upper edges, and
    broad green leaves sprout from the top and from the crevices between stones."""
    stone = {"stone": 5, "lstone": 2, "dstone": 1}
    moss = {"olive": 3, "grass": 2, "lgrass": 1}  # as on the ruins gate
    bm = b.bm

    def boulder(c, size, rot=(0, 0, 0), facets=6, subdiv=2, squareness=3.5, cut=(0.36, 0.46)):
        """A boulder of about `size` (x, y, z) centered at c: a rounded block (the higher
        `squareness`, the boxier) chiselled into flat facets by `facets` random planes.
        Faces looking up turn to moss, and it creeps over the upper edges."""
        verts = bmesh.ops.create_icosphere(bm, subdivisions=subdiv, radius=1.0)["verts"]
        for v in verts:
            u = v.co.normalized()
            k = sum(abs(x) ** squareness for x in u) ** (1.0 / squareness)
            v.co = u * 0.5 / k
        for _ in range(facets):
            n = Vector((b.rng.uniform(-1, 1), b.rng.uniform(-1, 1), b.rng.uniform(-0.4, 1))).normalized()
            reach = b.rng.uniform(*cut)
            for v in verts:
                d = v.co.dot(n)
                if d > reach:
                    v.co -= n * (d - reach)
        m = b.P @ M(c, rot, size)
        for v in verts:
            v.co = m @ (v.co + Vector(tuple(b.rng.uniform(-0.012, 0.012) for _ in range(3))))
            v.co.z = max(v.co.z, 0.0)
        top = max(v.co.z for v in verts)
        bottom = min(v.co.z for v in verts)
        salt = b.rng.random()

        def color(f):
            nz = f.normal.z
            h = (f.calc_center_median().z - bottom) / max(top - bottom, 1e-3)
            if nz > 0.6:
                pick = moss
            elif nz > 0.25 and h > 0.55:
                pick = {"olive": 2, "grass": 1, "dgrass": 1}
            elif nz > -0.1 and h > 0.75:
                pick = {"lgrass": 1, "grass": 1, "stone": 3}
            elif nz < -0.3:
                pick = {"dstone": 3, "stone": 1}
            else:
                pick = stone
            # Faces of one flat facet share a color, so each facet reads as one chiselled face.
            r = random.Random(hash((salt, round(f.normal.x * 4), round(f.normal.y * 4), round(f.normal.z * 4))))
            return r.choices(list(pick), weights=list(pick.values()))[0]
        b.paint(verts, color)
        return verts

    def leaf(base, direction, length, width, color):
        """A broad pointed leaf, folded a little along its midrib, two-sided."""
        d = Vector(direction).normalized()
        side = d.cross(Vector((0, 0, 1)))
        if side.length < 1e-3:
            side = Vector((1, 0, 0))
        side.normalize()
        up = side.cross(d).normalized()
        base = Vector(base)
        mid = base + d * length * 0.45
        tip = base + d * length - up * length * 0.12  # the tip droops
        pts = [base, mid + side * width / 2 - up * width * 0.12, tip, mid - side * width / 2 - up * width * 0.12,
               mid + up * width * 0.06]
        nrm = up * 0.003
        for sgn in (1, -1):
            vs = [bm.verts.new(b.P @ (q + nrm * sgn)) for q in pts]
            tris = ((0, 1, 4), (4, 1, 2), (0, 4, 3), (4, 2, 3))
            for t in tris:
                f = bm.faces.new([vs[i] for i in (t if sgn > 0 else t[::-1])])
                f[b.pal] = IDX[b._resolve(color, f)]

    def sprout(at, count, length, spread=(25, 70), droop=0.0):
        """A tuft of leaves fanning out and up from one spot."""
        a0 = b.rng.uniform(0, 2 * math.pi)
        for k in range(count):
            a = a0 + 2 * math.pi * (k + b.rng.uniform(-0.25, 0.25)) / count
            tilt = math.radians(b.rng.uniform(*spread))
            d = Vector((math.cos(a) * math.sin(tilt), math.sin(a) * math.sin(tilt), math.cos(tilt) - droop))
            ln = length * b.rng.uniform(0.75, 1.15)
            leaf(at, d, ln, ln * b.rng.uniform(0.6, 0.75), {"lgrass": 2, "grass": 1})

    # Bottom tier: a big boulder in front, split down the middle, flanked by lower
    # ones, and broad stones behind them that the upper tiers rest on.
    boulder((-0.12, -0.4, 0.55), (0.78, 1.05, 1.1), rot=(0, 6, 8))
    boulder((0.5, -0.36, 0.52), (0.78, 1.0, 1.05), rot=(0, -5, 14))
    boulder((-0.9, -0.15, 0.45), (0.95, 1.0, 0.95), rot=(0, -6, -20))
    boulder((1.05, -0.05, 0.42), (0.85, 0.95, 0.9), rot=(4, 0, 30))
    boulder((-0.15, 0.45, 0.5), (2.0, 1.1, 1.0), rot=(0, 0, -8), facets=8)
    boulder((1.0, 0.6, 0.4), (0.9, 0.9, 0.8), rot=(0, 0, 50))
    boulder((-1.0, 0.6, 0.4), (0.85, 0.85, 0.8), rot=(0, 0, -35))

    # Middle tier: a block on the left and a tall one on the right.
    boulder((-0.5, -0.02, 1.25), (0.95, 0.9, 0.95), rot=(0, 6, 15))
    boulder((0.55, 0.12, 1.3), (0.95, 0.9, 1.1), rot=(0, -8, -10))
    boulder((-0.8, 0.5, 1.2), (0.7, 0.7, 0.85), rot=(0, 0, 40))

    # The crowning stone on top, split in two.
    boulder((-0.25, 0.22, 1.95), (0.55, 0.85, 0.85), rot=(0, 5, 25))
    boulder((0.22, 0.32, 1.92), (0.5, 0.8, 0.8), rot=(0, -4, 25))

    # Rounded cobbles packed round the foot.
    for x, y, r in ((-0.55, -0.95, 0.45), (-0.05, -1.02, 0.38), (0.45, -0.98, 0.36), (0.95, -0.72, 0.34),
                    (-1.15, -0.6, 0.38), (1.4, -0.35, 0.34), (1.45, 0.25, 0.32), (-1.45, 0.15, 0.36),
                    (-1.25, 0.85, 0.32), (0.3, 1.0, 0.34)):
        r *= b.rng.uniform(0.9, 1.1)
        boulder((x, y, r * 0.38), (r * 1.3, r * 1.1, r * 0.95), rot=(0, 0, b.rng.uniform(0, 90)),
                facets=3, subdiv=1, squareness=2.6, cut=(0.42, 0.48))

    # Leaves: a big tuft crowning the top, and smaller ones from the crevices.
    sprout((0.0, 0.27, 2.3), 9, 0.6, spread=(10, 60))
    for at, n, ln in (((-1.15, -0.55, 0.6), 5, 0.42), ((1.0, -0.45, 0.72), 4, 0.36), ((0.95, 0.05, 1.75), 5, 0.36),
                      ((-1.0, 0.1, 1.5), 4, 0.32), ((0.2, -0.95, 0.3), 3, 0.28), ((1.45, -0.05, 0.5), 4, 0.34),
                      ((-0.1, -0.5, 1.12), 4, 0.3), ((-1.5, -0.2, 0.3), 3, 0.28), ((-0.55, -0.6, 1.62), 3, 0.26)):
        sprout(at, n, ln, spread=(45, 85), droop=0.15)


@asset("enemies")
def enemy_bat(b):
    """A chibi bat, faces -Y, about 1.3 m across its spread wings and 0.85 m tall from its
    ear tips to its toes, with its origin at the middle of its body (hover it in game). It's
    nearly all head: a big round ball of dark indigo fur, tufted at the cheeks and crown,
    with two huge orange eyes (PS1_Glow) with glossy black pupils and a glint, a pink pug
    snout with two little white fangs under it, and tall pointed ears lined with salmon
    pink. Its small furry body hangs under the head with a ruff on its chest and two
    little clawed feet. The wings are spread level and a little raised: a bony arm from
    each shoulder to the wrist, with a claw for a thumb, and three long fingers fanning out
    from the wrist with a dark membrane stretched between them, scalloped between the
    finger tips and running back to the body's side.

    Rigged for a flying animation (rest pose as modeled, wings spread). Sides are its own:
    l is +X.
      body (root) > head > ear_<side>
      body > wing_<side>_0 (shoulder to elbow) > wing_<side>_1 (to the wrist)
           > finger_<side>_<k> (wrist to finger tip, k = 0 the top one to 2 the lowest)
      body > leg_<side> (hip to toes)
    The membrane and every other part are skinned to the bones nearest them, blending
    between neighbours, so the wings fold and flap smoothly."""
    fur = "dwater"
    skin = "dwater"  # the wing membrane
    bone_c = "purple"  # the arms and fingers, ridging the membrane
    sides = {"l": 1, "r": -1}
    H = Vector((0, -0.02, 0.25))  # the head's center
    HR = 0.2

    def X(p, s):
        return Vector((p[0] * s, p[1], p[2]))

    shoulder, elbow, wrist = Vector((0.1, 0.0, 0.05)), Vector((0.27, 0.03, 0.1)), Vector((0.42, 0.03, 0.15))
    tips = [Vector((0.66, 0.05, 0.22)), Vector((0.63, 0.06, -0.02)), Vector((0.5, 0.06, -0.17))]
    attach = Vector((0.09, 0.03, -0.1))  # where the membrane meets the body's side

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("body", (0, 0, -0.12), (0, 0, 0.06))
    b.bone("head", (0, 0, 0.06), (0, 0, 0.42), "body")
    for side, s in sides.items():
        b.bone(f"ear_{side}", X((0.11, 0.0, 0.38), s), X((0.25, 0.02, 0.64), s), "head")
        b.bone(f"wing_{side}_0", X(shoulder, s), X(elbow, s), "body")
        b.bone(f"wing_{side}_1", X(elbow, s), X(wrist, s), f"wing_{side}_0")
        for k, tip in enumerate(tips):
            b.bone(f"finger_{side}_{k}", X(wrist, s), X(tip, s), f"wing_{side}_1")
        b.bone(f"leg_{side}", X((0.05, 0.0, -0.12), s), X((0.06, 0.0, -0.22), s), "body")

    def mark():
        return len(b.bm.verts)

    def since(m):
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def skin_near(m, names):
        """Skins the vertices made since mark() returned m to the nearest of the named
        bones, blending between the two nearest."""
        segs = [(n, h, t) for n, h, t, _ in b.bones if n in names]
        for v in since(m):
            ds = []
            for n, h, t, in segs:
                d = t - h
                k = min(max((v.co - h).dot(d) / d.length_squared, 0.0), 1.0)
                ds.append(((v.co - (h + d * k)).length, n))
            ds.sort()
            (d0, n0), (d1, n1) = ds[0], ds[1]
            w0, w1 = 1.0 / (d0 + 0.01) ** 3, 1.0 / (d1 + 0.01) ** 3
            share = w1 / (w0 + w1)
            if share < 0.08:
                b.weigh([v], {n0: 1.0})
            else:
                b.weigh([v], {n0: 1.0 - share, n1: share})

    def flatten(verts, center, axis, k):
        """Squashes verts toward `center` along `axis` by k."""
        axis = Vector(axis).normalized()
        for v in verts:
            d = (v.co - center).dot(axis)
            v.co -= axis * d * (1.0 - k)

    def tuft(p, out, length, width, color=fur):
        """A pointed tuft of fur from p, sticking out along `out`."""
        out = Vector(out).normalized()
        return b.limb(p - out * 0.02, Vector(p) + out * length, width, 0.0, seg=4, color=color)

    # Head: a big round ball of fur, a little wider than tall, tufted at the cheeks and crown.
    m = mark()
    b.ico(1, 2, loc=H, scale=(HR * 1.08, HR, HR * 0.95), color=fur)
    for side, s in sides.items():
        for a, z, ln in ((-60, 0.0, 0.07), (-40, -0.08, 0.06), (-75, 0.08, 0.06), (-20, -0.13, 0.05),
                         (-95, 0.03, 0.06), (-110, -0.06, 0.05)):
            d = Vector((math.cos(math.radians(a)) * s, math.sin(math.radians(a)), z))
            d.normalize()
            p = H + Vector((d.x * HR * 1.05, d.y * HR, d.z * HR * 0.95))
            tuft(p, d + Vector((0, 0.3, -0.25)), ln, 0.03)
    for x, ln in ((-0.03, 0.06), (0.02, 0.08), (0.06, 0.05)):  # crown
        tuft(H + Vector((x, 0.02, HR * 0.93)), (x * 3, 0.2, 1), ln, 0.025)

    # Eyes: huge orange irises ringed in dark, glossy black pupils with a white glint.
    for side, s in sides.items():
        e = H + Vector((0.085 * s, -0.16, 0.01))
        out = Vector((0.35 * s, -1, 0.05)).normalized()
        b.limb(e - out * 0.03, e + out * 0.012, 0.08, 0.078, seg=12, color="black")
        b.limb(e - out * 0.02, e + out * 0.02, 0.073, 0.07, seg=12, color="orange", glow=True)
        b.ico(0.043, 2, loc=e + out * 0.024, scale=(1, 0.55, 1), rot=(0, 0, math.degrees(math.atan2(out.x, -out.y))),
              color="black")
        b.ico(0.012, 1, loc=e + out * 0.05 + Vector((-0.015 * s, 0, 0.022)), color="white", glow=True)

    # Snout: a pink pug nose with two nostrils, and two little fangs under it.
    n = H + Vector((0, -0.195, -0.055))
    b.ico(0.04, 2, loc=n, scale=(1.25, 0.75, 0.85), color="roof")  # mauve in its palette
    for s in (1, -1):
        b.ico(0.01, 1, loc=n + Vector((0.016 * s, -0.03, 0.002)), color="black")
        b.limb(n + Vector((0.022 * s, -0.012, -0.03)), n + Vector((0.024 * s, -0.016, -0.075)), 0.009, 0.0,
               seg=4, color="white")

    # Ears: tall, pointed and a little cupped, dark behind and salmon pink inside.
    ear_m = {}
    for side, s in sides.items():
        base, tip = X((0.11, 0.0, 0.38), s), X((0.25, 0.02, 0.64), s)
        em = mark()
        out = Vector((0.2 * s, -1, 0)).normalized()
        v = b.limb(base - (tip - base) * 0.15, tip, 0.13, 0.0, seg=6, color=fur)
        flatten(v, base, out, 0.4)
        v = b.limb(base - (tip - base) * 0.02 + out * 0.04, tip - (tip - base) * 0.12 + out * 0.02, 0.095, 0.0,
                   seg=6, color={"flesh": 3, "red": 1})
        flatten(v, base + out * 0.04, out, 0.25)
        ear_m[side] = em
    skin_near(m, ["head", "ear_l", "ear_r"])

    # Body: small and furry, hanging under the head, with a ruff of fur on its chest.
    m = mark()
    b.ico(1, 2, loc=(0, 0.02, -0.04), scale=(0.12, 0.11, 0.14), color=fur)
    for x, z, ln in ((0, -0.02, 0.06), (-0.04, -0.06, 0.05), (0.04, -0.06, 0.05), (-0.02, -0.11, 0.04),
                     (0.03, -0.11, 0.04), (0.06, 0.0, 0.05), (-0.06, 0.0, 0.05)):
        tuft(Vector((x, -0.08, z)), (x * 2, -0.6, -1), ln, 0.028)
    skin_near(m, ["body", "head"])

    # Feet: short furry legs, each ending in three little hooked claws.
    for side, s in sides.items():
        m = mark()
        hip, foot = X((0.05, 0.02, -0.12), s), X((0.06, 0.01, -0.21), s)
        b.limb(hip, foot, 0.04, 0.03, seg=6, color=fur)
        b.ico(0.03, 1, loc=foot + Vector((0, -0.01, -0.01)), scale=(1.1, 1.2, 0.8), color=fur)
        for k in (-1, 0, 1):
            t = foot + Vector((0.014 * k, -0.03, -0.02))
            b.limb(t, t + Vector((0.004 * k, -0.012, -0.022)), 0.007, 0.0, seg=4, color="white")
        skin_near(m, ["body", f"leg_{side}"])

    # Wings: a bony arm and three long fingers, and the membrane stretched between them.
    bm = b.bm
    for side, s in sides.items():
        m = mark()
        sh, el, wr = X(shoulder, s), X(elbow, s), X(wrist, s)
        b.limb(sh, el, 0.03, 0.022, seg=5, color=fur)
        b.limb(el, wr, 0.022, 0.016, seg=5, color=bone_c)
        b.ico(0.02, 1, loc=wr, color=bone_c)
        b.limb(wr, wr + Vector((0.02 * s, -0.02, 0.05)), 0.01, 0.0, seg=4, color="white")  # the thumb claw
        ftips = [X(t, s) for t in tips]
        for t in ftips:
            b.limb(wr, t, 0.012, 0.004, seg=4, color=bone_c)
        # The membrane's trailing edge: scalloped in toward the wrist between the finger tips,
        # then curving back to the body's side.
        att = X(attach, s)
        edge = [ftips[0]]
        for a, c in ((ftips[0], ftips[1]), (ftips[1], ftips[2]), (ftips[2], att)):
            for t in (0.25, 0.5, 0.75):
                p = a.lerp(c, t)
                p = p.lerp(wr, 0.28 * math.sin(math.pi * t) * (0.7 if c is att else 1.0))
                edge.append(p)
            edge.append(c)
        # The leading edge, from the top finger tip back along the arm to the shoulder.
        lead = [ftips[0].lerp(wr, 0.5), wr, wr.lerp(el, 0.5), el, el.lerp(sh, 0.5), sh]
        # Faces fanned from the wrist to the trailing edge, then between the arm and the
        # body's side; front and back, a hair apart.
        tris = [(wr, edge[i], edge[i + 1]) for i in range(len(edge) - 1)]
        tris += [(wr, att, el), (el, att, sh)]
        tris.append((wr, lead[0], edge[0]))
        for sign in (1, -1):
            off = Vector((0, 0.003 * sign, 0))
            for tri in tris:
                vs = [bm.verts.new(b.P @ (p + off)) for p in tri]
                f = bm.faces.new(vs if (sign > 0) == (s > 0) else vs[::-1])
                f[b.pal] = IDX[b._resolve(skin, f)]
        skin_near(m, ["body", f"wing_{side}_0", f"wing_{side}_1"] + [f"finger_{side}_{k}" for k in range(3)])


@asset("scenery")
def tree_fallen(b):
    """A fallen tree, about 3.6 m long and 3 m tall: a thick log lying along X, sawn off
    at its -X end to show pale growth rings inside a reddish bark rim, its far end
    resting against the broken snag it fell from. The snag leans a little and forks into
    two broken branches at the top, and ivy climbs its lower half. A spiky tuft grows on
    the log by its sawn end, and beside it on the +Y side a little stump wears a dome of
    leaves. Its leaves are two-sided, like the grass."""
    bm = b.bm
    bark = {"wood": 4, "dbark": 2, "lwood": 1}
    green = {"lgrass": 2, "grass": 2, "toxic": 1}

    def leaf(base, direction, length, width, color):
        """A pointed leaf, folded a little along its midrib, two-sided."""
        d = Vector(direction).normalized()
        side = d.cross(Vector((0, 0, 1)))
        if side.length < 1e-3:
            side = Vector((1, 0, 0))
        side.normalize()
        up = side.cross(d).normalized()
        base = Vector(base)
        mid = base + d * length * 0.45
        tip = base + d * length - up * length * 0.12  # the tip droops
        pts = [base, mid + side * width / 2 - up * width * 0.12, tip, mid - side * width / 2 - up * width * 0.12,
               mid + up * width * 0.06]
        for sgn in (1, -1):
            vs = [bm.verts.new(b.P @ (q + up * 0.003 * sgn)) for q in pts]
            for t in ((0, 1, 4), (4, 1, 2), (0, 4, 3), (4, 2, 3)):
                f = bm.faces.new([vs[i] for i in (t if sgn > 0 else t[::-1])])
                f[b.pal] = IDX[b._resolve(color, f)]

    def sprout(at, count, length, spread=(25, 70), droop=0.0, width=0.6):
        """A tuft of leaves fanning out and up from one spot."""
        a0 = b.rng.uniform(0, 2 * math.pi)
        for k in range(count):
            a = a0 + 2 * math.pi * (k + b.rng.uniform(-0.25, 0.25)) / count
            tilt = math.radians(b.rng.uniform(*spread))
            d = Vector((math.cos(a) * math.sin(tilt), math.sin(a) * math.sin(tilt), math.cos(tilt) - droop))
            ln = length * b.rng.uniform(0.75, 1.15)
            leaf(at, d, ln, ln * width * b.rng.uniform(0.9, 1.15), green)

    # The log: rings of vertices along X, each pushed in or out by its bark plate so
    # long ridges run down the log, every plate one color for a stretch.
    x0, x1, seg, n = -1.5, 1.42, 14, 12
    ridge = [b.rng.uniform(-0.05, 0.03) for _ in range(seg)]
    stagger = [b.rng.randrange(4) for _ in range(seg)]  # where each plate's stretches start

    def axis(t):
        return Vector((x0 + (x1 - x0) * t, 0.0, 0.31 + 0.06 * t))  # the far end rests a little higher

    rings = []
    for i in range(n + 1):
        t, c = i / n, axis(i / n)
        r = 0.33 - 0.03 * t
        ring = []
        for k in range(seg):
            a = 2 * math.pi * k / seg
            rr = r * (1 + ridge[k] + (b.rng.uniform(-0.015, 0.015) if i else 0))
            ring.append(bm.verts.new(b.P @ (c + Vector((0, math.cos(a) * rr, math.sin(a) * rr)))))
        rings.append(ring)
    log, plates = [], {}
    for i in range(n):
        for k in range(seg):
            k1 = (k + 1) % seg
            f = bm.faces.new((rings[i][k], rings[i][k1], rings[i + 1][k1], rings[i + 1][k]))
            plates[f] = (k, (i + stagger[k]) // 4)
            log.append(f)
    log.append(bm.faces.new(rings[-1]))  # hidden in the snag
    # The sawn end: bands of growth rings inside the bark rim, round a heart a little
    # off center, so the outer bands follow the bark's ridges and the inner ones are round.
    heart = axis(0) + Vector((0, 0.03, -0.02))
    outer, cut = rings[0], {}
    for frac, color in ((0.9, "roof"), (0.82, "orange"), (0.68, "lsand"), (0.62, "orange"), (0.47, "sand"),
                        (0.42, "orange"), (0.27, "lsand"), (0.22, "orange"), (0.1, "sand")):
        inner = []
        for k in range(seg):
            a = 2 * math.pi * k / seg
            rr = 0.33 * frac * (1 + ridge[k] * frac ** 2)
            inner.append(bm.verts.new(b.P @ (heart.lerp(axis(0), frac) + Vector((0, math.cos(a) * rr, math.sin(a) * rr)))))
        for k in range(seg):
            k1 = (k + 1) % seg
            f = bm.faces.new((outer[k], outer[k1], inner[k1], inner[k]))
            cut[f] = color
            log.append(f)
        outer = inner
    center = bm.verts.new(b.P @ heart)
    for k in range(seg):
        f = bm.faces.new((outer[k], outer[(k + 1) % seg], center))
        cut[f] = "orange"
        log.append(f)
    bmesh.ops.recalc_face_normals(bm, faces=log)
    bm.normal_update()
    salt = b.rng.random()
    for f in log:
        if f in cut:
            c = cut[f]
        elif f.normal.z < -0.55:
            c = "dbark"  # in shadow underneath
        elif f in plates:
            r = random.Random(hash((salt,) + plates[f]))
            c = r.choices(list(bark), weights=list(bark.values()))[0]
        else:
            c = "wood"
        f[b.pal] = IDX[c]

    # The snag the log fell from: a leaning trunk flaring at its foot, lighter than the
    # log, its bark in long vertical strips.
    pts = [(1.62, 0.12, -0.05), (1.62, 0.12, 0.25), (1.6, 0.13, 0.7), (1.55, 0.15, 1.2), (1.47, 0.17, 1.7),
           (1.39, 0.18, 2.15), (1.33, 0.18, 2.45), (1.32, 0.18, 2.52)]
    radii = [0.46, 0.36, 0.3, 0.25, 0.2, 0.15, 0.11, 0.0]

    def snag_color(f):
        if f.normal.z > 0.7:
            return "sand"  # bare wood where it broke
        c = f.calc_center_median()
        strip = int((math.atan2(c.y - 0.15, c.x - 1.5) + math.pi) / (2 * math.pi) * 7)
        r = random.Random(hash((salt, "snag", strip, int(c.z / 0.6))))
        return r.choices(("lwood", "wood", "dbark"), weights=(4, 2, 1))[0]
    b.tube(pts, radii, seg=8, color=snag_color)
    # Two broken branches at the top: a long one up toward the log with a twig, a short
    # one straight up, and a stub lower down.
    b.tube([(1.34, 0.18, 2.4), (1.18, 0.2, 2.72), (1.02, 0.2, 2.98), (1.0, 0.2, 3.02)], [0.09, 0.06, 0.035, 0.0], seg=5, color=snag_color)
    b.tube([(1.08, 0.2, 2.86), (1.13, 0.22, 3.04), (1.135, 0.22, 3.06)], [0.03, 0.015, 0.0], seg=4, color=snag_color)
    b.tube([(1.33, 0.18, 2.4), (1.39, 0.16, 2.78), (1.4, 0.16, 2.83)], [0.08, 0.045, 0.0], seg=5, color=snag_color)
    b.tube([(1.45, 0.17, 2.0), (1.24, 0.17, 2.14), (1.2, 0.17, 2.16)], [0.06, 0.035, 0.0], seg=4, color=snag_color)
    for a in (55, 130, 300):  # roots splaying from its foot
        r = math.radians(a)
        b.limb((1.62 + 0.22 * math.cos(r), 0.12 + 0.22 * math.sin(r), 0.22),
               (1.62 + 0.55 * math.cos(r), 0.12 + 0.55 * math.sin(r), -0.02), 0.13, 0.05, 5, "wood")
    b.limb((1.3, 0.42, 0.22), (0.92, 0.85, 0.02), 0.05, 0.03, 4, "wood")  # a fallen branch under the log

    # Ivy climbing the snag's lower half in a loose spiral: leafy clumps hugging the bark
    # with leaves standing out of them and drooping.
    for j in range(13):
        z = 0.45 + j * 0.12 + b.rng.uniform(-0.04, 0.04)
        a = math.radians(-100 + j * 47 + b.rng.uniform(-15, 15))
        k = max(i for i in range(len(pts) - 1) if pts[i][2] <= z)  # the stretch of trunk it's on
        t = (z - pts[k][2]) / (pts[k + 1][2] - pts[k][2])
        core = Vector(pts[k]).lerp(Vector(pts[k + 1]), t)
        rad = radii[k] + (radii[k + 1] - radii[k]) * t
        out = Vector((math.cos(a), math.sin(a), 0))
        at = core + out * (rad + 0.02)
        b.ico(0.13, 1, loc=at, scale=(1, 1, 1.3), rot=(0, 0, b.rng.uniform(0, 90)), color=leafy, jit=0.03)
        for _ in range(7):
            d = out + Vector((b.rng.uniform(-0.9, 0.9), b.rng.uniform(-0.9, 0.9), b.rng.uniform(-0.7, 0.6)))
            leaf(at + d.normalized() * 0.08, d, b.rng.uniform(0.17, 0.25), 0.12, green)
    sprout((1.35, -0.25, 0.04), 5, 0.22, spread=(50, 80), droop=0.1)  # sprigs at its foot
    sprout((1.95, 0.35, 0.04), 4, 0.2, spread=(50, 80), droop=0.1)

    # A spiky tuft on the log by its sawn end, and a sprig farther along.
    sprout(axis(0.13) + Vector((0, -0.04, 0.28)), 12, 0.34, spread=(5, 60), width=0.32)
    sprout(axis(0.55) + Vector((0, 0.05, 0.3)), 3, 0.16, spread=(30, 70))

    # The little stump on the +Y side with a dome of leaves on top.
    stump = (-0.95, 0.66)
    b.lathe([(0.22, 0), (0.19, 0.06), (0.18, 0.26)], seg=8, loc=(*stump, 0),
            color=lambda f: "sand" if f.normal.z > 0.9 else {"wood": 2, "lwood": 1}, jit=0.01)
    dome = Vector((*stump, 0.46))
    b.ico(0.27, 1, loc=dome, scale=(1, 1, 0.9), color=leafy, jit=0.03, floor=0.24)
    for _ in range(40):
        a, z = b.rng.uniform(0, 2 * math.pi), b.rng.uniform(-0.35, 1.0)
        d = Vector((math.cos(a) * math.sqrt(1 - z * z), math.sin(a) * math.sqrt(1 - z * z), z))
        leaf(dome + d * 0.2, d + Vector((0, 0, 0.3)), b.rng.uniform(0.16, 0.22), 0.12, green)

    # Leaves fallen on the ground round about.
    for x, y in ((-0.3, -0.55), (0.6, -0.5), (0.2, 0.6), (-1.8, 0.3), (1.1, -0.75), (-0.4, 0.9)):
        a = b.rng.uniform(0, 2 * math.pi)
        leaf((x, y, 0.025), (math.cos(a), math.sin(a), 0.05), 0.13, 0.08, {"lgrass": 1, "grass": 1})


@asset("scenery")
def fountain_rain(b):
    """A rain fountain, about 3.4 m across and 2.4 m tall: a brass-bound glass globe with
    a raincloud inside, on a cream column ringed with brass, standing on a stone plinth in
    a round pool. Three brass spouts pour water into the pool, and a fourth stream spills
    over a low stone at the front of the basin wall. Little glass vials hang off the globe
    on brass pipes, there's a porthole and a valve wheel, and pearls glow on the cap and
    vials. Mossy stone blocks make the basin wall, with boulders, leaves and white flowers
    round its foot. Faces facing -Y are its front. The glass, water and pearls glow."""
    bm = b.bm
    brass = {"brass": 3, "yellow": 1, "orange": 1}
    stone = {"stone": 4, "lstone": 2, "dstone": 1}
    glass = {"cyan": 5, "sky": 1}
    G, R = Vector((0, 0, 1.68)), 0.55  # the globe

    def leaf(base, direction, length, width, color):
        """A pointed leaf, folded a little along its midrib, two-sided."""
        d = Vector(direction).normalized()
        side = d.cross(Vector((0, 0, 1)))
        if side.length < 1e-3:
            side = Vector((1, 0, 0))
        side.normalize()
        up = side.cross(d).normalized()
        base = Vector(base)
        mid = base + d * length * 0.45
        tip = base + d * length - up * length * 0.12  # the tip droops
        pts = [base, mid + side * width / 2 - up * width * 0.12, tip, mid - side * width / 2 - up * width * 0.12,
               mid + up * width * 0.06]
        for sgn in (1, -1):
            vs = [bm.verts.new(b.P @ (q + up * 0.003 * sgn)) for q in pts]
            for t in ((0, 1, 4), (4, 1, 2), (0, 4, 3), (4, 2, 3)):
                f = bm.faces.new([vs[i] for i in (t if sgn > 0 else t[::-1])])
                f[b.pal] = IDX[b._resolve(color, f)]

    def sprout(at, count, length):
        """A tuft of leaves fanning out and up from one spot."""
        a0 = b.rng.uniform(0, 2 * math.pi)
        for k in range(count):
            a = a0 + 2 * math.pi * (k + b.rng.uniform(-0.25, 0.25)) / count
            tilt = math.radians(b.rng.uniform(35, 80))
            d = Vector((math.cos(a) * math.sin(tilt), math.sin(a) * math.sin(tilt), math.cos(tilt) - 0.1))
            ln = length * b.rng.uniform(0.75, 1.15)
            leaf(at, d, ln, ln * 0.6, {"lgrass": 2, "grass": 2, "toxic": 1})

    def out(az, r, z):
        a = math.radians(az)
        return Vector((r * math.cos(a), r * math.sin(a), z))

    # Boulders round the foot, then the basin wall of stone blocks with moss in the
    # joints. The block at the front is lower: the pool spills over it.
    for k in range(18):
        az = 360 * k / 18 + b.rng.uniform(-5, 5)
        v = b.sphere(0.22 * b.rng.uniform(0.85, 1.1), 7, 5, loc=out(az, 1.58, 0.1), scale=(1.0, 1.3, 0.75),
                     rot=(0, 0, az), color=stone, jit=0.02)
        b.paint(v, lambda f: {"olive": 1, "grass": 1} if f.normal.z > 0.8 and b.rng.random() < 0.3 else stone)
    for k in range(16):
        az = 360 * k / 16 - 90
        top = 0.5 if k == 0 else 0.62
        with b.at(rot=(0, 0, az)):
            b.box((0.3, 0.55, top - 0.05), loc=(1.3, 0, 0.05 + (top - 0.05) / 2), jit=0.012,
                  color=lambda f: "lstone" if f.normal.z > 0.8 else stone)
        with b.at(rot=(0, 0, az + 360 / 32)):
            b.box((0.32, 0.05, 0.5), loc=(1.3, 0, 0.32), color={"olive": 2, "grass": 1})

    # The pool, its water spreading out from the column to the wall, and the stream
    # spilling over the front of the wall. Poured water (glow="flow") gets flow
    # coordinates, so the engine's shader ripples it along the way it runs.
    def flow_strip(path, half, color):
        """A sheet of water following `path` (center points), `half` wide either side,
        u running along it in meters."""
        u, prev, rows = 0.0, None, []
        for i, p in enumerate(path):
            p = Vector(p)
            d = (Vector(path[min(i + 1, len(path) - 1)]) - Vector(path[max(i - 1, 0)])).normalized()
            side = d.cross(Vector((0, 0, 1))).normalized()
            u += (p - prev).length if prev is not None else 0.0
            prev = p
            row = [bm.verts.new(b.P @ (p + side * w)) for w in (-half, half)]
            for v, w in zip(row, (-half, half)):
                b.flow[v] = (u, w)
            rows.append(row)
        for r0, r1 in zip(rows, rows[1:]):
            bm.faces.new((r0[0], r0[1], r1[1], r1[0]))
        b.paint([v for r in rows for v in r], color, glow="flow")

    # 33 vertices a ring: the last doubles the first, so v can run on round without wrapping.
    rings = [[bm.verts.new(out(360 * k / 32, r, 0.52)) for k in range(33)] for r in (0.66, 1.2)]
    for r, ring in zip((0.66, 1.2), rings):
        for k, v in enumerate(ring):
            b.flow[v] = (r, 2 * math.pi * 0.93 * k / 32)  # u outward, v round the pool
    for k in range(32):
        bm.faces.new((rings[0][k], rings[1][k], rings[1][k + 1], rings[0][k + 1]))
    b.paint(rings[0] + rings[1], "cyan", glow="flow")
    flow_strip([(0, -1.15, 0.53), (0, -1.45, 0.53), (0, -1.47, 0.45), (0, -1.49, 0.25), (0, -1.5, 0.06)], 0.15,
               "sky")
    b.ico(0.12, 1, loc=(0, -1.55, 0.06), scale=(1.6, 1, 0.5), color={"white": 1, "sky": 1}, glow=True)

    # The plinth, a brass foot ring studded with bolts, the cream column and the brass
    # collar the globe sits in.
    b.lathe([(0.68, 0.05), (0.68, 0.6), (0.62, 0.66)], seg=16,
            color=lambda f: "lstone" if f.normal.z > 0.8 else stone, jit=0.01)
    b.lathe([(0.52, 0.64), (0.52, 0.76), (0.46, 0.8)], seg=16, color=brass)
    for k in range(12):
        b.box((0.04, 0.04, 0.04), loc=out(30 * k + 15, 0.52, 0.7), rot=(0, 0, 30 * k + 15), color="yellow")
    b.cyl(0.38, 0.38, 0.4, seg=10, loc=(0, 0, 1.0), color=lambda f: "white" if f.normal.z > 0.5 else "bone")
    b.lathe([(0.4, 1.16), (0.5, 1.18), (0.5, 1.26), (0.42, 1.3)], seg=16, color=brass)
    for k in range(8):
        b.box((0.035, 0.035, 0.035), loc=out(45 * k, 0.5, 1.22), rot=(0, 0, 45 * k), color="yellow")

    # The globe: turquoise glass with a raincloud inside, seen through it as a band of
    # puffy white with streaks of rain falling from it.
    def globe(f):
        d = (f.calc_center_median() - G).normalized()
        a = math.atan2(d.y, d.x)
        puff = 0.32 * abs(math.sin(a * 2)) ** 0.7 + 0.1 * abs(math.sin(a * 6))
        if -0.02 < d.z < puff - 0.08:
            return "white"  # clouds: a row of puffs with clear glass between them
        if -0.55 < d.z < -0.06 and puff > 0.2 and int((a + math.pi) * 9) % 3 == 0:
            return "sky"  # rain
        if d.z > 0.45 and d.x < -0.2:
            return "sky"  # a glint
        return "cyan"
    b.paint(b.sphere(R, 20, 14, loc=G), globe, glow=True)
    for az in (0, 90):  # brass straps over the top
        b.ring(R + 0.02, 0.045, seg=20, width=0.07, loc=G, rot=(90, 0, az), color=brass)
    b.ring(R * 0.92, 0.05, seg=20, width=0.06, loc=G - Vector((0, 0, 0.2)), color=brass)
    # The cap, with a pearl on top.
    b.lathe([(0.32, 2.12), (0.32, 2.18), (0.22, 2.24), (0.13, 2.27), (0.13, 2.32), (0.0, 2.33)], seg=14,
            color=brass)
    for k in range(10):
        b.box((0.035, 0.035, 0.035), loc=out(36 * k, 0.3, 2.19), rot=(0, 0, 36 * k), color="yellow")
    b.ico(0.075, 1, loc=(0, 0, 2.39), color="white", glow=True)

    # A porthole on the globe's front-left, and a valve wheel on the column below it.
    d = out(-125, 1, -0.2).normalized()
    p = G + d * (R - 0.02)
    b.limb(p, p + d * 0.12, 0.12, 0.12, 10, brass)
    b.limb(p + d * 0.12, p + d * 0.13, 0.075, 0.075, 10, "black")
    with b.at(rot=(0, 0, -60)):
        b.limb((0.36, 0, 0.98), (0.5, 0, 0.98), 0.025, 0.025, 6, brass)
        b.ring(0.1, 0.022, seg=10, loc=(0.5, 0, 0.98), rot=(0, 90, 0), color=brass)
        b.box((0.02, 0.2, 0.025), loc=(0.5, 0, 0.98), color=brass)
        b.box((0.02, 0.025, 0.2), loc=(0.5, 0, 0.98), color=brass)
    with b.at(rot=(0, 0, -20)):
        b.box((0.1, 0.18, 0.16), loc=(0.39, 0, 0.98), color=brass)  # a little brass box

    # Glass vials on brass pipes, each fed from the globe and draining into the column.
    for az, h in ((10, 1.95), (150, 1.9), (215, 1.55)):
        with b.at(rot=(0, 0, az)):
            x = 0.78
            vz = h - 0.38
            b.limb((R - 0.05, 0, h), (x, 0, h), 0.045, 0.045, 6, brass)
            b.ico(0.06, 1, loc=(x, 0, h), color=brass)
            b.limb((x, 0, h), (x, 0, vz + 0.24), 0.045, 0.045, 6, brass)
            b.cyl(0.08, 0.1, 0.06, seg=10, loc=(x, 0, vz + 0.2), color=brass)
            b.sphere(0.13, 10, 8, loc=(x, 0, vz), scale=(1, 1, 1.3), color=glass, glow=True)
            b.cyl(0.1, 0.07, 0.06, seg=10, loc=(x, 0, vz - 0.19), color=brass)
            b.ico(0.045, 1, loc=(x, 0, vz + 0.26), color="white", glow=True)
            b.limb((x, 0, vz - 0.2), (x, 0, 1.05), 0.04, 0.04, 6, brass)
            b.ico(0.055, 1, loc=(x, 0, 1.05), color=brass)
            b.limb((x, 0, 1.05), (0.36, 0, 1.0), 0.04, 0.04, 6, brass)

    # Three spouts pouring into the pool.
    for az in (-90, -160, -20):
        with b.at(rot=(0, 0, az)):
            b.limb((0.34, 0, 0.88), (0.68, 0, 0.88), 0.075, 0.075, 8, brass)
            b.limb((0.64, 0, 0.88), (0.72, 0, 0.88), 0.11, 0.1, 8, brass)
            b.limb((0.72, 0, 0.88), (0.73, 0, 0.88), 0.065, 0.065, 8, "black")
            path = [Vector(p) for p in ((0.72, 0, 0.86), (0.8, 0, 0.83), (0.86, 0, 0.74), (0.89, 0, 0.62),
                                        (0.9, 0, 0.51))]
            rings = b.tube(path, [0.055, 0.06, 0.06, 0.065, 0.07], seg=6, color="sky", glow="flow")
            u = 0.0
            for i, ring in enumerate(rings):
                u += (path[i] - path[i - 1]).length if i else 0.0
                for k, v in enumerate(ring):
                    # Falling: ripples twice as close and fast. v mirrors round the tube so it has no seam.
                    b.flow[v] = (u * 2.0, 0.06 * min(k, 6 - k))
            b.ico(0.09, 1, loc=(0.9, 0, 0.52), scale=(1.4, 1.4, 0.4), color={"white": 1, "sky": 1}, glow=True)

    # Leaves and white flowers among the boulders and along the wall.
    for k in range(14):
        az = 360 * k / 14 + b.rng.uniform(-8, 8)
        if abs((az + 90 + 180) % 360 - 180) < 12:
            continue  # leave the spill clear
        sprout(out(az, b.rng.uniform(1.45, 1.75), b.rng.uniform(0.18, 0.32)), b.rng.randint(4, 6), 0.2)
        if k % 2:
            fp = out(az + 4, 1.62, 0.36)
            for j in range(4):
                b.box((0.06, 0.025, 0.01), loc=fp, rot=(0, -15, 45 * j + az), color="white")
            b.ico(0.02, 1, loc=fp + Vector((0, 0, 0.01)), color="yellow")
    for az in (40, 130, 250, 320):  # moss on the plinth
        sprout(out(az, 0.66, 0.6), 3, 0.12)


@asset("enemies")
def enemy_buzzard(b):
    """Common buzzard soaring, faces -Y, life size: 0.5 m from beak to tail tip and 1.6 m
    across its spread wings, with its origin at the middle of its body (hover it in game).
    A stocky raptor in mottled brown: a pale, streaked breast and belly, a dark brown back
    and head, a fierce brow over each amber eye and a short yellow-based hooked beak. Its
    wings are broad and held in a shallow V, every feather its own piece: rows of brown
    coverts over the pale-barred secondaries, and long, dark primaries splayed out at the
    tips like fingers. Its tail is a broad fan, banded dark near the end. Its yellow feet,
    with black talons, hang tucked under its belly.

    Rigged for a soaring and flapping animation (rest pose as modeled, wings spread
    level). Sides are its own: l is +X.
      body (root, at the middle of the body) > head
      body > wing_<side>_0 (shoulder to elbow) > wing_<side>_1 (to the wrist) > wing_<side>_2 (to the tip of the hand)
      body > tail_0 (root) > tail_1 (tip)
      body > leg_<side> (hip to ankle)
    Each feather follows the bone it grows from, blended across a joint when it grows
    near one, so the wings fold and flap without gaps."""
    S = 0.01  # laid out in centimeters
    sides = {"l": 1, "r": -1}

    def cm(*p):
        return Vector(p) * S

    # Wing joints (left side; the right mirrors in X): shoulder, elbow, wrist, hand tip.
    wing = [Vector((6.0, -4.0, 3.5)), Vector((21.0, -1.0, 4.0)), Vector((39.0, -5.0, 4.5)), Vector((60.0, -1.0, 4.0))]
    tail = [Vector((0, 15.0, 0.0)), Vector((0, 22.0, -0.4)), Vector((0, 30.0, -0.8))]
    hips = {side: (Vector((s * 3.5, -2.0, -5.0)), Vector((s * 3.8, -4.5, -11.5))) for side, s in sides.items()}
    head_c = Vector((0, -19.0, 6.5))

    b.bone("body", cm(0, 0, 0), cm(0, -8, 1.0))
    b.bone("head", cm(0, -12.0, 3.0), cm(0, -25.0, 6.0), "body")
    for side, s in sides.items():
        j = [cm(p.x * s, p.y, p.z) for p in wing]
        b.bone(f"wing_{side}_0", j[0], j[1], "body")
        b.bone(f"wing_{side}_1", j[1], j[2], f"wing_{side}_0")
        b.bone(f"wing_{side}_2", j[2], j[3], f"wing_{side}_1")
    b.bone("tail_0", cm(*tail[0]), cm(*tail[1]), "body")
    b.bone("tail_1", cm(*tail[1]), cm(*tail[2]), "tail_0")
    for side, (hip, ankle) in hips.items():
        b.bone(f"leg_{side}", cm(*hip), cm(*ankle), "body")
    b.P = M(scale=S)

    def mark():
        return len(b.bm.verts)

    def since(m):
        return [v for v in list(b.bm.verts)[m:] if v.is_valid]

    def local(f):
        return f.calc_center_median() / S

    def oval_tube(sections, seg=10, color="wood"):
        """Tube through `sections` of (center, half-width, half-height); 0 closes to a point."""
        rings = b.tube([c for c, _, _ in sections], [1.0 if w > 0 else 0.0 for _, w, _ in sections],
                       seg=seg, color=color)
        for ring, (c, w, h) in zip(rings, sections):
            c = b.P @ Vector(c)
            for v in ring:
                d = v.co - c
                v.co = c + Vector((d.x * w, d.y * w, d.z * h))
        return rings

    def feather(root, u, length, width, color, thick=0.35, droop=0.5, tip=0.5):
        """A flat feather from `root` along the unit vector `u`, its flat side up, widest
        a third of the way out and rounded at the tip, drooping a little."""
        root, u = Vector(root), Vector(u).normalized()
        v = u.cross(Vector((0, 0, 1)))
        if v.length < 1e-6:
            v = Vector((1, 0, 0))
        v.normalize()
        n = v.cross(u)
        if n.z < 0:
            n = -n
        outline = [(0, -0.25), (0.3, -0.5), (0.7, -0.45), (0.97, -0.2 * tip), (0.97, 0.2 * tip), (0.7, 0.45),
                   (0.3, 0.5), (0, 0.25)]
        top = [root + u * length * a + v * width * c - n * droop * a * a for a, c in outline]
        coords = top + [p - n * thick for p in top]
        k = len(outline)
        faces = [tuple(range(k)), tuple(range(2 * k - 1, k - 1, -1))]
        faces += [(i, (i + 1) % k, k + (i + 1) % k, k + i) for i in range(k)]
        return b.poly(coords, faces, color=color)

    # Body: a deep-chested barrel, pale and streaked beneath, dark brown above. Its
    # front, inside the neck, blends into `head`.
    def body_color(f):
        c = local(f)
        if c.z < 0.5 and c.y < 14:
            return {"lsand": 3, "sand": 2, "white": 1, "dirt": 2}
        return {"wood": 3, "dirt": 3, "lwood": 1}
    m = mark()
    oval_tube([((0, 22.0, -0.4), 0.5, 0.4), ((0, 17.0, 0.0), 3.5, 3.0), ((0, 10.0, 0.3), 6.5, 5.5),
               ((0, 0.0, 0.8), 8.5, 7.5), ((0, -8.0, 1.8), 8.0, 7.2), ((0, -14.0, 3.2), 5.5, 5.5),
               ((0, -17.5, 4.5), 0.0, 0.0)], seg=12, color=body_color)
    for v in since(m):
        w = smoothstep(-9.0, -15.0, v.co.y / S)
        b.weigh([v], {k: x for k, x in (("body", 1 - w), ("head", w)) if x > 0})

    # Head: a broad, flat-crowned skull, dark above and pale at the throat, with a heavy
    # brow over an amber eye and a short hooked beak.
    def head_color(f):
        c = local(f) - head_c
        if c.z < -1.5 and c.y < 1.0:
            return {"lsand": 2, "sand": 1, "white": 1}
        return {"dirt": 3, "wood": 2}
    m = mark()
    def on_head(x, y, z):
        return tuple(head_c + Vector((x, y, z)))
    b.ico(1, 2, loc=head_c, scale=(5.6, 6.0, 5.2), color=head_color)
    for s in (-1, 1):
        b.ico(1, 1, loc=on_head(s * 4.3, -3.6, 2.5), scale=(1.6, 3.0, 1.0), rot=(0, 0, s * -25), color="dbark")  # brow
        b.ico(1, 1, loc=on_head(s * 4.7, -3.2, 0.9), scale=(0.9, 1.7, 1.7), color="orange")  # amber eye
        b.ico(1, 0, loc=on_head(s * 5.35, -3.4, 0.9), scale=(0.35, 0.75, 0.75), color="black")  # pupil
        b.ico(1, 0, loc=on_head(s * 5.45, -3.0, 1.45), scale=(0.2, 0.3, 0.3), color="white")  # glint
    # Beak: yellow cere at the base, then a dark hooked bill curving down to a point.
    oval_tube([(on_head(0, -4.8, 0.2), 2.6, 1.9), (on_head(0, -6.6, -0.3), 2.2, 1.7)], seg=8, color="yellow")
    oval_tube([(on_head(0, -6.4, -0.2), 2.1, 1.7), (on_head(0, -8.2, -0.5), 1.5, 1.5),
               (on_head(0, -9.4, -1.5), 0.9, 1.0), (on_head(0, -9.6, -3.0), 0.0, 0.0)], seg=8, color="bone")
    b.ico(1, 0, loc=on_head(0, -7.0, -2.2), scale=(1.0, 1.4, 0.45), color="black")  # gape line
    b.ico(1, 0, loc=on_head(-0.9, -8.0, 0.4), scale=(0.28, 0.28, 0.28), color="black")  # nostrils
    b.ico(1, 0, loc=on_head(0.9, -8.0, 0.4), scale=(0.28, 0.28, 0.28), color="black")
    b.weigh(since(m), {"head": 1.0})

    # Tail: a broad fan of ten brown feathers, pale-barred near the base and with a dark
    # band and a pale fringe at the end. Each bends from `tail_0` into `tail_1`.
    m = mark()
    oval_tube([((0, 12.0, 1.5), 5.5, 2.2), ((0, 18.0, 1.0), 4.2, 1.2), ((0, 23.0, 0.2), 2.5, 0.6),
               ((0, 25.0, -0.2), 0.0, 0.0)], seg=8, color="wood")
    fan = 10
    for k in range(fan):
        x = (k + 0.5) / fan * 2 - 1
        a = math.radians(28 * x)
        u = Vector((math.sin(a), math.cos(a), -0.1))
        length = 17.0 - 2.0 * abs(x)
        root = tail[0] + Vector((x * 1.4, -2.0, -0.04 * abs(x)))
        feather(root, u, length, 4.2, {"wood": 3, "lwood": 1, "dirt": 1}, droop=1.0, tip=0.9)
        feather(root + u * (length - 6.0) + Vector((0, 0, 0.1)), u, 4.6, 4.0, "dbark", droop=0.4, tip=0.9)
        feather(root + u * (length - 1.4) + Vector((0, 0, 0.1)), u, 1.5, 3.4, "lsand", droop=0.2, tip=0.9)
    for v in since(m):
        y = v.co.y / S
        w1 = smoothstep(22.0, 30.0, y)
        w0 = smoothstep(14.0, 18.0, y) - w1
        b.weigh([v], {k: x for k, x in (("body", 1 - w0 - w1), ("tail_0", w0), ("tail_1", w1)) if x > 0})

    # Wings, broad and level. A thick leading edge runs out along the bones, and under
    # rows of coverts the flight feathers fan out behind it: pale-barred secondaries along
    # the forearm and long dark primaries from the hand, splayed at the tip like fingers.
    def chain_point(p):
        i = min(int(p), 2)
        return i, p - i, wing[i].lerp(wing[i + 1], p - i)

    def wing_weights(side, i, t):
        bones = [f"wing_{side}_{k}" for k in range(3)]
        prev = bones[i - 1] if i > 0 else "body"
        if t > 0.8 and i < 2:
            k = (t - 0.8) / 0.4
            return {bones[i]: 1 - k, bones[i + 1]: k}
        if t < 0.2:
            k = (0.2 - t) / 0.4
            return {bones[i]: 1 - k, prev: k}
        return {bones[i]: 1.0}

    for side, s in sides.items():
        def grow(p, angle, length, width, color, lift=0.0, droop=0.5, tip=0.5):
            """A feather at `p` along the bones, `angle` degrees round from straight back
            toward the tip, skinned to the bones at its root."""
            i, t, root = chain_point(p)
            a = math.radians(angle)
            m = mark()
            feather(Vector((root.x * s, root.y, root.z + lift)), (s * math.sin(a), math.cos(a), 0),
                    length, width, color, droop=droop, tip=tip)
            b.weigh(since(m), wing_weights(side, i, t))

        # Leading edge: shoulder to hand tip.
        m = mark()
        pts = [Vector((2.0, -2.5, 3.0))] + wing
        oval_tube([((p.x * s, p.y, p.z), r, r * 0.55) for p, r in zip(pts, (4.2, 3.4, 2.4, 1.8, 0.0))],
                  seg=8, color={"wood": 2, "dirt": 1})
        joints = [cm(p.x * s, p.y, p.z) for p in pts]
        bones = ["body"] + [f"wing_{side}_{k}" for k in range(3)]
        for v in since(m):
            best = None
            for i, (a, c) in enumerate(zip(joints, joints[1:])):
                d = c - a
                t = min(max((v.co - a).dot(d) / d.length_squared, 0.0), 1.0)
                dist = (v.co - (a + d * t)).length
                if best is None or dist < best[0]:
                    best = (dist, i, t)
            _, i, t = best
            w = {bones[i]: 1.0}
            if t > 0.8 and i + 1 < len(bones):
                k = (t - 0.8) / 0.4
                w = {bones[i]: 1 - k, bones[i + 1]: k}
            elif t < 0.2 and i > 0:
                k = (0.2 - t) / 0.4
                w = {bones[i]: 1 - k, bones[i - 1]: k}
            b.weigh([v], w)

        # Primaries: seven long dark feathers fingering out from the hand, outermost first.
        for k in range(7):
            q = 6 - k
            x = q / 6
            grow(2.0 + 0.95 * x, 6 + 78 * x, 21.0 + 7.0 * math.sin(math.pi * (0.25 + 0.7 * x)), 5.4,
                 {"dbark": 2, "dirt": 3, "wood": 1}, lift=-0.1 - 0.05 * k, droop=1.2, tip=0.45)
        # Secondaries: nine along the forearm, barred pale and dark.
        for k in range(9):
            q = 8 - k
            x = q / 8
            grow(0.45 + 1.55 * x, -8 + 24 * x, 18.5 + 3.0 * x, 6.6,
                 {"lwood": 2, "wood": 2, "lsand": 1, "dirt": 1}, lift=-0.15 - 0.04 * k, droop=1.0, tip=0.85)
        # Greater and median coverts, then lesser coverts along the front of the arm.
        for k in range(8):
            x = k / 7
            grow(0.4 + 1.7 * x, -6 + 40 * x, 11.0, 5.8, {"wood": 3, "dirt": 2, "lwood": 1}, lift=0.3, droop=0.5, tip=0.85)
        for k in range(10):
            x = k / 9
            grow(0.35 + 1.9 * x, -4 + 26 * x, 7.0, 5.4, {"dirt": 3, "wood": 2}, lift=0.55, droop=0.3, tip=0.85)
        for k in range(8):
            x = k / 7
            grow(0.3 + 1.9 * x, -2 + 22 * x, 4.0, 4.6, {"dirt": 2, "wood": 2, "lwood": 1}, lift=0.8, droop=0.2, tip=0.85)

    # Legs: feathered thighs tucked into the belly, yellow legs with four toes and black
    # talons, hanging under it.
    for side, s in sides.items():
        hip, ankle = hips[side]
        m = mark()
        b.ico(1, 1, loc=(s * 3.8, -1.8, -4.2), scale=(2.8, 3.8, 3.2), color={"lwood": 2, "lsand": 1, "wood": 1})
        b.tube([hip + Vector((0, 0, 0.5)), hip.lerp(ankle, 0.5), ankle], [1.1, 0.85, 0.9], seg=5, color="yellow")
        for dx, dy, dz in ((0.9, -3.2, -0.6), (-0.4, -3.4, -0.7), (1.0, 2.0, -0.7), (-0.2, 2.2, -0.6)):
            toe = ankle + Vector((s * dx, dy, dz))
            mid = ankle.lerp(toe, 0.55) + Vector((0, 0, 0.4))
            b.tube([ankle, mid, toe], [0.6, 0.5, 0.4], seg=4, color="yellow")
            b.tube([toe, toe + Vector((0, dy * 0.2, -1.0)), toe + Vector((0, dy * 0.3, -1.9)), toe + Vector((0, dy * 0.2, -2.3))],
                   [0.45, 0.35, 0.2, 0.0], seg=4, color="black")
        for v in since(m):
            w = smoothstep(-3.0, -7.0, v.co.z / S)
            b.weigh([v], {k: x for k, x in (("body", 1 - w), (f"leg_{side}", w)) if x > 0})


@asset("enemies")
def enemy_butterfly(b):
    """A monarch butterfly, faces -Y, about 0.6 m across its spread wings (game size, not
    life size) and 0.35 m long to the tips of its antennae, with its origin at the middle
    of its body (hover it in game). Its body is black, speckled with white on the head and
    thorax, with a long dark abdomen behind; two clubbed antennae sweep forward and up, and
    six thin legs hang under it. The wings are spread nearly flat and raised a little:
    long pointed forewings and rounded hindwings, orange cells between inky black veins,
    deep red-orange at the forewings' base and yellow-orange toward the hindwings' edges,
    framed by black borders set with a row of white spots, and a few orange spots in the
    black near the forewings' tips. The wings are two-sided.

    Rigged for a flying animation (rest pose as modeled, wings spread). Sides are its own:
    l is +X.
      body (root) > abdomen
      body > wing_<side>_0 (the forewing), wing_<side>_1 (the hindwing)
    Each wing is skinned whole to its bone, the abdomen to its own, the rest to the body."""
    bm = b.bm
    sides = {"l": 1, "r": -1}
    fore_root, hind_root = Vector((0.02, -0.03, 0.015)), Vector((0.02, 0.0, 0.01))

    def X(p, s):
        return Vector((p[0] * s, p[1], p[2]))

    # Skeleton (before any geometry: adding the weight layer invalidates vertices).
    b.bone("body", (0, 0.02, 0), (0, -0.09, 0))
    b.bone("abdomen", (0, 0.02, -0.005), (0, 0.17, -0.045), "body")
    for side, s in sides.items():
        b.bone(f"wing_{side}_0", X(fore_root, s), X((0.26, -0.11, 0.06), s), "body")
        b.bone(f"wing_{side}_1", X(hind_root, s), X((0.15, 0.13, 0.04), s), "body")

    def speckled(f):
        return "white" if b.rng.random() < 0.14 else "black"

    # Head, with big dark eyes, and the thorax, both black speckled with white.
    b.ico(0.03, 1, loc=(0, -0.075, 0.0), color=speckled)
    for s in sides.values():
        b.ico(0.013, 1, loc=(0.022 * s, -0.088, 0.006), color="gunmetal")
    b.ico(0.036, 1, loc=(0, -0.025, 0.0), scale=(0.9, 1.4, 0.95), color=speckled)
    # The abdomen, banded dark grey and black.
    m = len(bm.verts)
    path = [(0, 0.015, -0.004), (0, 0.06, -0.012), (0, 0.1, -0.024), (0, 0.14, -0.036), (0, 0.175, -0.047),
            (0, 0.185, -0.05)]
    b.tube(path, [0.026, 0.028, 0.025, 0.02, 0.012, 0.0], seg=7,
                   color=lambda f: "black" if int((f.calc_center_median().y + 0.01) / 0.022) % 2 else "dstone")
    b.weigh([v for v in list(bm.verts)[m:] if v.is_valid], {"abdomen": 1.0})
    for s in sides.values():
        # Antennae with clubbed tips, and three pairs of thin legs.
        tip = Vector((0.05 * s, -0.2, 0.085))
        b.limb((0.01 * s, -0.095, 0.015), tip, 0.003, 0.003, 3, "black")
        b.ico(0.008, 1, loc=tip, scale=(1, 1.6, 1), color="black")
        for y in (-0.045, -0.025, -0.005):
            knee = Vector((0.05 * s, y - 0.005, -0.045))
            b.limb((0.012 * s, y, -0.02), knee, 0.005, 0.004, 3, "black")
            b.limb(knee, (0.062 * s, y + 0.02, -0.095), 0.004, 0.003, 3, "black")

    # The wings: a fan of faces from the root, columns of orange cells between narrow black
    # veins, rings of cells out to a black border with a row of white spots.
    def wing(side, s, root, outline, fore):
        """outline: (angle, reach) round the root, the angle in degrees from straight out
        (+X) toward the front, from the leading edge back to the trailing one."""
        cells = 6
        stops = []  # (fraction across the fan, column: None for a vein, else 0-2 across a cell)
        for k in range(cells):
            stops += [(k + 0.0, None), (k + 0.18, 0), (k + 0.45, 1), (k + 0.73, 2)]
        stops.append((cells, None))
        a0, a1 = outline[0][0], outline[-1][0]
        rings = [0.04, 0.16, 0.48, 0.54, 0.76, 0.84, 0.93, 1.0]

        def reach(a):
            for (x0, r0), (x1, r1) in zip(outline, outline[1:]):
                if x1 <= a <= x0:
                    return r0 + (r1 - r0) * (x0 - a) / (x0 - x1)
            return outline[-1][1]

        def color(col, ring):
            k, sub = int(stops[col][0]), stops[col][1]
            vein = sub is None
            edge = fore and k == 0 and sub == 0  # the forewing's black leading edge
            if ring == 0 or ring >= 4 or vein or edge:
                if ring == 5 and sub == 1:
                    return "white"  # the row of spots in the border
                if ring == 6 and vein and k % 2:
                    return "white"  # smaller spots between them, at the very edge
                if fore and ring == 4 and sub == 1 and k in (1, 2):
                    return "yellow"  # orange spots in the black by the tip
                return "black"
            if ring == 2:
                return "black" if fore else "orange"  # the crossvein closing the forewing's cells
            if fore:
                return "red" if ring == 1 else "orange"
            return "orange" if ring == 1 else "yellow"

        for sgn in (1, -1):
            grid = []
            for t, _ in stops:
                a = math.radians(a0 + (a1 - a0) * t / cells)
                r = reach(math.degrees(a))
                col = []
                for f in rings:
                    d = r * f
                    p = root + X((math.cos(a) * d, -math.sin(a) * d, d * math.tan(math.radians(10)) + 0.0015 * sgn), s)
                    col.append(bm.verts.new(p))
                grid.append(col)
            for i in range(len(stops) - 1):
                for j in range(len(rings) - 1):
                    q = (grid[i][j], grid[i + 1][j], grid[i + 1][j + 1], grid[i][j + 1])
                    f = bm.faces.new(q if (sgn > 0) == (s > 0) else q[::-1])
                    f[b.pal] = IDX[color(i, j)]
            b.weigh([v for col in grid for v in col], {f"wing_{side}_{0 if fore else 1}": 1.0})

    for side, s in sides.items():
        wing(side, s, fore_root, [(34, 0.27), (26, 0.31), (14, 0.31), (2, 0.28), (-14, 0.22), (-30, 0.16),
                                  (-44, 0.11), (-56, 0.08)], True)
        wing(side, s, hind_root, [(8, 0.12), (-4, 0.17), (-22, 0.2), (-42, 0.21), (-62, 0.2), (-80, 0.16),
                                  (-95, 0.12), (-106, 0.08)], False)


@asset("scenery")
def house_belfry(b):
    """A white plastered house with a steep terracotta roof and a little belfry on its
    ridge, about 8.9 x 6.9 m and 10.2 m tall to the belfry's spike, its front (a gable
    end with the door) toward -Y. The house is 5 x 6 m with walls 4.2 m high and a roof
    pitched at about 54 degrees, its ridge running front to back; warm white plaster with
    sandstone quoins up the corners, orange brick showing through where the plaster has
    flaked, and small windows in sandstone frames. Both gable ends have a plank door in a
    dark wooden frame. The roof is rows of overlapping clay tiles in mixed terracotta
    shades over dark bargeboards, with a ridge cap. The belfry, toward the back of the
    ridge, is a plastered base with four sandstone posts round a bronze bell under a
    tiled pyramid roof and an iron spike. A lean-to shed against the -X side has a tiled
    roof sloping away from the house, a front of vertical boards with a hinged plank door,
    and plastered sides with small windows."""
    W, D, H = 2.5, 3.0, 4.2  # the house's half width (X), half depth (Y) and wall height
    RIDGE = H + 3.4
    pitch = math.atan2(RIDGE - H, W)
    plaster = "white"
    stone = {"lsand": 3, "sand": 1}
    tile = {"orange": 6, "yellow": 2, "roof": 1}
    planks = ("wood", "lwood")

    # Faces of the walls: (origin, turn) for a frame whose local X runs along the wall
    # and local -Y points out of it.
    faces = {"front": ((0, -D, 0), (0, 0, 0)), "back": ((0, D, 0), (0, 0, 180)), "right": ((W, 0, 0), (0, 0, 90)),
             "left": ((-W, 0, 0), (0, 0, -90))}

    def window(u, z, w, h):
        """A small window in a sandstone frame: dark glass behind a wooden cross."""
        b.box((w + 0.2, 0.1, 0.14), (u, -0.05, z + h / 2 + 0.07), color=stone)
        b.box((w + 0.28, 0.14, 0.12), (u, -0.07, z - h / 2 - 0.06), color=stone)
        for x in (u - w / 2 - 0.06, u + w / 2 + 0.06):
            b.box((0.12, 0.1, h), (x, -0.05, z), color=stone)
        b.box((w, 0.04, h), (u, -0.015, z), color="black")
        b.box((0.04, 0.06, h), (u, -0.03, z), color="dbark")
        b.box((w, 0.06, 0.04), (u, -0.03, z + h * 0.15), color="dbark")

    def door(u, w, h, hinges=False):
        """A plank door in a dark wooden frame, with an iron ring (or strap hinges)."""
        b.box((w + 0.26, 0.12, 0.14), (u, -0.06, h + 0.07), color="dbark")
        for x in (u - w / 2 - 0.07, u + w / 2 + 0.07):
            b.box((0.14, 0.12, h + 0.14), (x, -0.06, h / 2), color="dbark")
        n = 4
        for k in range(n):
            b.box((w / n - 0.012, 0.06, h), (u - w / 2 + (k + 0.5) * w / n, -0.03, h / 2), color=planks[k % 2])
        if hinges:
            for z in (0.35, h - 0.35):
                b.box((w * 0.55, 0.03, 0.06), (u - w * 0.2, -0.075, z), color="gunmetal")
        else:
            b.ring(0.06, 0.015, seg=6, loc=(u + w * 0.3, -0.075, h * 0.5), rot=(90, 0, 0), color="gunmetal")

    def bricks(u, z, rows):
        """Orange brick showing through flaked plaster: a few staggered courses."""
        for r, (off, n) in enumerate(rows):
            for k in range(n):
                b.box((0.26, 0.025, 0.11), (u + off + k * 0.28, -0.01, z + r * 0.135), color={"flesh": 3, "orange": 1})

    # The walls, gables and a sandstone foundation strip.
    b.box((W * 2, D * 2, H), (0, 0, H / 2), color=plaster)
    b.prism(W * 2, D * 2, RIDGE - H, loc=(0, 0, H), color=plaster)
    b.box((W * 2 + 0.1, D * 2 + 0.1, 0.25), (0, 0, 0.12), color=stone)
    # Sandstone quoins up each corner, long and short blocks alternating between the faces.
    for sx in (-1, 1):
        for sy in (-1, 1):
            if sx < 0 and sy > 0:
                continue  # inside the lean-to
            for k in range(int((H - 0.3) / 0.33)):
                z = 0.42 + k * 0.33
                lx, ly = (0.55, 0.32) if k % 2 else (0.32, 0.55)
                b.box((lx, 0.06, 0.27), (sx * (W - lx / 2 + 0.03), sy * (D + 0.03), z), color=stone)
                b.box((0.06, ly, 0.27), (sx * (W + 0.03), sy * (D - ly / 2 + 0.03), z), color=stone)

    for name in ("front", "back"):
        with b.at(*faces[name]):
            door(0, 1.3, 2.25)
            window(-1.5, 1.45, 0.42, 0.42)
            window(1.5, 1.45, 0.42, 0.42)
            window(0, 3.55, 0.36, 0.62)
            window(0, 5.35, 0.52, 0.72)
            bricks(-2.15, 0.6, [(0, 2), (0.14, 2), (0, 1)])
            bricks(1.55, 2.7, [(0, 2), (-0.14, 3), (0.14, 1)])
            bricks(-1.2, 5.0, [(0, 2), (0.14, 1)])
            bricks(1.85, 0.35, [(0, 1), (-0.14, 2)])
            bricks(-1.9, 3.6, [(0.14, 1), (0, 2)])
            bricks(0.7, 6.3, [(0, 2), (-0.14, 1)])
            for k in (1, 2):  # little brackets under the bargeboards
                x = W * (1 - k / 3)
                for sx in (-1, 1):
                    b.box((0.12, 0.2, 0.14), (sx * x, -0.1, H + (RIDGE - H) * k / 3 - 0.12), color="dbark")
    with b.at(*faces["right"]):
        window(-1.2, 1.7, 0.42, 0.7)
        window(1.4, 1.7, 0.42, 0.7)
        bricks(0.2, 0.5, [(0, 2), (0.11, 2)])
        bricks(-2.2, 3.2, [(0, 1), (0.11, 2), (0, 1)])

    # The roof: rows of overlapping clay tiles, each row tipped a little steeper than the
    # roof so its lower edge stands proud of the row below, over a dark board.
    def roof(ridge, s, angle, run, y0, y1):
        """One slope from `ridge` (x, z) down toward s * X, `run` out across the ground."""
        rx, rz = ridge
        dirn = Vector((s * math.cos(angle), 0, -math.sin(angle)))
        nrm = Vector((s * math.sin(angle), 0, math.cos(angle)))
        length = run / math.cos(angle)
        deg = math.degrees(angle)
        base = Vector((rx, 0, rz))
        b.box((length, y1 - y0, 0.05), base + dirn * length / 2 + Vector((0, (y0 + y1) / 2, 0)),
              rot=(0, s * deg, 0), color="dbark")
        k, t = 0, 0.2
        while t < length:
            stagger = 0.25 if k % 2 else 0.0
            y = y0 + stagger
            while y < y1 - 0.05:
                w = min(0.5, y1 - y)
                c = base + dirn * t + nrm * 0.07 + Vector((0, y + w / 2, 0))
                b.box((0.46, w - 0.03, 0.07), c, rot=(b.rng.uniform(-1.5, 1.5), s * (deg + 6), 0), color=tile)
                y += 0.5
            k, t = k + 1, t + 0.4

    for s in (-1, 1):
        roof((0, RIDGE), s, pitch, W + 0.4, -D - 0.4, D + 0.4)
        for y in (-D - 0.38, D + 0.38):  # bargeboards along the gables
            b.beam((s * (W + 0.4), y, H - 0.4 * math.tan(pitch) + 0.02), (0, y, RIDGE + 0.04), 0.12, 0.24,
                   color="dbark")
    b.cyl(0.15, 0.15, D * 2 + 0.8, seg=6, loc=(0, 0, RIDGE + 0.12), rot=(90, 0, 0), color={"roof": 2, "orange": 1})

    # The belfry, toward the back of the ridge.
    by = 1.4
    b.box((0.8, 0.8, 1.2), (0, by, RIDGE + 0.05), color=plaster)
    b.box((0.92, 0.92, 0.12), (0, by, RIDGE + 0.7), color=stone)
    for sx in (-1, 1):
        for sy in (-1, 1):
            b.box((0.16, 0.16, 0.62), (sx * 0.34, by + sy * 0.34, RIDGE + 1.07), color=stone)
    b.box((0.94, 0.94, 0.14), (0, by, RIDGE + 1.45), color=stone)
    b.lathe([(0.0, 1.32), (0.09, 1.3), (0.13, 1.15), (0.17, 1.0)], seg=8, loc=(0, by, RIDGE), color="brass")
    b.cyl(0.74, 0.0, 0.78, seg=4, loc=(0, by, RIDGE + 1.91), rot=(0, 0, 45), color=tile)
    b.limb((0, by, RIDGE + 2.2), (0, by, RIDGE + 2.62), 0.025, 0.012, 4, "gunmetal")

    # The lean-to against the -X side: plastered, with a board front and a door.
    LX, LY0, LY1, LO, LH = -W - 2.5, -2.0, 2.6, 2.15, 3.45  # outer x, front, back, eave and top heights
    b.slab([(LX, 0), (-W, 0), (-W, LH), (LX, LO)], LY1 - LY0, loc=(0, (LY0 + LY1) / 2, 0), color=plaster)
    b.box((2.6, LY1 - LY0 + 0.1, 0.22), (LX + 1.25, (LY0 + LY1) / 2, 0.11), color=stone)
    x = LX
    k = 0
    while x < -W - 0.05:
        h = LO + (x + 0.1 - LX) * (LH - LO) / (-W - LX)
        b.box((0.19, 0.05, h), (x + 0.1, LY0 - 0.025, h / 2), color=planks[k % 2] if b.rng.random() < 0.7 else "wood")
        x, k = x + 0.21, k + 1
    with b.at((0, LY0 - 0.05, 0), (0, 0, 0)):
        door(-3.55, 0.9, 1.85, hinges=True)
    with b.at((0, LY1, 0), (0, 0, 180)):
        window(3.8, 1.45, 0.42, 0.5)
    with b.at((LX, 0, 0), (0, 0, -90)):
        window(-0.6, 1.4, 0.36, 0.42)
    roof((-W, LH + 0.02), -1, math.atan2(LH - LO, -W - LX), -W - LX + 0.35, LY0 - 0.35, LY1 + 0.3)


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------
def clear_objects(keep=()):
    for o in list(bpy.data.objects):
        if o.name not in keep:
            bpy.data.objects.remove(o, do_unlink=True)
    for m in list(bpy.data.meshes):
        bpy.data.meshes.remove(m)
    for a in list(bpy.data.armatures):
        bpy.data.armatures.remove(a)


def export_glb(obj, path):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    if obj.parent:
        obj.parent.select_set(True)  # the rig of a skinned model
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", use_selection=True,
                              export_apply=True, export_yup=True, export_vertex_color="ACTIVE",
                              export_active_vertex_color_when_no_material=True)


def generate():
    os.makedirs(OUT, exist_ok=True)
    clear_objects()
    kinds = (False, True, "portal", "water", "jelly", "flow")
    img = build_palette_image()
    mats = tuple(make_material(img, g) for g in kinds)
    results = []
    for i, (cat, name, fn) in enumerate(ASSETS):
        if ONLY and ONLY not in (cat, name):
            continue
        clear_objects()
        b = Builder(seed=1000 + i)
        b.category = cat
        global DETAIL
        saved, DETAIL = DETAIL, DETAIL_BY_ASSET.get(name, DETAIL)
        fn(b)
        DETAIL = saved
        variant = None
        if name in PALETTE_VARIANTS:
            # Its own materials on its own palette, under the usual names (the shared ones
            # step aside meanwhile, as Blender keeps names unique), so the engine maps
            # them as it does any other model's.
            for m in mats:
                m.name += "~"
            variant = tuple(make_material(build_palette_image(name), g) for g in kinds)
        obj = b.to_object(name, variant or mats)
        tris = sum(len(p.vertices) - 2 for p in obj.data.polygons)
        os.makedirs(os.path.join(OUT, cat), exist_ok=True)
        export_glb(obj, os.path.join(OUT, cat, name + ".glb"))
        results.append((cat, name, tris, tuple(obj.dimensions)))
        if variant:
            clear_objects()
            for m in variant:
                bpy.data.materials.remove(m)
            for m in mats:
                m.name = m.name[:-1]
    clear_objects()
    for cat, name, tris, dims in results:
        print(f"ASSET {cat:8} {name:26} {tris:5} tris  {dims[0]:.2f} x {dims[1]:.2f} x {dims[2]:.2f} m")
    return results


def render_previews(results):
    import numpy as np
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    sh = scene.display.shading
    sh.light, sh.color_type = "STUDIO", "TEXTURE"
    sh.show_shadows = False
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.exposure = 0.75  # the baked vertex shading darkens things a little
    scene.render.resolution_x = scene.render.resolution_y = 256
    scene.render.film_transparent = False
    if scene.world is None:
        scene.world = bpy.data.worlds.new("w")
    scene.world.color = (0.55, 0.62, 0.66)
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    scene.collection.objects.link(cam)
    scene.camera = cam
    cam.data.type = "ORTHO"
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    by_cat = {}
    for cat, name, _, _ in results:
        clear_objects(keep=("cam",))
        bpy.ops.import_scene.gltf(filepath=os.path.join(OUT, cat, name + ".glb"))
        pts = [o.matrix_world @ v.co for o in scene.objects if o.type == "MESH" for v in o.data.vertices]
        lo = Vector([min(p[i] for p in pts) for i in range(3)])
        hi = Vector([max(p[i] for p in pts) for i in range(3)])
        c, rad = (lo + hi) / 2, (hi - lo).length / 2
        d = Vector((1.0, -1.4, 0.75)).normalized()
        cam.location = c + d * rad * 4
        cam.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
        cam.data.ortho_scale = rad * 2.1
        cam.data.clip_end = rad * 10
        path = os.path.join(PREVIEW_DIR, name + ".png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        by_cat.setdefault(cat, []).append(path)
    for cat, paths in by_cat.items():
        cols = 5
        rows = math.ceil(len(paths) / cols)
        sheet = np.zeros((rows * 256, cols * 256, 4), dtype=np.float32)
        for i, p in enumerate(paths):
            im = bpy.data.images.load(p)
            a = np.empty(256 * 256 * 4, dtype=np.float32)
            im.pixels.foreach_get(a)
            r, c = rows - 1 - i // cols, i % cols
            sheet[r * 256:(r + 1) * 256, c * 256:(c + 1) * 256] = a.reshape(256, 256, 4)
            bpy.data.images.remove(im)
        out = bpy.data.images.new("sheet_" + cat, cols * 256, rows * 256)
        out.pixels.foreach_set(sheet.ravel())
        out.filepath_raw = os.path.join(PREVIEW_DIR, f"sheet_{cat}.png")
        out.file_format = "PNG"
        out.save()


if __name__ == "__main__":
    res = generate()
    if PREVIEW_DIR:
        render_previews(res)
