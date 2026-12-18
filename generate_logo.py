import math
import os
from PIL import Image, ImageDraw, ImageFilter


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _tri_gradient(c1: tuple[int, int, int], c2: tuple[int, int, int], c3: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    if t < 0.5:
        return _lerp_color(c1, c2, t * 2.0)
    return _lerp_color(c2, c3, (t - 0.5) * 2.0)


def _make_gradient_rect(size: tuple[int, int], c1: tuple[int, int, int], c2: tuple[int, int, int], diagonal: bool = True) -> Image.Image:
    w, h = size
    img = Image.new("RGBA", (w, h))
    px = []
    dw = max(1, w - 1)
    dh = max(1, h - 1)
    for y in range(h):
        for x in range(w):
            t = ((x / dw) * 0.55 + (y / dh) * 0.45) if diagonal else (y / dh)
            r, g, b = _lerp_color(c1, c2, t)
            px.append((r, g, b, 255))
    img.putdata(px)
    return img


def _make_droplet_mask(size: int) -> Image.Image:
    """Create a smooth water/paint droplet mask inside a size x size canvas."""
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    cx = size / 2.0
    cy = size * 0.60
    r = size * 0.28
    top_y = size * 0.14

    # Draw circular bottom bulb
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    # Draw smooth tapered upper cone tangent to circle
    pts = []
    steps = 40
    for i in range(steps + 1):
        u = i / steps
        # Left curve from top_y down to (cx - r, cy)
        x = cx - r * (u ** 1.15)
        y = top_y + (cy - top_y) * u
        pts.append((x, y))
    for i in range(steps, -1, -1):
        u = i / steps
        x = cx + r * (u ** 1.15)
        y = top_y + (cy - top_y) * u
        pts.append((x, y))
    draw.polygon(pts, fill=255)
    return mask


def generate_modern_logo(out_png: str, out_ico: str) -> None:
    S = 1024
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 1. Backplate + tab mask
    back_mask = Image.new("L", (S, S), 0)
    bd = ImageDraw.Draw(back_mask)
    # Tab
    bd.rounded_rectangle([72, 160, 440, 340], radius=54, fill=255)
    # Sloped connector
    bd.polygon([(385, 164), (470, 236), (470, 340), (385, 340)], fill=255)
    # Main back body
    bd.rounded_rectangle([72, 234, 952, 856], radius=64, fill=255)

    # Soft shadow under folder
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow_alpha = back_mask.point(lambda p: int(p * 0.45))
    shadow.paste((0, 0, 0, 255), (0, 18), shadow_alpha)
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=24))
    canvas = Image.alpha_composite(canvas, shadow)

    # Apply backplate gradient
    back_grad = _make_gradient_rect((S, S), (46, 51, 60), (28, 31, 37), diagonal=False)
    back_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    back_layer.paste(back_grad, (0, 0), back_mask)
    canvas = Image.alpha_composite(canvas, back_layer)

    # 2. Front flap mask (with curved Windows 11 notch)
    front_mask = Image.new("L", (S, S), 0)
    fd = ImageDraw.Draw(front_mask)
    # Upper-left lower shelf + upper-right raised shelf
    fd.rounded_rectangle([72, 336, 952, 856], radius=64, fill=255)
    fd.rounded_rectangle([420, 286, 952, 460], radius=60, fill=255)
    fd.polygon([(360, 336), (445, 286), (520, 286), (520, 380), (360, 380)], fill=255)

    front_grad = _make_gradient_rect((S, S), (84, 91, 104), (44, 48, 56), diagonal=True)
    front_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    front_layer.paste(front_grad, (0, 0), front_mask)

    # Subtle 3px top glass highlight along front flap
    hl_mask = Image.new("L", (S, S), 0)
    hl_shifted = Image.new("L", (S, S), 0)
    hl_shifted.paste(front_mask, (0, 5))
    # Edge = front_mask & ~hl_shifted
    fm_px = getattr(front_mask, "get_flattened_data", front_mask.getdata)()
    hs_px = getattr(hl_shifted, "get_flattened_data", hl_shifted.getdata)()
    hl_mask.putdata([max(0, a - b) for a, b in zip(fm_px, hs_px)])
    hl_layer = Image.new("RGBA", (S, S), (255, 255, 255, 58))
    front_layer.paste((255, 255, 255, 58), (0, 0), hl_mask)

    canvas = Image.alpha_composite(canvas, front_layer)

    # 3. Centerpiece: Iridescent Tint Droplet inside a subtle dark-glass badge ring
    cx, cy = 512, 590
    ring_r = 148
    badge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(badge)
    bdraw.ellipse([cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r], fill=(24, 27, 33, 210), outline=(255, 255, 255, 42), width=6)

    # Gradient droplet inside badge
    drop_size = 216
    drop_mask = _make_droplet_mask(drop_size)
    drop_grad = Image.new("RGBA", (drop_size, drop_size))
    dpx = []
    c1, c2, c3 = (56, 189, 248), (99, 102, 241), (236, 72, 153)
    for y in range(drop_size):
        for x in range(drop_size):
            t = (x / (drop_size - 1)) * 0.55 + (y / (drop_size - 1)) * 0.45
            r, g, b = _tri_gradient(c1, c2, c3, t)
            dpx.append((r, g, b, 255))
    drop_grad.putdata(dpx)

    drop_layer = Image.new("RGBA", (drop_size, drop_size), (0, 0, 0, 0))
    drop_layer.paste(drop_grad, (0, 0), drop_mask)

    # Specular highlight on left side of droplet
    spec = Image.new("RGBA", (drop_size, drop_size), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(spec)
    sdraw.ellipse([int(drop_size * 0.32), int(drop_size * 0.46), int(drop_size * 0.44), int(drop_size * 0.68)], fill=(255, 255, 255, 110))
    spec = spec.filter(ImageFilter.GaussianBlur(radius=4))
    drop_layer = Image.alpha_composite(drop_layer, spec)

    badge.paste(drop_layer, (cx - drop_size // 2, cy - drop_size // 2 - 4), drop_layer)
    canvas = Image.alpha_composite(canvas, badge)

    # Save 512x512 PNG and multi-size ICO
    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    final_png = canvas.resize((512, 512), Image.Resampling.LANCZOS)
    final_png.save(out_png, format="PNG", optimize=True)
    final_png.save(
        out_ico,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
    )
    print(f"Generated {out_png} and {out_ico}")


if __name__ == "__main__":
    base = os.path.dirname(os.path.abspath(__file__))
    generate_modern_logo(
        os.path.join(base, "assets", "foldertint_logo.png"),
        os.path.join(base, "assets", "foldertint.ico"),
    )
