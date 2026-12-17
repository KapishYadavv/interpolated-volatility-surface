"""Draws Assets/icon.ico and Assets/icon.png: three stacked volatility smiles."""

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
S = 1024


def smile(draw, y0, depth, color, width):
    """Thick smooth stroke: wings high, minimum right of centre, left wing higher (put skew)."""
    r = width / 2
    for i in range(801):
        x = 0.18 + 0.64 * i / 800
        u = (x - 0.56) / 0.38
        y = y0 + depth * (1 - min(u * u, 1.8)) + 0.10 * (x - 0.56)
        cx, cy = x * S, y * S
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color)


img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((40, 40, S - 40, S - 40), radius=150, fill="#161a1f", outline="#2d333c", width=14)
smile(d, 0.27, 0.10, "#d08a52", 44)
smile(d, 0.45, 0.12, "#5aa9a0", 44)
smile(d, 0.63, 0.14, "#4f8cc9", 44)
img.save(ROOT / "Assets" / "icon.png")
img.save(ROOT / "Assets" / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
