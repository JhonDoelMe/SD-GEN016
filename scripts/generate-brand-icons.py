"""Generate all SD-GEN016 brand icons (Web, PWA, Favicon, Email) from Variant 1 vector geometry,
then invoke generate-android-icons.py for all Android mipmap & splash assets."""

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT / "frontend" / "icons"
FAVICON_PATH = ROOT / "frontend" / "favicon.ico"

BG_NAVY = (15, 23, 42, 255)      # #0F172A
CYAN_RING = (41, 182, 246, 255)  # #29B6F6
AMBER_BOLT = (245, 158, 11, 255) # #F59E0B
WHITE = (255, 255, 255, 255)

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def load_bold_font(px: int) -> ImageFont.FreeTypeFont:
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return ImageFont.truetype(p, px)
    return ImageFont.load_default()


def draw_mark_on_canvas(size: int, bg_mode: str = "squircle", content_scale: float = 1.0) -> Image.Image:
    """
    Render Variant 1 logo at 4x supersampling and downsample with LANCZOS.
    bg_mode: 'squircle' | 'square' | 'circle'
    """
    ss = 4
    S = size * ss
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # 1. Background shape
    if bg_mode == "square":
        draw.rectangle((0, 0, S - 1, S - 1), fill=BG_NAVY)
    elif bg_mode == "circle":
        draw.ellipse((0, 0, S - 1, S - 1), fill=BG_NAVY)
    else:
        radius = round(S * (112 / 512))
        draw.rounded_rectangle((0, 0, S - 1, S - 1), radius=radius, fill=BG_NAVY)

    # Coordinate transform helper from 512x512 master space with optional safe-zone scale
    def tx(x: float) -> float:
        return ((x - 256.0) * content_scale + 256.0) * (S / 512.0)

    def ty(y: float) -> float:
        return ((y - 256.0) * content_scale + 256.0) * (S / 512.0)

    def sc(v: float) -> float:
        return v * content_scale * (S / 512.0)

    # 2. Cyan ring centered at (256, 200), r=116, stroke=28
    cx, cy, r = tx(256), ty(200), sc(116)
    ring_w = max(2, round(sc(28)))
    draw.ellipse(
        (cx - r, cy - r, cx + r, cy + r),
        outline=CYAN_RING,
        width=ring_w,
    )

    # 3. Navy cutout behind lightning bolt so bolt breaks cleanly across ring
    bolt_pts_512 = [
        (296, 48),
        (178, 220),
        (248, 220),
        (214, 354),
        (336, 180),
        (264, 180),
    ]
    bolt_pts = [(tx(x), ty(y)) for x, y in bolt_pts_512]

    # Cutout halo: draw thick navy outline + filled navy polygon
    halo_w = max(2, round(sc(22)))
    for i in range(len(bolt_pts)):
        p1 = bolt_pts[i]
        p2 = bolt_pts[(i + 1) % len(bolt_pts)]
        draw.line([p1, p2], fill=BG_NAVY, width=halo_w)
    draw.polygon(bolt_pts, fill=BG_NAVY)

    # 4. Crisp amber lightning bolt
    draw.polygon(bolt_pts, fill=AMBER_BOLT)

    # 5. Bold geometric "SD" wordmark centered at y=418
    font_size = max(10, round(sc(118)))
    font = load_bold_font(font_size)
    text = "SD"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    text_x = tx(256) - tw / 2 - bbox[0]
    text_y = ty(412) - th / 2 - bbox[1]
    draw.text((text_x, text_y), text, fill=WHITE, font=font)

    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    ICONS_DIR.mkdir(parents=True, exist_ok=True)

    # Core web & PWA icons (squircle)
    img_512 = draw_mark_on_canvas(512, bg_mode="squircle", content_scale=0.96)
    img_512.save(ICONS_DIR / "logo.png")
    img_512.save(ICONS_DIR / "icon-512.png")
    draw_mark_on_canvas(192, bg_mode="squircle", content_scale=0.96).save(ICONS_DIR / "icon-192.png")

    # Maskable PWA icons (full-bleed navy square with safe-zone padding)
    draw_mark_on_canvas(512, bg_mode="square", content_scale=0.78).save(ICONS_DIR / "icon-maskable-512.png")
    draw_mark_on_canvas(192, bg_mode="square", content_scale=0.78).save(ICONS_DIR / "icon-maskable-192.png")

    # Apple Touch Icon (180x180 full-bleed square; iOS rounds corners itself)
    draw_mark_on_canvas(180, bg_mode="square", content_scale=0.88).save(ICONS_DIR / "apple-touch-icon.png")

    # Email report logo (256x256 circular badge)
    draw_mark_on_canvas(256, bg_mode="circle", content_scale=0.86).save(ICONS_DIR / "email-logo.png")

    # Multi-size favicon.ico
    fav_base = draw_mark_on_canvas(256, bg_mode="squircle", content_scale=1.0)
    fav_base.save(FAVICON_PATH, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])

    print("Generated Web, PWA, Email and Favicon brand icons.")


if __name__ == "__main__":
    main()
