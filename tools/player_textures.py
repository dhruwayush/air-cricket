"""
Paints the players' texture maps for tools/players.py: colour, relief (normal map) and roughness/metalness.

Everything is worked out per texel from where that texel sits on the body, so there are no image files to keep:
players.py bakes two maps (rest position and material of every texel) and calls paint(). Positions are in
metres in the "spread" pose the clothes are tailored in: arms ARM_SPREAD out from the sides, legs LEG_SPREAD.
"""
import io
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ARM_SPREAD = math.radians(42)
LEG_SPREAD = math.radians(14)
SHOULDER = (0.2, 0.0, 1.43)
HIP = (0.1, 0.0, 0.93)
HEAD_C = np.array([0.0, 0.0, 1.69])


# ---- small maths ---------------------------------------------------------

def smooth(x, a, b):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def bump(x, w):
    return np.exp(-(x / w) ** 2)


def noise(P, freq, seed=0):
    """Gradient noise, about -1..1. freq is cycles per metre, one number or one per axis."""
    q = P * np.asarray(freq, float) + seed * 17.31 + 100.0
    i = np.floor(q).astype(np.int64)
    f = q - i
    u = f * f * f * (f * (f * 6 - 15) + 10)
    out = 0.0
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                h = ((i[:, 0] + dx) * 374761393 + (i[:, 1] + dy) * 668265263 + (i[:, 2] + dz) * 2147483647 + seed * 974711) & 0xFFFFFFFF
                h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
                h ^= h >> 16
                a = (h & 1023) / 1023 * 2 * math.pi
                z = ((h >> 10) & 1023) / 1023 * 2 - 1
                r = np.sqrt(1 - z * z)
                g = np.cos(a) * r * (f[:, 0] - dx) + np.sin(a) * r * (f[:, 1] - dy) + z * (f[:, 2] - dz)
                w = (u[:, 0] if dx else 1 - u[:, 0]) * (u[:, 1] if dy else 1 - u[:, 1]) * (u[:, 2] if dz else 1 - u[:, 2])
                out = out + g * w
    return np.clip(out * 1.6, -1, 1)


def fbm(P, freq, seed=0, octaves=3):
    f = np.asarray(freq, float)
    return sum(noise(P, f * 2 ** o, seed + o) * 0.5 ** o for o in range(octaves)) / 1.6


def folds(P, freq, seed, width=0.3, warp=0.03):
    """Creased cloth: rounded ridges that wander, fade out and restart. 0..1."""
    q = P + warp * np.stack([noise(P, 6, seed + 50 + k) for k in range(3)], 1)
    return bump(noise(q, freq, seed), width) * smooth(noise(P, 7, seed + 90), -0.45, 0.35)


def hexc(h):
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)])


def mix(a, b, k):
    k = np.asarray(k)[..., None]
    return a * (1 - k) + b * k


def text_mask(text, px=160, stroke=5):
    font = ImageFont.load_default(size=px)
    x0, y0, x1, y1 = font.getbbox(text, stroke_width=stroke)
    im = Image.new("L", (x1 - x0 + 8, y1 - y0 + 8), 0)
    ImageDraw.Draw(im).text((4 - x0, 4 - y0), text, fill=255, font=font, stroke_width=stroke)
    return np.asarray(im, float) / 255


def stamp(u, v, text, cu, cv, height):
    """Coverage of a word drawn on the (u right, v up) plane, centred at (cu, cv), letters `height` metres tall."""
    m = text_mask(text)
    h, w = m.shape
    x = ((u - cu) / height * h + w / 2).astype(int)
    y = (h / 2 - (v - cv) / height * h).astype(int)
    ok = (x >= 0) & (x < w) & (y >= 0) & (y < h)
    out = np.zeros(len(u))
    out[ok] = m[y[ok], x[ok]]
    return out


# ---- the head is a small signed-distance sculpture -------------------------

