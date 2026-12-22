#!/usr/bin/env python3
"""Draw the home-screen icons: an erupting volcano on the edge of a glowing Earth.

Run from the repo root:  python3 scripts/build_icons.py   (needs Pillow: pip install pillow)

The art fills the whole square and keeps the volcano inside the middle 80%, because phones
crop icons to their own shape (circle, rounded square, and so on).
"""
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent.parent / "icons"
S = 1024
SIZES = {"icon-512.png": 512, "icon-192.png": 192, "apple-touch-icon.png": 180, "favicon-48.png": 48}


def glow(image, draw_shape, color, blur, strength=1.0):
    """Add a blurred, light-emitting shape to the image."""
    mask = Image.new("L", (S, S), 0)
    draw_shape(ImageDraw.Draw(mask))
    mask = mask.filter(ImageFilter.GaussianBlur(blur)).point(lambda p: int(p * strength))
    light = Image.composite(Image.new("RGB", (S, S), color), Image.new("RGB", (S, S)), mask)
    return ImageChops.add(image, light)


def main():
    im = Image.new("RGB", (S, S), "#070b16")
    d = ImageDraw.Draw(im)
    for x, y, r in [(150, 190, 5), (265, 95, 4), (820, 150, 6), (905, 330, 4), (120, 430, 4),
                    (720, 75, 4), (235, 320, 5), (870, 500, 5), (395, 170, 3), (640, 190, 3)]:
        d.ellipse((x - r, y - r, x + r, y + r), fill="#dfe8ff")

    earth = (512 - 760, 735, 512 + 760, 735 + 1520)
    im = glow(im, lambda m: m.ellipse(earth, fill=255), "#3f8cff", 55, 0.9)
    im = glow(im, lambda m: m.ellipse((330, 170, 694, 534), fill=255), "#ff3d14", 85, 0.75)

    # Lava fountain.
    fountain = [(462, 440), (440, 300), (476, 345), (512, 185), (548, 345), (584, 300), (562, 440)]
    im = glow(im, lambda m: m.polygon(fountain, fill=255), "#ff5a1f", 22)
    d = ImageDraw.Draw(im)
    d.polygon(fountain, fill="#ff7a2e")
    d.polygon([(484, 440), (480, 370), (512, 270), (544, 370), (540, 440)], fill="#ffd36b")

    # Mountain, lit from the right.
    d.polygon([(190, 800), (330, 640), (430, 420), (594, 420), (694, 640), (834, 800)], fill="#2b2430")
    d.polygon([(512, 420), (594, 420), (694, 640), (834, 800), (560, 800)], fill="#443440")
    # Crater and lava streams.
    d.polygon([(430, 420), (594, 420), (574, 452), (450, 452)], fill="#ffb03a")
    streams = [
        [(470, 440), (505, 440), (488, 540), (455, 620), (440, 735), (405, 735), (425, 610), (460, 530)],
        [(530, 440), (570, 440), (582, 540), (622, 640), (640, 700), (610, 700), (590, 645), (550, 545)],
    ]
    for stream in streams:
        im = glow(im, lambda m, s=stream: m.polygon(s, fill=255), "#ff3d14", 16, 0.8)
    d = ImageDraw.Draw(im)
    for stream in streams:
        d.polygon(stream, fill="#ff6a2b")

    # The Earth's edge in front of the mountain's base.
    d.ellipse(earth, fill="#0f3f63", outline="#9fd4ff", width=9)

    OUT.mkdir(exist_ok=True)
    for name, size in SIZES.items():
        im.resize((size, size), Image.LANCZOS).save(OUT / name, optimize=True)
        print("wrote", OUT / name, (OUT / name).stat().st_size, "bytes")


if __name__ == "__main__":
    main()
