"""对比当前 logo 在各尺寸/各场景下的样子，找出不统一点。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets" / "png"
STATIC = ROOT / "src" / "wxmon" / "web" / "static"
OUT = ROOT / "docs" / "design" / "_logo_audit.png"

BG = (10, 14, 20)
FG = (220, 235, 225)
DIM = (120, 140, 130)


def main() -> int:
    sizes = [16, 20, 24, 32, 34, 40, 48, 64, 96, 128, 256]
    pad = 18
    row_h = 300
    W = 1180
    H = 620
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    d.text((20, 14), "=== 各尺寸（icon.ico 里的档位 + web 用图）===", fill=FG)
    x = 20
    for s in sizes:
        p = ASSETS / f"icon-{s}.png"
        if not p.is_file():
            d.text((x, 40), f"{s}\n缺失", fill=(220, 60, 60))
            x += s + pad
            continue
        im = Image.open(p).convert("RGBA")
        d.text((x, 40), str(s), fill=DIM)
        img.paste(im, (x, 56), im)
        x += max(s, 30) + pad

    d.text((20, 330), "=== 实际使用位（按 UI 真实尺寸渲染）===", fill=FG)
    # 品牌区 34px
    y = 356
    d.text((20, y), "顶栏品牌 34px", fill=DIM)
    g = Image.open(STATIC / "logo-glyph.png").convert("RGBA").resize((34, 34), Image.LANCZOS)
    img.paste(g, (120, y - 4), g)

    # 任务栏 32px（标准版）
    d.text((220, y), "任务栏 32px", fill=DIM)
    t = Image.open(ASSETS / "icon-32.png").convert("RGBA")
    img.paste(t, (320, y - 4), t)

    # 托盘 16px
    d.text((420, y), "托盘 16px", fill=DIM)
    tr = Image.open(ASSETS / "icon-16.png").convert("RGBA")
    big = tr.resize((48, 48), Image.NEAREST)
    img.paste(big, (500, y - 16), big)

    # 设置页关于 56px
    d.text((580, y), "关于页 56px", fill=DIM)
    a = Image.open(STATIC / "logo-glyph.png").convert("RGBA").resize((56, 56), Image.LANCZOS)
    img.paste(a, (680, y - 16), a)

    d.text((780, y), "告警 32px", fill=DIM)
    ap = ASSETS.parent / "alert-32.png"
    if ap.is_file():
        al = Image.open(ap).convert("RGBA")
        img.paste(al, (860, y - 4), al)
    else:
        d.text((860, y), "缺失", fill=(220, 60, 60))

    # 放大对比：紧凑版 vs 标准版
    d.text((20, 440), "=== 32px 与 48px 放大 4 倍对比（看风格是否连续）===", fill=FG)
    for i, s in enumerate((24, 32, 40, 48, 64)):
        p = ASSETS / f"icon-{s}.png"
        if not p.is_file():
            continue
        im = Image.open(p).convert("RGBA")
        z = im.resize((s * 3, s * 3), Image.NEAREST)
        xx = 20 + i * 220
        d.text((xx, 466), f"{s}px ×3", fill=DIM)
        img.paste(z, (xx, 484), z)

    img.save(OUT)
    print("written:", OUT)

    # 检查 ico 内档位
    ico = ROOT / "icon.ico"
    if ico.is_file():
        im = Image.open(ico)
        sizes_in = sorted(im.info.get("sizes", []))
        print(f"icon.ico 内含 {len(sizes_in)} 档: {[s[0] for s in sizes_in]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())