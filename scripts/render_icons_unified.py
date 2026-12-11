"""群聊守护 · 统一图标母版

设计思路（解决旧版「分档重绘导致造型漂移」的问题）：
  · 单一几何母版，所有尺寸按同一套比例渲染，只做超采样后缩放
  · 造型：绿色圆角方块 + 白色对话气泡 + 三个圆点（最右为空心环 = 有人离开）
  · 细节（盾牌）只在 ≥48px 出现，实体造型本身不变
  · 顺带补齐旧版缺失的 34 / 96 两档，并去掉小尺寸底部的漏色横带
"""
from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets" / "png"
STATIC = ROOT / "src" / "wxmon" / "web" / "static"

# 品牌绿（与 CSS --green 一致）
GREEN_TOP = (52, 211, 130)
GREEN_BOT = (16, 152, 92)
GREEN = (26, 178, 108)
WHITE = (255, 255, 255)
AMBER = (249, 158, 40)
AMBER_DK = (214, 118, 12)

SIZES = [16, 20, 24, 32, 34, 40, 48, 64, 96, 128, 256, 512, 1024]
# 监控波形全尺寸保留（16px 实测仍能看出尖峰）。
# 之前 16/20px 看不到折线是因为波形太细（0.055），加粗到 0.075 后小尺寸也扛得住。
WAVE_MIN = 0
GREEN_DOT = (22, 163, 74)


def _vgrad(size: int, top, bot) -> Image.Image:
    """竖直渐变。"""
    g = Image.new("RGB", (1, size))
    px = g.load()
    for y in range(size):
        t = y / max(1, size - 1)
        px[0, y] = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
    return g.resize((size, size), Image.BILINEAR)


def draw_mark(size: int, with_wave: bool | None = None) -> Image.Image:
    """统一母版。size 是输出边长；内部按 8x 超采样绘制后缩放。

    主题：**群成员变化监控**
      · 白色气泡        = 群聊
      · 两个实心圆点    = 群里的人
      · 一个空心圆环    = 已经离开的人
      · 底部监控波形    = 实时监测（≥48px 才画，小尺寸省略）
    """
    if with_wave is None:
        with_wave = size >= WAVE_MIN
    S = max(64, size * 8)
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    # ── 1. 圆角方块底（squircle 观感：半径占比 0.225）──
    r = int(S * 0.225)
    body = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(body)
    bd.rounded_rectangle([0, 0, S - 1, S - 1], radius=r, fill=(255, 255, 255, 255))
    grad = _vgrad(S, GREEN_TOP, GREEN_BOT).convert("RGBA")
    body = Image.composite(grad, Image.new("RGBA", (S, S), (0, 0, 0, 0)), body.split()[3])
    im.alpha_composite(body)

    # ── 2. 白色对话气泡（有波形时整体上移，给波形留位置）──
    if with_wave:
        by_top, by_bot = 0.130, 0.520
    else:
        by_top, by_bot = 0.215, 0.655
    bx0, by0 = int(S * 0.175), int(S * by_top)
    bx1, by1 = int(S * 0.825), int(S * by_bot)
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(S * 0.115), fill=WHITE)
    # 尾巴（左下）
    d.polygon([
        (int(S * 0.285), by1 - int(S * 0.012)),
        (int(S * 0.265), by1 + int(S * (0.085 if with_wave else 0.120))),
        (int(S * 0.465), by1 - int(S * 0.012)),
    ], fill=WHITE)

    # ── 3. 三个圆点：前两个实心，最右空心（= 有人离开）──
    cy = (by0 + by1) // 2
    dot = int(S * 0.062)
    ring = max(int(S * 0.014), 2)
    xs = (0.355, 0.500, 0.645) if not with_wave else (0.330, 0.478, 0.626)
    for i, cx_r in enumerate(xs):
        cx = int(S * cx_r)
        if i == 2:
            d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN_DOT)
            ir = dot - ring
            d.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], fill=WHITE)
        else:
            d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN_DOT)

    # ── 4. 监控波形（≥24px）：统一一套折点 + 加粗，小尺寸也扛得住 ──
    if with_wave:
        w = max(int(S * 0.075), 4)
        pts = [
            (int(S * 0.230), int(S * 0.760)),
            (int(S * 0.400), int(S * 0.760)),
            (int(S * 0.500), int(S * 0.610)),
            (int(S * 0.600), int(S * 0.880)),
            (int(S * 0.700), int(S * 0.760)),
            (int(S * 0.800), int(S * 0.760)),
        ]
        d.line(pts, fill=WHITE, width=w, joint="curve")
        rr = w // 2
        for px_, py_ in (pts[0], pts[-1]):
            d.ellipse([px_ - rr, py_ - rr, px_ + rr, py_ + rr], fill=WHITE)

    return im.resize((size, size), Image.LANCZOS)


