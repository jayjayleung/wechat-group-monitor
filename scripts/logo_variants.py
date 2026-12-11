"""围绕「群成员变化监控」主题的图标方案对比。

方案 A（当前）：气泡 + 3 点，末点空心
方案 B（离开箭头）：气泡 + 2 点 + 空心点 + 向下箭头
方案 C（监控波形）：气泡 + 3 点 + 底部 ECG 波形
方案 D（雷达扫描）：气泡 + 3 点 + 外圈扫描弧
方案 E（人形剪影）：气泡 + 3 个简化人形，最右轮廓
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "design" / "_logo_variants.png"

GREEN_TOP = (52, 211, 130)
GREEN_BOT = (16, 152, 92)
GREEN = (22, 163, 74)
WHITE = (255, 255, 255)
DARK = (12, 122, 74)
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
    """绿色圆角方块底图。"""
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1],
                                           radius=int(S * 0.225), fill=255)
    tile = vgrad(S, GREEN_TOP, GREEN_BOT).convert("RGBA")
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(tile, (0, 0), mask)
    return out


def bubble(d, S, top_ratio=0.215, bottom_ratio=0.655):
    """白色气泡 + 尾巴。返回 (bx0, by0, bx1, by1)。"""
    bx0, by0 = int(S * 0.175), int(S * top_ratio)
    bx1, by1 = int(S * 0.825), int(S * bottom_ratio)
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(S * 0.115), fill=WHITE)
    d.polygon([
        (int(S * 0.285), by1 - int(S * 0.012)),
        (int(S * 0.265), int(S * 0.775)),
        (int(S * 0.465), by1 - int(S * 0.012)),
    ], fill=WHITE)
    return bx0, by0, bx1, by1


def dots_three(d, S, cy, dot_r=0.062, ring=0.014, hollow_last=True, xs=None):
    dot = int(S * dot_r)
    xs = xs or (0.355, 0.500, 0.645)
    for i, r in enumerate(xs):
        cx = int(S * r)
        if hollow_last and i == 2:
            d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN)
            ir = dot - max(int(S * ring), 2)
            d.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], fill=WHITE)
        else:
            d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN)


def person(d, S, cx_r, cy_r, scale=1.0):
    """简化人形：圆头 + 半圆肩。"""
    head_r = int(S * 0.042 * scale)
    cx = int(S * cx_r)
    cy = int(S * cy_r)
    d.ellipse([cx - head_r, cy - head_r * 2, cx + head_r, cy], fill=GREEN)
    body_w = int(S * 0.052 * scale)
    body_h = int(S * 0.038 * scale)
    d.rounded_rectangle([cx - body_w, cy + int(head_r * 0.4),
                         cx + body_w, cy + int(head_r * 0.4) + body_h],
                        radius=body_w // 2, fill=GREEN)


# ─────────── 方案 A：气泡 + 3 点（当前）───────────
def draw_A(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S)
    dots_three(d, S, (by0 + by1) // 2)
    return im.resize((size, size), Image.LANCZOS)


# ─────────── 方案 B：气泡 + 2 点 + 离开箭头 ───────────
def draw_B(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S)
    cy = (by0 + by1) // 2
    dot = int(S * 0.062)
    # 左边两个实心
    for r in (0.330, 0.478):
        cx = int(S * r)
        d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=GREEN)
    # 第三个位置：空心 + 下方箭头（正在离开）
    cx3 = int(S * 0.620)
    d.ellipse([cx3 - dot, cy - dot, cx3 + dot, cy + dot], fill=GREEN)
    ir = dot - max(int(S * 0.013), 2)
    d.ellipse([cx3 - ir, cy - ir, cx3 + ir, cy + ir], fill=WHITE)
    # 向下箭头（气泡内右下方）
    ax = cx3
    ay0 = cy + int(S * 0.085)
    ay1 = by1 - int(S * 0.030)
    w = max(int(S * 0.012), 2)
    d.line([(ax, ay0), (ax, ay1)], fill=GREEN, width=w)
    hw = int(S * 0.030)
    d.polygon([(ax - hw, ay1 - int(S * 0.018)),
               (ax + hw, ay1 - int(S * 0.018)),
               (ax, ay1 + int(S * 0.008))], fill=GREEN)
    return im.resize((size, size), Image.LANCZOS)


# ─────────── 方案 C：气泡 + 3 点 + 监控波形 ───────────
def draw_C(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S, 0.185, 0.560)
    dots_three(d, S, (by0 + by1) // 2)
    # 底部 ECG 波形（气泡下方）
    w = max(int(S * 0.026), 2)
    pts = [
        (int(S * 0.230), int(S * 0.760)),
        (int(S * 0.360), int(S * 0.760)),
        (int(S * 0.415), int(S * 0.665)),
        (int(S * 0.475), int(S * 0.845)),
        (int(S * 0.535), int(S * 0.720)),
        (int(S * 0.590), int(S * 0.760)),
        (int(S * 0.775), int(S * 0.760)),
    ]
    d.line(pts, fill=WHITE, width=w, joint="curve")
    return im.resize((size, size), Image.LANCZOS)


# ─────────── 方案 D：气泡 + 3 点 + 雷达扫描弧 ───────────
def draw_D(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    # 外圈扫描弧（更深的绿，形成「雷达」暗示）
    for i, (rr, wid) in enumerate(((0.415, 0.030), (0.335, 0.024))):
        box = [int(S * (0.5 - rr)), int(S * (0.5 - rr)),
               int(S * (0.5 + rr)), int(S * (0.5 + rr))]
        d.arc(box, start=200, end=340, fill=DARK,
              width=max(int(S * wid), 2))
    _b0, by0, _b1, by1 = bubble(d, S)
    dots_three(d, S, (by0 + by1) // 2)
    return im.resize((size, size), Image.LANCZOS)


# ─────────── 方案 E：气泡 + 3 个人形 ───────────
def draw_E(size):
    S = max(96, size * 8)
    im = base_tile(S)
    d = ImageDraw.Draw(im)
    _b0, by0, _b1, by1 = bubble(d, S)
    cy_r = (by0 + by1) / 2 / S
    for r in (0.330, 0.500, 0.670):
        person(d, S, r, cy_r - 0.010)
    # 最右人形用轮廓（离开）
    cx = int(S * 0.670)
    cyy = int(S * cy_r) - int(S * 0.010)
    head_r = int(S * 0.042)
    ring = max(int(S * 0.013), 2)
    d.ellipse([cx - head_r, cyy - head_r * 2, cx + head_r, cyy], fill=WHITE)
    d.ellipse([cx - head_r + ring, cyy - head_r * 2 + ring,
               cx + head_r - ring, cyy - ring], fill=GREEN)
    return im.resize((size, size), Image.LANCZOS)


VARIANTS = [
    ("A", "气泡 + 三点\n（当前）", draw_A),
    ("B", "气泡 + 离开箭头", draw_B),
    ("C", "气泡 + 监控波形", draw_C),
    ("D", "气泡 + 雷达扫描", draw_D),
    ("E", "气泡 + 人形剪影", draw_E),
]


def main() -> int:
    W, H = 1360, 880
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    d.text((36, 26), "围绕「群成员变化监控」的图标方案", fill=FG, font=F(19, True))
    d.text((36, 54), "选一个方向，我再精修细节与全套尺寸",
           fill=DIM, font=F(12))
    d.line([36, 80, W - 36, 80], fill=(32, 43, 54))

    col_w = (W - 72) // 5
    for i, (key, label, fn) in enumerate(VARIANTS):
        x = 36 + i * col_w
        d.text((x + 8, 100), key, fill=ACC, font=F(17, True))
        # 大图 168
        big = fn(168)
        img.paste(big, (x + 8, 126), big)
        # 小尺寸行
        y = 126 + 168 + 16
        xx = x + 8
        for s in (16, 20, 24, 32, 40, 48):
            sm = fn(s)
            img.paste(sm, (xx, y), sm)
            xx += s + 8
        # 说明
        for j, line in enumerate(label.split("\n")):
            d.text((x + 8, y + 62 + j * 18), line, fill=DIM, font=F(12))

    # 底部说明
    d.line([36, H - 96, W - 36, H - 96], fill=(32, 43, 54))
    notes = [
        "A 最通用但像聊天软件，未体现「变化」",
        "B 用向下箭头直白表达「有人离开」，16px 仍可辨",
        "C 波形强化「实时监控」，但 16px 会糊成一团",
        "D 雷达弧在深绿上对比低，小尺寸几乎看不见",
        "E 人形语义最准，但 16~24px 细节全丢",
    ]
    for i, t in enumerate(notes):
        d.text((36, H - 80 + i * 15), t, fill=DIM, font=F(11.5))

    img.save(OUT)
    print("written:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())