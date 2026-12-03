"""Render frontend/static/favicon.svg to a 1024x1024 PNG.

The mark is a rounded square with one path that splits into two (straight line, two
cubic Bezier strokes with round caps, two dots), so we rasterize it directly with Pillow
using 4x supersampling for clean edges. No native libraries (Cairo, etc.) required.
"""
from PIL import Image, ImageDraw

VIEWBOX = 32          # svg viewBox is 0 0 32 32
TARGET = 1024         # output size in px
SS = 4                # supersampling factor
F = TARGET * SS / VIEWBOX   # user-unit -> internal-pixel scale
SIZE = TARGET * SS

C_SUN = (244, 181, 55, 255)   # #F4B537
C_INK = (43, 31, 23, 255)     # #2B1F17


def cubic(p0, p1, p2, p3, steps=800):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        x = u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def dot(draw, cx, cy, r, color):
    x, y, rr = cx * F, cy * F, r * F
    draw.ellipse([x - rr, y - rr, x + rr, y + rr], fill=color)


def stroke(draw, pts, width, color):
    r = width / 2
    # round cap/join by stamping a filled circle at every sampled point
    for (x, y) in pts:
        dot(draw, x, y, r, color)


img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# Tile
d.rounded_rectangle([0, 0, SIZE - 1, SIZE - 1], radius=8 * F, fill=C_SUN)

# Trunk, then the two branches, then a dot at the end of each
W = 2.8
stroke(d, [(16, 26.5 - i * 9 / 200) for i in range(201)], W, C_INK)
stroke(d, cubic((16, 17.5), (16, 12.5), (9.5, 13), (9.5, 7.5)), W, C_INK)
stroke(d, cubic((16, 17.5), (16, 12.5), (22.5, 13), (22.5, 7.5)), W, C_INK)
dot(d, 9.5, 6.8, 2.1, C_INK)
dot(d, 22.5, 6.8, 2.1, C_INK)

img = img.resize((TARGET, TARGET), Image.LANCZOS)
out = "frontend/static/favicon-1024.png"
img.save(out)
print("wrote", out, img.size)
