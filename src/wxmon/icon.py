"""画图标：青色渐变圆角方块 + 「门」。"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

from PIL import Image, ImageDraw, ImageFont

ICON_TEXT = "门"
ICON_COLORS = {"top": (56, 200, 226), "bottom": (10, 118, 148), "text": (4, 20, 26, 255)}

# 按 DPI 匹配字体
FONT_NAMES = ["msyhbd.ttc", "msyh.ttc"]
FONT_PATHS = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "/System/Library/Fonts/PingFang.ttc",  # macOS
]

def _get_font(size: int) -> ImageFont.FreeTypeFont:
    for p in FONT_PATHS:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                pass
    # 回退：等宽，但能保证有
    return ImageFont.load_default(size)


def draw_icon(size: int = 64) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 背景渐变
    radius = size // 5
    for y in range(size):
        t = y / (size - 1)
        c = tuple(int(ICON_COLORS["top"][i] + (ICON_COLORS["bottom"][i] - ICON_COLORS["top"][i]) * t) for i in range(3))
        draw.line([(0, y), (size, y)], fill=c + (255,))

    # 圆角遮罩
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    img.putalpha(mask)

    # 文字
    font = _get_font(int(size * 0.56))
    text_color = ICON_COLORS["text"]
    text_bbox = draw.textbbox((0, 0), ICON_TEXT, font=font)
    text_width, text_height = text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1]
    text_x = (size - text_width) / 2 - text_bbox[0]
    text_y = (size - text_height) / 2 - text_bbox[1]
    draw.text((text_x, text_y), ICON_TEXT, font=font, fill=text_color)

    return img


def create_ico(output_path: Union[str, Path], sizes: Optional[list[int]] = None) -> None:
    """生成多尺寸 ico 文件。"""
    if sizes is None:
        # Windows 常用图标尺寸
        sizes = [16, 24, 32, 48, 64, 128, 256]
    
    images = []
    for s in sizes:
        images.append(draw_icon(s))
    
    # Pillow 会自动组合多张图成 .ico
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(output_path, format="ICO", append_images=images[1:])


if __name__ == "__main__":
    # 直接运行：在当前目录生成 icon.ico（建议在项目根目录执行）
    create_ico("icon.ico")
    print("Generated icon.ico")
