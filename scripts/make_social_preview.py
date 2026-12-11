"""生成 GitHub Social Preview 图（1280x640）。

布局：深色底 + 标题区 + 真实界面截图。
素材是 demo 数据截图，不含任何真实群名/成员。
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "docs" / "screenshots" / "02-wide.png"
OUT = ROOT / "docs" / "social-preview.png"

W, H = 1280, 640
BG = (6, 10, 14)            # 与界面一致的深底色
GREEN = (34, 197, 94)
GREEN_LT = (134, 239, 172)
FG = (226, 236, 230)
DIM = (148, 163, 168)

_FONTS: dict[int, ImageFont.FreeTypeFont] = {}


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = size * 10 + (1 if bold else 0)
    if key in _FONTS:
        return _FONTS[key]
    names = ("msyhbd.ttc", "msyh.ttc") if bold else ("msyh.ttc",)
    for n in names:
        p = Path("C:/Windows/Fonts") / n
        if p.is_file():
            f = ImageFont.truetype(str(p), size)
            _FONTS[key] = f
            return f
    f = ImageFont.load_default()
    _FONTS[key] = f
    return f


def main() -> int:
    if not SRC.is_file():
        print(f"缺少素材 {SRC}")
        return 1

    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)

    # 顶部绿色细条
    d.rectangle([0, 0, W, 5], fill=GREEN)

    # 标题区
    d.text((48, 36), "群聊守护", fill=FG, font=font(52, bold=True))
    d.text((48, 108), "GroupTrace", fill=GREEN_LT, font=font(26, bold=True))
    d.text((48, 152),
           "微信群成员变动监控 · 退群 / 被踢 / 入群 / 撤回 实时告警",
           fill=DIM, font=font(21))
    d.text((48, 186),
           "微信 3.9.x Hook 与 4.x 本地库双通道 · PySide6 桌面端 + Web 控制台",
           fill=DIM, font=font(17))

    # 截图：宽 1184，从 y=238 开始（留出底部）
    shot = Image.open(SRC).convert("RGB")
    sw = 1184
    sh = int(shot.height * sw / shot.width)
    shot = shot.resize((sw, sh), Image.LANCZOS)

    x = (W - sw) // 2
    y = 238
    # 边框与投影感：先画一层深色圆角底
    d.rounded_rectangle([x - 8, y - 8, x + sw + 8, y + sh + 8], radius=18,
                        fill=(16, 24, 33), outline=(45, 60, 72), width=2)
    canvas.paste(shot, (x, y))

    # 若截图超高，底部裁掉（保持在画布内）
    if y + sh > H:
        canvas = canvas.crop((0, 0, W, H))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(OUT)
    print(f"written: {OUT}  {canvas.size}  {OUT.stat().st_size / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