def _ell(P, c, r):
    r = np.array(r)
    q = P - np.array(c)
    k0 = np.linalg.norm(q / r, axis=1)
    k1 = np.linalg.norm(q / (r * r), axis=1) + 1e-9
    return k0 * (k0 - 1) / k1


def _cap(P, a, b, ra, rb):
    a, b = np.array(a), np.array(b)
    t = np.clip((P - a) @ (b - a) / ((b - a) @ (b - a)), 0, 1)
    return np.linalg.norm(P - a - t[:, None] * (b - a), axis=1) - (ra + (rb - ra) * t)


def _join(a, b, k):
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0, 1)
    return b + (a - b) * h - k * h * (1 - h)


def head_sdf(P):
    Q = P.copy()
    Q[:, 0] = np.abs(Q[:, 0])          # symmetrical
    d = _ell(Q, (0, 0.014, 1.722), (0.076, 0.094, 0.092))
    d = _join(d, _ell(Q, (0, -0.02, 1.665), (0.063, 0.069, 0.083)), 0.03)
    d = _join(d, _ell(Q, (0, -0.026, 1.617), (0.054, 0.058, 0.036)), 0.03)          # jaw
    d = _join(d, _cap(Q, (0.012, -0.076, 1.593), (0.0, -0.076, 1.593), 0.015, 0.016), 0.022)      # chin
    d = _join(d, _ell(Q, (0.04, -0.058, 1.664), (0.022, 0.024, 0.016)), 0.02)       # cheekbone
    d = _join(d, _cap(Q, (0.012, -0.083, 1.708), (0.042, -0.07, 1.71), 0.011, 0.009), 0.014)      # brow ridge
    d = -_join(-d, _ell(Q, (0.031, -0.099, 1.688), (0.019, 0.019, 0.013)), 0.012)   # eye socket
    d = _join(d, _ell(Q, (0.031, -0.0735, 1.688), (0.0165, 0.0135, 0.0125)), 0.003)   # eyeball and lids
    d = _join(d, _cap(Q, (0, -0.087, 1.703), (0, -0.108, 1.665), 0.0065, 0.0095), 0.01)           # nose
    d = _join(d, _ell(Q, (0.0105, -0.098, 1.659), (0.008, 0.011, 0.007)), 0.006)
    d = _join(d, _ell(Q, (0, -0.088, 1.6305), (0.025, 0.012, 0.0062)), 0.005)       # lips
    d = _join(d, _ell(Q, (0, -0.087, 1.6185), (0.021, 0.012, 0.0068)), 0.005)
    return d


def head_radius(D):
    """Distance from HEAD_C to the surface along unit directions D (walks in from outside)."""
    r = np.full(len(D), 0.17)
    for _ in range(16):
        r = r - 0.9 * head_sdf(HEAD_C + D * r[:, None])
    return r


# ---- what each material looks like: returns colour, height (m), roughness, metalness ----------

def arm_frame(P):
    """Along the sleeve from the shoulder joint, and the angle round it (0 = outer/top edge, +-pi = armpit side)."""
    s = np.where(P[:, 0] >= 0, 1.0, -1.0)
    q = np.stack([P[:, 0] * s - SHOULDER[0], P[:, 1], P[:, 2] - SHOULDER[2]], 1)
    ax = np.array([math.sin(ARM_SPREAD), 0, -math.cos(ARM_SPREAD)])
    up = np.array([math.cos(ARM_SPREAD), 0, math.sin(ARM_SPREAD)])
    return q @ ax, np.arctan2(q[:, 1], q @ up), q


def leg_frame(P):
    s = np.where(P[:, 0] >= 0, 1.0, -1.0)
    q = np.stack([P[:, 0] * s - HIP[0], P[:, 1], P[:, 2] - HIP[2]], 1)
    ax = np.array([math.sin(LEG_SPREAD), 0, -math.cos(LEG_SPREAD)])
    up = np.array([math.cos(LEG_SPREAD), 0, math.sin(LEG_SPREAD)])
    return q @ ax, np.arctan2(q[:, 1], q @ up)


