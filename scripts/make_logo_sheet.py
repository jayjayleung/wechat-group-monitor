"""生成正式的品牌图标展示图（交付用）。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets" / "png"
OUT = ROOT / "docs" / "design" / "logo-sheet.png"

BG = (8, 12, 17)
CARD = (14, 20, 27)
LINE = (32, 43, 54)
FG = (232, 244, 237)
DIM = (118, 138, 128)
ACC = (52, 211, 130)

_FONT_CACHE: dict[int, ImageFont.FreeTypeFont] = {}


def F(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = int(size * 10) + (1 if bold else 0)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    for name in ("msyhbd.ttc" if bold else "msyh.ttc", "msyh.ttc", "simhei.ttf"):
        p = Path("C:/Windows/Fonts") / name
        if p.is_file():
            try:
                f = ImageFont.truetype(str(p), size)
                _FONT_CACHE[key] = f
                return f
            except Exception:
                continue
    f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def main() -> int:
    W, H = 1320, 1060
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # ── 标题 ──
    d.text((40, 30), "群聊守护 · 品牌图标", fill=FG, font=F(19, True))
    d.text((40, 58), "GroupTrace Brand Mark", fill=DIM, font=F(12))
    d.line([40, 84, W - 40, 84], fill=LINE)

    # ── 主图 256 ──
    big = Image.open(ASSETS / "icon-256.png").convert("RGBA")
    img.paste(big, (40, 106), big)

    tx = 340
    d.text((tx, 110), "造型语义 · 围绕「群成员变化监控」", fill=ACC, font=F(14, True))
    rows = [
        ("白色气泡", "群聊"),
        ("两个实心圆点", "群里的成员"),
        ("一个空心圆环", "已经离开的人"),
        ("底部波形", "实时监测"),
        ("绿色渐变底", "#34D383 → #10985C"),
    ]
    y = 142
    for k, v in rows:
        d.text((tx, y), "·", fill=ACC, font=F(13))
        d.text((tx + 14, y), k, fill=FG, font=F(13))
        d.text((tx + 165, y), v, fill=DIM, font=F(13))
        y += 26

    d.text((tx, y + 18), "尺寸一致性", fill=ACC, font=F(14, True))
    for i, t in enumerate([
        "全尺寸统一：气泡 + 三点 + 波形，无分级简化",
        "相邻档差异 2.0~3.5%（16→24→32→40→48→64→96→128）",
        "波形线宽 0.075S —— 早期 0.055S 时 16px 会糊成白块",
        "exe / 任务栏 / 顶栏 / 托盘看到的是同一个图形",
    ]):
        d.text((tx + 14, y + 44 + i * 22), "·", fill=ACC, font=F(13))
        d.text((tx + 26, y + 44 + i * 22), t, fill=DIM, font=F(12))

    # ── 全尺寸 ──
    d.line([40, 400, W - 40, 400], fill=LINE)
    d.text((40, 416), "全尺寸 · 同一几何母版，相邻档差异 2.0~3.5%",
           fill=ACC, font=F(14, True))
    x = 44
    for s in [16, 20, 24, 32, 34, 40, 48, 64, 96, 128]:
        im = Image.open(ASSETS / f"icon-{s}.png").convert("RGBA")
        d.text((x, 446), str(s), fill=DIM, font=F(11))
        img.paste(im, (x, 464), im)
        x += max(s, 34) + 26

    # ── 告警版 ──
    d.line([40, 618, W - 40, 618], fill=LINE)
    d.text((40, 634), "告警版 · 有新事件时托盘闪烁", fill=ACC, font=F(14, True))
    x = 44
    for s in [16, 32, 64, 96]:
        im = Image.open(ASSETS / f"alert-{s}.png").convert("RGBA")
        d.text((x, 664), str(s), fill=DIM, font=F(11))
        img.paste(im, (x, 682), im)
        x += max(s, 44) + 32

    # ── 使用场景 ──
    d.line([40, 810, W - 40, 810], fill=LINE)
    d.text((40, 826), "使用场景 · 各取原生尺寸，不做二次缩放",
           fill=ACC, font=F(14, True))
    scen = [
        ("顶栏 34px", "icon-34.png", (250, 250, 250), 34),
        ("任务栏 32px", "icon-32.png", (32, 36, 42), 32),
        ("托盘 16px", "icon-16.png", (18, 22, 28), 48),
        ("关于页 56px", "icon-64.png", CARD, 56),
    ]
    x = 44
    for label, f, bg, shown in scen:
        d.rectangle([x, 854, x + 240, 986], fill=bg, outline=LINE)
        d.text((x + 16, 860), label,
               fill=(90, 100, 108) if bg[0] > 200 else DIM, font=F(11))
        im = Image.open(ASSETS / f).convert("RGBA")
        if im.size[0] != shown:
            im = im.resize((shown, shown), Image.LANCZOS)
        img.paste(im, (x + 16, 900), im)
        x += 260

    img.save(OUT)
    print("written:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())