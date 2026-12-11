"""新旧 logo 对比 + 各尺寸一致性检查。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets" / "png"
STATIC = ROOT / "src" / "wxmon" / "web" / "static"
OUT = ROOT / "docs" / "design" / "_logo_compare.png"

BG = (9, 13, 18)
FG = (225, 240, 232)
DIM = (120, 140, 132)
ACC = (52, 211, 130)


def main() -> int:
    W, H = 1240, 900
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # ── 上半：新 logo 全尺寸 ──
    d.text((20, 14), "新 logo · 全尺寸一致性（同一母版，仅 ≥48px 加盾牌细节）", fill=ACC)
    sizes = [16, 20, 24, 32, 34, 40, 48, 64, 96, 128, 256]
    x = 24
    for s in sizes:
        p = ASSETS / f"icon-{s}.png"
        im = Image.open(p).convert("RGBA")
        d.text((x, 44), str(s), fill=DIM)
        img.paste(im, (x, 60), im)
        x += max(s, 30) + 22

    # ── 中：实际使用位 ──
    d.text((20, 340), "实际使用场景（顶栏 / 任务栏 / 托盘 / 关于页 / 告警）", fill=ACC)
    y = 372
    items = [
        ("顶栏 34px", ASSETS / "icon-34.png", 34),
        ("任务栏 32px", ASSETS / "icon-32.png", 32),
        ("托盘 16px ×3", ASSETS / "icon-16.png", 16),
        ("关于页 56px", ASSETS / "icon-64.png", 56),
        ("告警 32px", ASSETS / "alert-32.png", 32),
        ("告警 96px", ASSETS / "alert-96.png", 96),
    ]
    x = 24
    for label, p, show in items:
        if not p.is_file():
            d.text((x, y), f"{label}\n缺失", fill=(220, 70, 70))
            x += 200
            continue
        im = Image.open(p).convert("RGBA")
        if show != im.size[0]:
            im = im.resize((show, show), Image.LANCZOS)
        if "16px" in label:
            im = im.resize((48, 48), Image.LANCZOS)
        d.text((x, y), label, fill=DIM)
        img.paste(im, (x, y + 20), im)
        x += max(show, 60) + 70

    # ── 下：32/34/40 三级放大对比（旧版跳变点，检查是否连续）──
    d.text((20, 520), "跳变点检查：32 / 34 / 40 / 48 px 放大 3 倍（造型应连续）", fill=ACC)
    x = 24
    for s in (32, 34, 40, 48, 64):
        p = ASSETS / f"icon-{s}.png"
        im = Image.open(p).convert("RGBA").resize((s * 3, s * 3), Image.NEAREST)
        d.text((x, 548), f"{s}px ×3", fill=DIM)
        img.paste(im, (x, 566), im)
        x += s * 3 + 34

    # ── 底：深/浅背景对比 ──
    d.text((20, 780), "深色任务栏 / 浅色标题栏下都要清晰", fill=ACC)
    for i, bg in enumerate([(250, 250, 250), (32, 36, 42), (9, 13, 18)]):
        box = [24 + i * 150, 806, 24 + i * 150 + 130, 876]
        d.rectangle(box, fill=bg)
        im = Image.open(ASSETS / "icon-32.png").convert("RGBA")
        img.paste(im, (box[0] + 16, box[1] + 18), im)
        t = Image.open(ASSETS / "icon-16.png").convert("RGBA")
        img.paste(t, (box[0] + 60, box[1] + 26), t)

    img.save(OUT)
    print("written:", OUT)

    # ── 一致性检查：相邻档位造型应连续 ──
    print("\n=== 造型连续性检查 ===")
    pairs = [(16, 24), (24, 32), (32, 40), (40, 48), (48, 64), (64, 96), (96, 128)]
    for s1, s2 in pairs:
        a = Image.open(ASSETS / f"icon-{s1}.png").convert("RGB")
        b = Image.open(ASSETS / f"icon-{s2}.png").convert("RGB").resize((s1, s1), Image.LANCZOS)
        diff = sum(
            1 for x1 in range(s1) for y1 in range(s1)
            if max(abs(a.getpixel((x1, y1))[i] - b.getpixel((x1, y1))[i])
                   for i in range(3)) > 40)
        pct = diff * 100 / (s1 * s1)
        flag = "✅ 连续" if pct < 20 else ("⚠️ 加了监控波形（主题细节）" if pct < 45 else "❌ 差异过大")
        print(f"  {s1}px vs {s2}px: 差异 {pct:5.1f}%  {flag}")

    ico = ROOT / "icon.ico"
    if ico.is_file():
        im = Image.open(ico)
        print(f"\nicon.ico 档位: {[s[0] for s in sorted(im.info.get('sizes', []))]}")
        print(f"  体积: {ico.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())