def shirt(P, C):
    n = len(P)
    t, ang, _ = arm_frame(P)
    slv = smooth(t, -0.01, 0.05) * (np.abs(P[:, 0]) > 0.15)
    x, y, z = P.T
    # relief: cloth hanging from the chest, gathered at the waistband, bunched across the sleeve and pulled at the armpit
    waist = smooth(z, 1.24, 1.05)
    h = 0.0055 * folds(P, (19, 19, 4.5), 3) * (0.25 + 0.75 * waist)
    slant = np.stack([x + 0.75 * z * np.sign(x), y, z * 0.5], 1)
    h += 0.0045 * folds(slant, (15, 9, 9), 8) * (0.35 + 0.65 * bump(z - 1.24, 0.11))
    pit = np.sqrt((np.abs(x) - 0.175) ** 2 + (z - 1.33) ** 2)
    a = np.arctan2(z - 1.33, np.abs(x) - 0.175)
    h += 0.0035 * bump(np.sin(a * 5 + 2 * noise(P, 9, 21)), 0.5) * smooth(pit, 0.02, 0.05) * smooth(pit, 0.17, 0.07)
    A = np.stack([t, np.cos(ang) * 0.06, np.sin(ang) * 0.06 + 0.35 * t], 1)
    h = h * (1 - 0.75 * slv) + slv * (0.005 * folds(A, (20, 7, 7), 13) + 0.003 * folds(A, (9, 13, 13), 17))
    h += 0.004 * fbm(P, 7, 30, 2)
    h *= 1.25
    crease = np.clip(h / 0.01, 0, 1)
    # colours
    col = np.repeat(C["shirt"][None], n, 0)
    round_ = np.arctan2(y + 0.004, np.abs(x) * 0.66)              # 0 = the side seam
    side = (1 - slv) * smooth(np.abs(round_), 0.36, 0.33) * smooth(z, 1.36, 1.3)
    col = mix(col, C["panel"], side)
    pipe = (1 - slv) * bump(np.abs(round_) - 0.37, 0.035) * smooth(z, 1.36, 1.3)
    col = mix(col, C["trim2"], np.clip(pipe * 1.5, 0, 1))
    hem = smooth(t, C["sleeve"] - 0.028, C["sleeve"] - 0.025) * slv
    col = mix(col, C["panel"], hem)
    col = mix(col, C["trim2"], bump(t - (C["sleeve"] - 0.031), 0.003) * slv)
    # printing
    back, front = (y > 0) * (1 - slv), (y < 0) * (1 - slv)
    if C["number"]:
        ink = stamp(-x, z, C["number"], 0, 1.235, 0.17) * back
        col = mix(col, C["ink"], ink * 0.95)
    col = mix(col, C["ink"], stamp(-x, z, C["name"], 0, 1.385, 0.03) * back * 0.95)
    col = mix(col, C["ink"], stamp(x, z, C["team"], 0, 1.285, 0.036) * front * 0.95)
    # seams: round the armhole, and the double stitch above each hem
    seam = bump(t - 0.004, 0.0035) * (np.abs(x) > 0.13)
    stitch = bump(t - (C["sleeve"] - 0.02), 0.002) * slv
    h -= 0.0012 * seam + 0.0006 * stitch
    col = col * (0.95 + 0.05 * crease + 0.05 * fbm(P, 60, 40, 2) - 0.18 * np.clip(seam, 0, 1) - 0.1 * stitch)[:, None]
    return col, h, 0.86 - 0.05 * crease, 0 * x


