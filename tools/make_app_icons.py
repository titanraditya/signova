"""App icon, splash mark and in-app logo from the Signova logo (JPEG on white, the only source there is).

    python tools/make_app_icons.py [LOGO.jpeg]

Writes:
    app/assets/brand/signova_logo.png   full logo, transparent (onboarding, home)
    app/assets/brand/signova_logo_noslogan.png   symbol + SIGNOVA, no slogan (home)
    app/assets/brand/signova_mark.png   symbol only, transparent
    app/android/app/src/main/res/mipmap-*/ic_launcher.png          legacy icon (white square)
    app/android/app/src/main/res/mipmap-*/ic_launcher_foreground.png  adaptive icon foreground
    app/android/app/src/main/res/mipmap-*/launch_mark.png          splash mark
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC = ROOT / "data/WhatsApp Image 2026-12-15 at 16.31.56.jpeg"
RES = ROOT / "app/android/app/src/main/res"
BRAND = ROOT / "app/assets/brand"

# symbol (hand + S + star) in the source, and the slogan's "B" that pokes into that box
MARK_BOX = (25, 25, 306, 306)
SLOGAN_CORNER = (262, 205)
# slogan line under the word SIGNOVA (source pixels): right of the symbol, below the wordmark
SLOGAN_BOX = (275, 220, 10_000, 10_000)  # in cropped-mark pixels: right of x and below y is slogan text

DENSITIES = {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4}


def white_to_alpha(img: Image.Image) -> Image.Image:
    """Undo compositing over white: opacity = strongest deviation from white, colour un-premultiplied."""
    a = np.asarray(img.convert("RGB")).astype(float) / 255
    alpha = (1 - a).max(axis=2)
    alpha = np.clip((alpha - 0.04) / 0.96, 0, 1)  # JPEG noise around white → fully transparent
    safe = np.maximum(alpha, 1e-6)[..., None]
    rgb = np.clip((a - (1 - alpha[..., None])) / safe, 0, 1)
    return Image.fromarray((np.dstack([rgb, alpha]) * 255).round().astype(np.uint8), "RGBA")


def trim(img: Image.Image) -> Image.Image:
    return img.crop(img.getbbox())


def fit(img: Image.Image, size: int, fraction: float, background=None) -> Image.Image:
    """Centre img scaled to `fraction` of a size×size canvas."""
    canvas = Image.new("RGBA", (size, size), background or (0, 0, 0, 0))
    scale = fraction * size / max(img.size)
    w, h = max(1, round(img.width * scale)), max(1, round(img.height * scale))
    canvas.alpha_composite(img.resize((w, h), Image.LANCZOS), ((size - w) // 2, (size - h) // 2))
    return canvas


def main() -> None:
    src = Image.open(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC)
    full = trim(white_to_alpha(src))
    mark = white_to_alpha(src.crop(MARK_BOX))
    px = np.asarray(mark).copy()
    px[SLOGAN_CORNER[1] :, SLOGAN_CORNER[0] :, 3] = 0
    # specks of slogan text left at the edge: drop small separate blobs
    labels, n = ndimage.label(px[..., 3] > 20)
    sizes = ndimage.sum(np.ones_like(labels), labels, range(1, n + 1))
    for i, size in enumerate(sizes, 1):
        if size < 50:
            px[ndimage.binary_dilation(labels == i, iterations=2), 3] = 0
    mark = trim(Image.fromarray(px, "RGBA"))

    BRAND.mkdir(parents=True, exist_ok=True)
    full.save(BRAND / "signova_logo.png", optimize=True)
    px = np.asarray(white_to_alpha(src)).copy()
    x0, y0, x1, y1 = SLOGAN_BOX
    px[y0:y1, x0:x1, 3] = 0
    trim(Image.fromarray(px, "RGBA")).save(BRAND / "signova_logo_noslogan.png", optimize=True)
    mark.save(BRAND / "signova_mark.png", optimize=True)

    white = (255, 255, 255, 255)
    for name, d in DENSITIES.items():
        out = RES / f"mipmap-{name}"
        out.mkdir(parents=True, exist_ok=True)
        fit(mark, round(48 * d), 0.78, white).convert("RGB").save(out / "ic_launcher.png", optimize=True)
        # adaptive: 108 dp canvas, launchers mask to the central 66–72 dp
        fit(mark, round(108 * d), 0.58).save(out / "ic_launcher_foreground.png", optimize=True)
        fit(mark, round(160 * d), 1.0).save(out / "launch_mark.png", optimize=True)
    print(f"logo {full.size}, mark {mark.size} → {BRAND.relative_to(ROOT)}, {RES.relative_to(ROOT)}/mipmap-*")


if __name__ == "__main__":
    main()
