"""第二轮：围绕主题的精修方案。

核心约束：16px 托盘尺寸下，主题仍要能被看出来。
  所以任何新元素都必须「粗、少、位置固定」。

C2：粗折线波形（2 段，不是细 ECG）+ 气泡缩小
F ：最右圆点带斜杠（「取消/离开」的国际通用符号）
G ：右下角小箭头角标（与告警版橙点同位，视觉系统统一）
H ：气泡上方两道信号弧（「监测中」）
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "design" / "_logo_variants2.png"

GREEN_TOP = (52, 211, 130)
GREEN_BOT = (16, 152, 92)
GREEN = (22, 163, 74)
WHITE = (255, 255, 255)
BG = (8, 12, 17)
FG = (232, 244, 237)
DIM = (118, 138, 128)
ACC = (52, 211, 130)

_F: dict = {}


def F(size, bold=False):
    from PIL import ImageFont
    k = size * 10 + (1 if bold else 0)
    if k in _F:
        return _F[k]
    for n in ("msyhbd.ttc" if bold else "msyh.ttc", "msyh.ttc", "simhei.ttf"):
        p = Path("C:/Windows/Fonts") / n
        if p.is_file():
            try:
                f = ImageFont.truetype(str(p), size)
                _F[k] = f
                return f
            except Exception:
                pass
    f = ImageFont.load_default()
    _F[k] = f
    return f


def vgrad(size, top, bot):
    g = Image.new("RGB", (1, size))
    px = g.load()
    for y in range(size):
        t = y / max(1, size - 1)
        px[0, y] = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
    return g.resize((size, size), Image.BILINEAR)


def base_tile(S):
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1],
                                           radius=int(S * 0.225), fill=255)
    tile = vgrad(S, GREEN_TOP, GREEN_BOT).convert("RGBA")
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(tile, (0, 0), mask)
    return out


def bubble(d, S, top=0.215, bottom=0.655):
    bx0, by0 = int(S * 0.175), int(S * top)
    bx1, by1 = int(S * 0.825), int(S * bottom)
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(S * 0.115), fill=WHITE)
    d.polygon([
        (int(S * 0.285), by1 - int(S * 0.012)),
        (int(S * 0.265), int(S * 0.775)),
        (int(S * 0.465), by1 - int(S * 0.012)),
    ], fill=WHITE)
    return bx0, by0, bx1, by1


def dots(d, S, cy, xs, dot_r=0.062, hollow_last=True):
    dot = int(S * dot_r)
    for i, r in enumerate(xs):
        cx = int(S * r)
        if hollow_last and i == len(xs) - 1:
            d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN)
            ir = dot - max(int(S * 0.014), 2)
            d.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], fill=WHITE)
        else:
            d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN)


# ── C2：粗折线波形 ──
def draw_C2(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S, 0.165, 0.575)
    dots(d, S, (by0 + by1) // 2, (0.330, 0.478, 0.626))
    # 粗折线：三段，只有 4 个点 —— 16px 也能看出「有起伏」
    w = max(int(S * 0.048), 3)
    pts = [
        (int(S * 0.250), int(S * 0.755)),
        (int(S * 0.420), int(S * 0.755)),
        (int(S * 0.500), int(S * 0.640)),
        (int(S * 0.580), int(S * 0.860)),
        (int(S * 0.660), int(S * 0.755)),
        (int(S * 0.790), int(S * 0.755)),
    ]
    d.line(pts, fill=WHITE, width=w, joint="curve")
    # 端点圆角
    r = w // 2
    for x, y in (pts[0], pts[-1]):
        d.ellipse([x - r, y - r, x + r, y + r], fill=WHITE)
    return im.resize((size, size), Image.LANCZOS)


# ── F：最右点带斜杠 ──
def draw_F(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S)
    cy = (by0 + by1) // 2
    dot = int(S * 0.062)
    cx3 = int(S * 0.645)
    # 前两个实心
    for r in (0.355, 0.500):
        cx = int(S * r)
        d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN)
    # 第三个：空心 + 斜杠
    d.ellipse([cx3 - dot, cy - dot, cx3 + dot, cy + dot], fill=GREEN)
    ir = dot - max(int(S * 0.014), 2)
    d.ellipse([cx3 - ir, cy - ir, cx3 + ir, cy + ir], fill=WHITE)
    w = max(int(S * 0.022), 2)
    o = int(dot * 1.05)
    d.line([(cx3 - o, cy - o), (cx3 + o, cy + o)], fill=GREEN, width=w)
    return im.resize((size, size), Image.LANCZOS)


# ── G：右下角箭头角标 ──
def draw_G(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S, 0.190, 0.610)
    dots(d, S, (by0 + by1) // 2, (0.355, 0.500, 0.645))
    # 右下角白色圆形底 + 绿色「离开」箭头（↘）
    r = int(S * 0.150)
    cx, cy = int(S * 0.790), int(S * 0.790)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=WHITE)
    w = max(int(S * 0.030), 2)
    ir = int(r * 0.52)
    # 斜向箭头 ↘
    d.line([(cx - ir, cy - ir), (cx + ir, cy + ir)], fill=GREEN, width=w)
    ah = int(r * 0.58)
    d.line([(cx + ir, cy + ir), (cx + ir - ah, cy + ir)], fill=GREEN, width=w)
    d.line([(cx + ir, cy + ir), (cx + ir, cy + ir - ah)], fill=GREEN, width=w)
    return im.resize((size, size), Image.LANCZOS)


# ── H：气泡上方信号弧 ──
def draw_H(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S, 0.290, 0.700)
    dots(d, S, (by0 + by1) // 2, (0.355, 0.500, 0.645))
    # 气泡上方两道弧（信号/监测中）
    for rr, wid in ((0.300, 0.034), (0.180, 0.032)):
        box = [int(S * (0.5 - rr)), int(S * 0.230 - rr * S),
               int(S * (0.5 + rr)), int(S * 0.230 + rr * S)]
        d.arc(box, start=205, end=335, fill=WHITE,
              width=max(int(S * wid), 2))
    return im.resize((size, size), Image.LANCZOS)


def draw_A(size):
    """基线：当前版本。"""
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S)
    dots(d, S, (by0 + by1) // 2, (0.355, 0.500, 0.645))
    return im.resize((size, size), Image.LANCZOS)


VARIANTS = [
    ("A", "气泡 + 三点（当前基线）", "干净，但像通用聊天软件", draw_A),
    ("C2", "粗折线波形", "监控感强，16px 仍能看出起伏 ★", draw_C2),
    ("F", "最右点加斜杠", "「取消/离开」通用符号，极简", draw_F),
    ("G", "右下角离开箭头", "与告警橙点同位，系统统一", draw_G),
    ("H", "气泡上方信号弧", "「监测中」，语义偏被动", draw_H),
]


def main() -> int:
    W, H = 1360, 900
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    d.text((36, 26), "第二轮：16px 仍要能读出主题", fill=FG, font=F(19, True))
    d.text((36, 54), "粗、少、位置固定 —— 小尺寸下唯一能活下来的做法",
           fill=DIM, font=F(12))
    d.line([36, 80, W - 36, 80], fill=(32, 43, 54))

    col_w = (W - 72) // 5
    for i, (key, label, note, fn) in enumerate(VARIANTS):
        x = 36 + i * col_w
        d.text((x + 8, 100), key, fill=ACC, font=F(17, True))
        big = fn(168)
        img.paste(big, (x + 8, 126), big)

        y = 126 + 168 + 16
        xx = x + 8
        for s in (16, 20, 24, 32, 40, 48):
            sm = fn(s)
            img.paste(sm, (xx, y), sm)
            xx += s + 8

        d.text((x + 8, y + 62), label, fill=FG, font=F(12))
        d.text((x + 8, y + 82), note, fill=DIM, font=F(11))

    # 16px 放大对照（关键判据）
    d.line([36, H - 150, W - 36, H - 150], fill=(32, 43, 54))
    d.text((36, H - 138), "16px 放大 6 倍对照（最终裁决）", fill=ACC, font=F(13, True))
    x = 40
    for key, _l, _n, fn in VARIANTS:
        sm = fn(16).resize((96, 96), Image.NEAREST)
        d.text((x, H - 112), key, fill=DIM, font=F(11))
        img.paste(sm, (x, H - 94), sm)
        x += 116

    img.save(OUT)
    print("written:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())