def trousers(P, C):
    t, ang = leg_frame(P)
    x, y, z = P.T
    leg = smooth(t, 0.0, 0.1)
    A = np.stack([t, np.cos(ang) * 0.09, np.sin(ang) * 0.09], 1)
    B = A.copy()
    B[:, 2] += 0.45 * t
    knee, ankle = bump(t - 0.42, 0.09), smooth(t, 0.64, 0.8)
    h = 0.005 * folds(B, (15, 6, 6), 63) * (0.3 + 0.8 * knee * (0.6 + 0.4 * (y > 0)) + 0.9 * ankle)
    h += 0.0045 * folds(A, (4.5, 13, 13), 67) * (0.65 - 0.4 * ankle)
    d = np.sqrt((np.abs(x) - 0.03) ** 2 + (z - 0.86) ** 2)
    a = np.arctan2(z - 0.86, np.abs(x) - 0.03)
    h += 0.0035 * bump(np.sin(a * 4 + 2 * noise(P, 8, 71)), 0.45) * smooth(d, 0.02, 0.05) * smooth(d, 0.19, 0.08)      # pulls from the crotch
    h += 0.004 * fbm(P, 6, 75, 2)
    h *= 1.6
    crease = np.clip(h / 0.012, 0, 1)
    col = np.repeat(C["trousers"][None], len(P), 0)
    if C["stripe"] is not None:
        out = np.abs(ang) * 0.09
        col = mix(col, C["stripe"], smooth(out, 0.009, 0.007) * leg)
    band = smooth(z, 0.992, 0.996)                                          # waistband
    col = mix(col, C["belt"], band)
    h -= 0.0014 * bump(z - 0.99, 0.003) + 0.0008 * bump(z - 1.02, 0.002)
    h -= 0.001 * bump(np.sin(ang + 0.12) * 0.09, 0.003) * leg * (np.cos(ang) > 0)
    # knees and hems pick up grass and dust
    dirt = (bump(t - 0.45, 0.07) * (y < 0) * 0.55 + ankle * 0.4) * smooth(fbm(P, 22, 80), -0.05, 0.45) * C["dirt"]
    col = mix(col, hexc("#6d6a45"), dirt * 0.5)
    col = col * (0.95 + 0.05 * crease + 0.05 * fbm(P, 60, 82, 2))[:, None]
    return col, h, 0.88 - 0.05 * crease, 0 * x


def skin(P, C):
    n = len(P)
    base = np.repeat(C["skin"][None], n, 0)
    base = base * (1 + 0.05 * fbm(P, 35, 90) + 0.03 * noise(P, 160, 93))[:, None]
    z = P[:, 2]
    # forearm: a hint of tendons and muscle
    h = 0.0012 * fbm(P, (30, 30, 9), 95, 2)
    knuck = smooth(z, 0.9, 0.86)
    base = mix(base, base * np.array([0.9, 0.84, 0.82]), knuck * 0.5)
    return base, h, np.full(n, 0.56) + 0.05 * noise(P, 60, 96), np.zeros(n)