def draw_alert(size: int) -> Image.Image:
    """告警版：右下角橙色圆 + 白色感叹号。"""
    base = draw_mark(size).convert("RGBA")
    S = max(64, size * 8)
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    badge_d = int(S * 0.46)
    cx, cy = int(S * 0.775), int(S * 0.775)
    r = badge_d // 2
    # 描边垫底（和底图分离）
    d.ellipse([cx - r - int(S * 0.035), cy - r - int(S * 0.035),
               cx + r + int(S * 0.035), cy + r + int(S * 0.035)],
              fill=(255, 255, 255, 235))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=AMBER)
    # 感叹号
    bar_w = max(int(S * 0.052), 2)
    top = cy - int(S * 0.115)
    bot = cy + int(S * 0.030)
    d.rounded_rectangle([cx - bar_w // 2, top, cx + bar_w // 2, bot],
                        radius=bar_w // 2, fill=WHITE)
    dr = max(int(S * 0.030), 2)
    d.ellipse([cx - dr, cy + int(S * 0.070) - dr,
               cx + dr, cy + int(S * 0.070) + dr], fill=WHITE)

    small = layer.resize((size, size), Image.LANCZOS)
    base.alpha_composite(small)
    return base


def _bmp_entry(img: Image.Image) -> bytes:
    """ICO 用 BMP（DIB）条目：BITMAPINFOHEADER + BGRA + AND mask。"""
    w, h = img.size
    px = img.convert("RGBA")
    header = struct.pack(
        "<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    xor = bytearray()
    for y in range(h - 1, -1, -1):
        for x in range(w):
            r, g, b, a = px.getpixel((x, y))
            xor += bytes((b, g, r, a))
    # AND 掩码：alpha=0 的位为 1
    row_bytes = ((w + 31) // 32) * 4
    and_mask = bytearray()
    for y in range(h - 1, -1, -1):
        row = bytearray(row_bytes)
        for x in range(w):
            if px.getpixel((x, y))[3] == 0:
                row[x // 8] |= 0x80 >> (x % 8)
        and_mask += row
    return header + bytes(xor) + bytes(and_mask)


def _png_entry(img: Image.Image) -> bytes:
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_ico(path: Path, sizes: list[int], alert: bool = False) -> None:
    entries = []
    for s in sizes:
        im = draw_alert(s) if alert else draw_mark(s)
        blob = _bmp_entry(im) if s <= 64 else _png_entry(im)
        entries.append((s, blob))
    n = len(entries)
    out = struct.pack("<HHH", 0, 1, n)
    offset = 6 + 16 * n
    dirs = b""
    for s, blob in entries:
        dim = 0 if s >= 256 else s
        dirs += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    path.write_bytes(out + dirs + b"".join(b for _s, b in entries))


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    STATIC.mkdir(parents=True, exist_ok=True)

    for s in SIZES:
        draw_mark(s).save(ASSETS / f"icon-{s}.png")
        draw_alert(s).save(ASSETS / f"alert-{s}.png")

    draw_mark(256).save(ROOT / "logo.png")
    draw_mark(256).save(STATIC / "logo.png")
    draw_mark(96).save(STATIC / "logo-glyph.png")
    draw_alert(96).save(STATIC / "logo-alert.png")

    # 打包用的小图
    for s in (16, 32, 128):
        draw_alert(s).save(ASSETS / f"alert-{s}.png")

    build_ico(ROOT / "icon.ico", [16, 20, 24, 32, 40, 48, 64, 128, 256])
    # 告警图标也做多档 ICO：托盘 16px 用 32px PNG 缩放会糊
    build_ico(ROOT / "icon-alert.ico", [16, 20, 24, 32, 48, 64], alert=True)
    build_ico(ASSETS.parent / "alert.ico", [16, 20, 24, 32, 48, 64], alert=True)

    print(f"尺寸档：{SIZES}")
    print(f"主题波形：≥{WAVE_MIN}px 显示（小尺寸只省略波形，气泡与圆点位置不变）")
    print(f"icon.ico: {[16,20,24,32,40,48,64,128,256]}")
    print(f"输出：assets/png/icon-*.png, alert-*.png, logo.png, "
          f"web/static/logo.png, logo-glyph.png, logo-alert.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())