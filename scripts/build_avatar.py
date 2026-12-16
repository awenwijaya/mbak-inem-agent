"""Build all derived avatar images from Master's image. Never modifies the source.

Usage: .venv/bin/python scripts/build_avatar.py
Outputs (assets/avatar/generated/): face_{16,18,22,32,36,44,64,128,256}.png, menubar_{standby,active,muted}.png (+@2x),
medium.png (256) / medium@2x.png (512), header.png (640), wave.jpg (768, full image), Inem.icns, manifest.json
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from inem.config import ROOT, expand, load_config  # noqa: E402


def circle(img: Image.Image, box, size: int) -> Image.Image:
    """Square crop around (cx, cy, r) -> size x size RGBA with a circular mask (anti-aliased)."""
    w, h = img.size
    cx, cy, r = box.cx * w, box.cy * h, box.r * min(w, h)
    sq = img.crop((round(cx - r), round(cy - r), round(cx + r), round(cy + r))).resize((size, size), Image.LANCZOS)
    big = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    out = sq.convert("RGBA")
    out.putalpha(big.resize((size, size), Image.LANCZOS))
    return out


def dot(img: Image.Image, color) -> Image.Image:
    """Small status dot in the bottom-right corner (overlay only)."""
    s = img.size[0]
    out = img.copy()
    d = ImageDraw.Draw(out)
    r = max(2, s // 6)
    d.ellipse((s - 2 * r - 1, s - 2 * r - 1, s - 1, s - 1), fill=color, outline=(255, 255, 255, 255), width=max(1, s // 22))
    return out


def mic_off_badge(img: Image.Image) -> Image.Image:
    """Crossed-out microphone badge in the bottom-right corner (overlay only)."""
    s = img.size[0]
    out = img.copy()
    d = ImageDraw.Draw(out)
    b = max(6, int(s * 0.46))
    x0, y0 = s - b, s - b
    d.ellipse((x0, y0, s - 1, s - 1), fill=(60, 60, 60, 255), outline=(255, 255, 255, 255), width=max(1, s // 22))
    cx, w = x0 + b / 2, max(1, b // 10)
    d.rounded_rectangle((cx - b * .13, y0 + b * .2, cx + b * .13, y0 + b * .55), radius=b * .13, fill=(255, 255, 255, 255))
    d.arc((cx - b * .24, y0 + b * .3, cx + b * .24, y0 + b * .68), 0, 180, fill=(255, 255, 255, 255), width=w)
    d.line((cx, y0 + b * .68, cx, y0 + b * .8), fill=(255, 255, 255, 255), width=w)
    d.line((x0 + b * .22, y0 + b * .22, s - b * .22, s - b * .22), fill=(230, 70, 70, 255), width=max(1, b // 8))
    return out


def initials(size: int) -> Image.Image:
    """Fallback 'MI' circle (used only when Master's image can't be loaded; no face is drawn)."""
    from PIL import ImageFont
    big = size * 4
    im = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((0, 0, big - 1, big - 1), fill=(142, 43, 58, 255))
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", int(big * 0.42))
    except OSError:
        font = ImageFont.load_default()
    d.text((big / 2, big / 2), "MI", fill=(201, 162, 39, 255), font=font, anchor="mm")
    return im.resize((size, size), Image.LANCZOS)


def main(cfg=None):
    cfg = cfg or load_config()
    a = cfg.avatar
    src = expand(a.path)
    out = expand(a.generated_dir)
    out.mkdir(parents=True, exist_ok=True)
    initials(256).save(out / "initials.png")  # always available as a fallback
    initials(64).save(out / "initials_64.png")
    if not src.exists():
        print(f"Avatar not found: {src}\nPlace Master's image there (do not substitute another face). "
              f"Only the 'MI' fallback was written.")
        return 1
    original = ROOT / "assets/avatar/original" / src.name
    if not original.exists():
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, original)
    img = ImageOps.exif_transpose(Image.open(src)).convert("RGBA")

    for s in (16, 18, 22, 32, 36, 44, 64, 128, 256):
        circle(img, a.face, s).save(out / f"face_{s}.png")
    for scale, suffix in ((1, ""), (2, "@2x")):
        s = 18 * scale
        f = circle(img, a.face, s)
        gray = ImageOps.grayscale(f.convert("RGB")).convert("RGBA")
        gray.putalpha(f.getchannel("A"))
        dot(gray, (150, 150, 150, 255)).save(out / f"menubar_standby{suffix}.png")
        dot(f, (76, 200, 90, 255)).save(out / f"menubar_active{suffix}.png")
        mic_off_badge(f).save(out / f"menubar_muted{suffix}.png")
    circle(img, a.bust, 256).save(out / "medium.png")
    circle(img, a.bust, 512).save(out / "medium@2x.png")
    circle(img, a.header, 640).save(out / "header.png")
    img.convert("RGB").resize((768, 768), Image.LANCZOS).save(out / "wave.jpg", quality=90)

    with tempfile.TemporaryDirectory() as d:  # app icon
        iconset = Path(d) / "Inem.iconset"
        iconset.mkdir()
        for s in (16, 32, 128, 256, 512):
            circle(img, a.face, s).save(iconset / f"icon_{s}x{s}.png")
            circle(img, a.face, s * 2).save(iconset / f"icon_{s}x{s}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out / "Inem.icns")], check=True)

    manifest = {"source": str(src.relative_to(ROOT)), "sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
                "files": sorted(p.name for p in out.iterdir() if p.name != "manifest.json")}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"Built {len(manifest['files'])} files in {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