def face(P, C):
    n = len(P)
    D = P - HEAD_C
    r = np.linalg.norm(D, axis=1)
    D = D / r[:, None]
    # what the coarse mesh leaves out of the sculpture: its surface less the same surface averaged over about a centimetre
    side = np.cross(D, [0.0, 0.0, 1.0]) + 1e-6
    side /= np.linalg.norm(side, axis=1, keepdims=True)
    up = np.cross(side, D)
    near = 0
    for k in range(8):
        E = D + 0.075 * (math.cos(k * math.pi / 4) * side + math.sin(k * math.pi / 4) * up)
        near = near + head_radius(E / np.linalg.norm(E, axis=1, keepdims=True)) / 8
    h = np.clip(head_radius(D) - near, -0.004, 0.004) * 0.7
    x, y, z = np.abs(P[:, 0]), P[:, 1], P[:, 2]
    fr = y < -0.02
    col = np.repeat(C["skin"][None], n, 0) * (1 + 0.05 * fbm(P, 40, 100) + 0.03 * noise(P, 190, 103))[:, None]
    rough = np.full(n, 0.5)
    warm = bump(np.hypot(x - 0.042, z - 1.655), 0.02) + bump(np.hypot(x, z - 1.662), 0.014)
    col = mix(col, col * np.array([1.06, 0.88, 0.82]), np.clip(warm, 0, 1) * fr * 0.8)
    # beard shadow, moustache, lips
    jaw = smooth(z, 1.652, 1.628) * smooth(y, 0.03, -0.01) * (1 - 0.9 * bump(np.hypot(x * 0.75, z - 1.624), 0.0155))
    tache = bump(z - 1.6425, 0.005) * smooth(x, 0.032, 0.022) * fr
    grow = np.clip(jaw * smooth(z, 1.56, 1.585) + tache, 0, 1) * (0.5 + 0.2 * noise(P, 320, 105))
    col = mix(col, C["hair"] * 1.4, np.clip(grow, 0, 0.65))
    lips = smooth(((x / 0.024) ** 2 + ((z - 1.6245) / 0.0115) ** 2), 1.15, 0.85) * fr
    col = mix(col, C["skin"] * np.array([0.86, 0.62, 0.6]), lips * 0.85)
    col = mix(col, C["skin"] * 0.35, bump(z - 1.6245, 0.0013) * smooth(x, 0.026, 0.02) * fr)
    col = mix(col, C["skin"] * 0.35, bump(np.hypot(x - 0.0085, z - 1.6535), 0.0035) * fr * 0.8)       # nostrils
    # brows, eyes
    bz = 1.7075 + 0.10 * (x - 0.03) - 5.5 * (x - 0.033) ** 2
    brow = bump(z - bz, 0.0042) * smooth(x, 0.008, 0.014) * smooth(x, 0.055, 0.045) * fr
    col = mix(col, C["hair"], np.clip(brow * 1.15, 0, 0.92))
    ex, ez = (x - 0.031) / 0.0128, (z - 1.6872) / 0.0046
    lid = ex ** 2 + (ez * (1 + 0.25 * (ez < 0))) ** 2
    white = smooth(lid, 1.12, 0.88) * fr
    iris = np.hypot(x - 0.031, z - 1.6882)
    eye = mix(np.repeat(hexc("#b3a89c")[None], n, 0), hexc("#3a2214"), smooth(iris, 0.0066, 0.0056))
    eye = mix(eye, hexc("#0a0605"), smooth(iris, 0.003, 0.0024))
    col = mix(col, C["skin"] * 0.28, bump(np.sqrt(lid) - 1.05, 0.16) * (0.5 + 0.5 * (ez > -0.2)) * fr)     # lash line and lid crease
    col = mix(col, eye, white)
    rough = rough * (1 - 0.6 * white)
    # hairline: short back and sides
    hz = 1.752 - 0.105 * smooth(y, -0.075, 0.0) - 0.065 * smooth(y, 0.0, 0.07)
    ear = smooth(np.hypot((y - 0.012) / 0.024, (z - 1.682) / 0.036), 1.1, 0.95) * (x > 0.0715)
    hair = smooth(z + 0.004 * noise(P, 120, 107) - hz, -0.003, 0.004) * (1 - ear)
    if C["hair_on"]:
        col = mix(col, C["hair"] * (1 + 0.5 * noise(P, (260, 260, 60), 108))[:, None], hair * 0.96)
        rough = rough + 0.2 * hair
    return col, h, rough, np.zeros(n)


def hair(P, C):
    return C["hair"] * (1 + 0.5 * noise(P, (260, 260, 60), 108))[:, None], 0.001 * noise(P, (200, 200, 40), 109), 0.7 + 0 * P[:, 0], 0 * P[:, 0]


def pad(P, C):
    """White batting pads: upright canes, stitched knee rolls, dust at the bottom and scuffs down the front."""
    x, y, z = P.T
    s = np.where(x >= 0, 1.0, -1.0)
    ax_y = np.interp(z, [0.09, 0.51], [-0.01, -0.035])
    th = np.arctan2(x * s - 0.1, -(y - ax_y))
    cane = 0.5 + 0.5 * np.cos(2 * np.pi * th / 0.34)
    roll = (z > 0.47) & (z < 0.6)
    front = np.abs(th) < 1.4
    k = 0.5 + 0.5 * np.cos(2 * np.pi * (z - 0.47) / 0.0433)
    h = np.where(front, np.where(roll, 0.006 * k, 0.0065 * cane ** 0.6), 0.0)
    stitch = np.where(front, np.where(roll, bump(k, 0.12), bump(cane, 0.1)), 0) * (0.6 + 0.4 * np.sign(np.sin(z * 900 + th * 900)))
    h -= 0.0008 * stitch
    h += 0.0015 * fbm(P, 25, 120, 2)
    col = np.repeat(C["pad"][None], len(P), 0) * (0.95 + 0.05 * fbm(P, 30, 121) - 0.16 * stitch)[:, None]
    col = col * np.where(front, 0.9 + 0.1 * np.where(roll, k, cane), 1)[:, None]
    dust = smooth(z, 0.3, 0.12) * (0.35 + 0.65 * smooth(fbm(P, 18, 123), -0.2, 0.4))
    col = mix(col, hexc("#b39a6c"), dust * 0.55)
    scuff = smooth(noise(P, (55, 55, 14), 125), 0.38, 0.6) * front * 0.45 * smooth(noise(P, 9, 126), -0.1, 0.3)
    col = mix(col, hexc("#7e7b70"), scuff)
    top = smooth(z, 0.606, 0.61) * smooth(z, 0.64, 0.636) * front if C["pad_mark"] else 0 * z
    col = mix(col, C["panel"], top * 0.9)
    return col, h, 0.78 + 0.08 * fbm(P, 30, 127), 0 * x


def willow(P, C):
    """The blade faces -x; its toe is at z = 0.04 and its shoulders at 0.59."""
    x, y, z = P.T
    n = len(P)
    yy = y + 0.03
    w = yy + 0.0022 * noise(P, (20, 20, 5), 130) + 0.004 * noise(P, (6, 6, 1.6), 131)
    grain = 0.5 + 0.5 * np.sin(w * 2 * np.pi / 0.0098)
    col = np.repeat(hexc("#ddbf8c")[None], n, 0) * (0.93 + 0.07 * fbm(P, (60, 60, 6), 132))[:, None]
    col = mix(col, hexc("#a87b46"), grain ** 5 * 0.55)
    heart = smooth(yy + 0.012 * noise(P, (8, 8, 2), 133), 0.025, 0.045)
    col = mix(col, hexc("#b98a58"), heart * 0.4)
    isface = x < -0.2265
    # ball marks, thickest around the middle of the blade
    cherry = smooth(noise(P, (1, 60, 45), 134), 0.42, 0.62) * bump(z - 0.24, 0.13) * isface
    col = mix(col, hexc("#7c6248"), cherry * 0.5)
    tape = isface * smooth(np.abs(yy), 0.0475, 0.049) * smooth(z, 0.47, 0.465)
    col = mix(col, hexc("#e9e2cf"), tape * 0.8)
    toe = smooth(z, 0.055, 0.045)
    col = mix(col, hexc("#6f5a3c"), toe * 0.55)
    rough = np.full(n, 0.5) + 0.08 * cherry
    # stickers
    navy, gold, white = C["panel"], C["gold"], hexc("#f3efe2")
    f1 = isface * smooth(np.abs(z - 0.47), 0.056, 0.055) * (np.abs(yy) < 0.047)
    st = mix(np.repeat(navy[None], n, 0), gold, smooth(np.abs(z - 0.47 + np.abs(yy) * 0.7 - 0.02), 0.011, 0.009))
    st = mix(st, white, stamp(-yy, z, "AIR", 0, 0.5, 0.02) * 0.95)
    b1 = (~isface) * smooth(np.abs(z - 0.32), 0.15, 0.149) * (np.abs(yy) < 0.04)
    bt = np.repeat(navy[None], n, 0)
    bt = mix(bt, gold, ((np.abs(yy) > 0.031) & (np.abs(yy) < 0.034)) * 1.0)
    bt = mix(bt, white, stamp(z, yy, "CRICKET", 0.32, 0.0, 0.032) * 0.95)
    k = np.clip(f1 + b1, 0, 1)
    col = mix(col, np.where(isface[:, None], st, bt), k)
    rough = rough * (1 - k) + 0.32 * k
    return col, 0.00035 * (1 - grain ** 5) * (1 - k) + 0.0002 * k, rough, np.zeros(n)


def glove(P, C):
    h = 0.0025 * fbm(P, 45, 140, 2)
    col = np.repeat(hexc("#efece2")[None], len(P), 0) * (0.93 + 0.09 * fbm(P, 50, 141))[:, None]
    dirt = smooth(fbm(P, 38, 143), 0.05, 0.5)
    return mix(col, hexc("#a3946f"), dirt * 0.4), h, 0.78 + 0.06 * fbm(P, 40, 142), 0 * P[:, 0]


def shoe(P, C):
    x, y, z = P.T
    s = np.where(x >= 0, 1.0, -1.0)
    col = np.repeat(hexc("#ecebe6")[None], len(P), 0) * (0.95 + 0.06 * fbm(P, 40, 150))[:, None]
    dx = np.abs(x * s - 0.1)
    lace = (y > -0.115) & (y < -0.03) & (dx < 0.02) & (z > 0.055)
    k = np.sin((y + 0.03) * 2 * np.pi / 0.017) > 0.1
    col = mix(col, hexc("#c4c3bd"), lace * (~k) * 0.8)
    dirt = smooth(z, 0.045, 0.012) * (0.4 + 0.6 * smooth(fbm(P, 45, 152), -0.2, 0.4))
    col = mix(col, hexc("#7f7a50"), dirt * 0.6)
    return col, 0.0015 * lace * k + 0.0008 * fbm(P, 60, 153, 2), 0.55 + 0.15 * dirt, 0 * x


def helmet(P, C):
    n = len(P)
    col = np.repeat(C["helmet"][None], n, 0) * (1 + 0.06 * fbm(P, 30, 160))[:, None]
    x, y, z = P.T
    logo = stamp(x, z, "AC", 0, 1.762, 0.026) * (y < -0.08)
    col = mix(col, C["gold"], logo * 0.95)
    scr = smooth(noise(P, (30, 120, 120), 162), 0.52, 0.62) * 0.3
    return mix(col, hexc("#8890a0"), scr * 0.35), 0 * x, 0.3 + 0.12 * fbm(P, 22, 163) + 0.2 * scr, 0 * x


def cap(P, C):
    x, y, z = P.T
    a = np.arctan2(x, y - 0.008)
    panel = bump(np.sin(a * 3), 0.05) * (z > 1.74)
    peak = y < -0.105
    ring = bump(np.sin(np.hypot(x, y + 0.06) * 2 * np.pi / 0.011), 0.3) * peak
    col = np.repeat(C["cap"][None], len(P), 0) * (0.95 + 0.07 * fbm(P, 60, 170) - 0.25 * panel - 0.1 * ring)[:, None]
    col = mix(col, C["gold"], stamp(x, z, "AC", 0, 1.772, 0.03) * (y < -0.06) * (z > 1.752))
    return col, 0.0015 * fbm(P, 30, 171, 2) - 0.001 * panel - 0.0005 * ring, np.full(len(P), 0.85), 0 * x


PAINTERS = {"shirt": shirt, "trousers": trousers, "skin": skin, "face": face, "hair": hair, "pad": pad, "keeper_pad": pad,
            "willow": willow, "glove": glove, "glove_roll": glove, "shoe": shoe, "helmet": helmet, "cap": cap}
PALETTE = {
    "batsman": dict(shirt="#eda02c", panel="#1c2d59", trim2="#f3efe2", ink="#1c2d59", trousers="#1d2c55", belt="#16223f", stripe="#eda02c",
                    number="7", name="AIR CRICKET", team="AIR CRICKET", sleeve=0.2, dirt=0.5, hair_on=False),
    "fielder": dict(shirt="#2f5bc4", panel="#1a2f75", trim2="#f0c040", ink="#f3efe2", trousers="#1a2849", belt="#141f38", stripe="#f0c040",
                    number="", name="NIGHT NETS", team="NIGHT NETS", sleeve=0.2, dirt=1.0, hair_on=True),
}
COMMON = dict(skin="#a3704b", hair="#1a130e", pad="#efece3", gold="#f0a431", helmet="#17264c", cap="#17264c")


def fill_gaps(img, mask):
    """Spread colours into the empty space between islands, so mipmaps and JPEG blocks do not pull in black."""
    lv, m = [(img * mask[..., None], mask.astype(float))], None
    while lv[-1][1].shape[0] > 1:
        c, m = lv[-1]
        s = m.shape[0] // 2
        lv.append((c.reshape(s, 2, s, 2, -1).sum((1, 3)), m.reshape(s, 2, s, 2).sum((1, 3))))
    out = lv[-1][0] / np.maximum(lv[-1][1], 1e-9)[..., None]
    for c, m in lv[-2::-1]:
        out = out.repeat(2, 0).repeat(2, 1)
        out = np.where(m[..., None] > 0, c / np.maximum(m, 1e-9)[..., None], out)
    return out


def paint(kind, pos, ids, ao, mats):
    """pos (S,S,3), ids (S,S) index into mats or -1, ao (S,S) 0..1, mats [(name, srgb, roughness, metalness)].
    Rows run bottom to top, as in Blender. Returns colour, normal and roughness/metalness images, 0..1."""
    C = {k: hexc(v) if isinstance(v, str) and v.startswith("#") else v for k, v in {**COMMON, **PALETTE[kind]}.items()}
    C["pad_mark"] = kind == "batsman"
    S = ids.shape[0]
    col, hgt = np.zeros((S, S, 3)), np.zeros((S, S))
    rgh, met = np.ones((S, S)), np.zeros((S, S))
    for i, (name, rgb, r, m) in enumerate(mats):
        sel = ids == i
        if not sel.any():
            continue
        P = pos[sel].astype(float)
        fn = PAINTERS.get(name.replace(kind + "_", ""))
        if fn:
            c, h, rr, mm = fn(P, C)
        else:
            c = np.array(rgb) * (0.96 + 0.06 * fbm(P, 50, 200 + i))[:, None]
            h, rr, mm = np.zeros(len(P)), np.full(len(P), r), np.full(len(P), m)
        col[sel], hgt[sel], rgh[sel], met[sel] = c, h, rr, mm
    mask = ids >= 0
    # relief -> tangent-space normals: slope of the height along each texture axis, measured in metres on the body
    nrm = np.zeros((S, S, 3))
    nrm[..., 2] = 1
    for axis, comp in ((1, 0), (0, 1)):
        num, den = np.zeros((S, S)), np.zeros((S, S))
        for d in (1, -1):
            j = np.roll(np.arange(S), -d)
            nb = (lambda a: a[:, j]) if axis == 1 else (lambda a: a[j])
            step = np.linalg.norm(nb(pos) - pos, axis=2)
            ok = (nb(ids) == ids) & mask & (step < 0.012) & (step > 1e-6)
            num += np.where(ok, d * (nb(hgt) - hgt) / np.maximum(step, 1e-6), 0)
            den += ok
        nrm[..., comp] = -np.clip(num / np.maximum(den, 1), -1.3, 1.3)
    nrm /= np.linalg.norm(nrm, axis=2, keepdims=True)
    col = np.clip(col, 0, 1) * (ao[..., None] ** (1 / 2.2))
    orm = np.stack([np.ones((S, S)), np.clip(rgh, 0.2, 1), met], 2)
    return fill_gaps(col, mask), fill_gaps(nrm, mask) * 0.5 + 0.5, fill_gaps(orm, mask)


def save(img, path, size=None, quality=86):
    im = Image.fromarray((np.clip(img[::-1], 0, 1) * 255 + 0.5).astype(np.uint8))
    if size:
        im = im.resize((size, size), Image.LANCZOS)
    im.save(path, quality=quality, subsampling=0 if "normal" in path else 2, optimize=True)
