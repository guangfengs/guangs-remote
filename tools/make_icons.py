#!/usr/bin/env python3
"""生成 guang's 远程 的 Logo 与各平台图标（assets/ 下的 .png/.icns/.ico）。

用法：client/.venv/bin/python tools/make_icons.py
设计：蓝紫渐变圆角方块 + 白色显示器 + 屏幕内的鼠标指针（代表远程控制）。
"""
import math
import os
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")
os.makedirs(ASSETS, exist_ok=True)

S = 4096  # 4x 超采样画布，最终缩到 1024


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def make_background(size):
    """圆角方块 + 对角渐变 + 左上角柔光。返回 RGBA。"""
    c_tl = (47, 111, 237)   # #2F6FED
    c_br = (124, 58, 237)   # #7C3AED
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    # 小尺寸渐变再放大，避免 4096x4096 逐像素太慢
    n = 256
    small = Image.new("RGBA", (n, n))
    sp = small.load()
    for y in range(n):
        for x in range(n):
            t = max(0.0, min(1.0, (x + y) / (2.0 * (n - 1))))
            # 轻微 S 曲线让中间过渡更柔和
            t = t * t * (3 - 2 * t)
            r, g, b = lerp(c_tl, c_br, t)
            sp[x, y] = (r, g, b, 255)
    grad = small.resize((size, size), Image.BICUBIC)

    # 左上角高光
    glow = Image.new("L", (size, size), 0)
    gd = ImageDraw.Draw(glow)
    cx, cy = int(size * 0.22), int(size * 0.18)
    rad = int(size * 0.55)
    for i in range(40):
        rr = rad * (1 - i / 40.0)
        v = int(38 * (i / 40.0) ** 1.5)
        gd.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=v)
    glow = glow.filter(ImageFilter.GaussianBlur(size // 20))
    white = Image.new("RGBA", (size, size), (255, 255, 255, 255))
    grad = Image.composite(white, grad, glow.point(lambda v: int(v * 0.55)))
    # 重新叠回底色（高光只是提亮）
    base = small.resize((size, size), Image.BICUBIC)
    grad = Image.blend(base, white, 0.0)
    glow_alpha = glow.point(lambda v: min(255, int(v * 0.9)))
    grad = Image.composite(white, base, glow_alpha.point(lambda v: int(v * 0.45)))

    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    m = int(size * 0.03)
    radius = int(size * 0.225)
    md.rounded_rectangle([m, m, size - m, size - m], radius=radius, fill=255)
    img.paste(grad, (0, 0), mask)

    # 内侧细描边（顶部提亮）
    edge = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ed = ImageDraw.Draw(edge)
    ed.rounded_rectangle([m, m, size - m, size - m], radius=radius, outline=(255, 255, 255, 46), width=max(2, size // 170))
    img = Image.alpha_composite(img, edge)
    return img


def draw_glyph(img):
    size = img.width
    d = ImageDraw.Draw(img)
    u = size / 1024.0

    def R(x0, y0, x1, y1, r):
        return [x0 * u, y0 * u, x1 * u, y1 * u], r * u

    white = (255, 255, 255, 255)
    # 显示器机身
    box, r = R(214, 238, 810, 676, 72)
    d.rounded_rectangle(box, radius=r, fill=white)
    # 屏幕（挖空，露出渐变底）
    box, r = R(270, 294, 754, 620, 40)
    # 用带圆角的蒙版贴一块深色渐变屏
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=r, fill=255)
    screen = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(screen)
    sx0, sy0, sx1, sy1 = [int(v) for v in box]
    for y in range(sy0, sy1):
        t = (y - sy0) / max(1, (sy1 - sy0))
        c = lerp((22, 34, 96), (62, 44, 148), t)
        sd.line([(sx0, y), (sx1, y)], fill=(c[0], c[1], c[2], 255))
    img.paste(screen, (0, 0), mask)

    # 屏幕内左上角三颗“状态点”
    for i, col in enumerate([(255, 255, 255, 235), (255, 255, 255, 150), (255, 255, 255, 90)]):
        cx, cy, rr = (330 + i * 44) * u, 354 * u, 11 * u
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=col)

    # 屏幕内：鼠标指针（带阴影，完全位于深色屏幕内）
    def cursor(ox, oy, scale):
        pts = [(0, 0), (0, 300), (76, 232), (132, 356), (190, 330), (136, 208), (236, 208)]
        return [((ox + x * scale) * u, (oy + y * scale) * u) for x, y in pts]

    pts = cursor(492, 352, 0.70)
    d.polygon([(x + 7 * u, y + 10 * u) for x, y in pts], fill=(0, 0, 0, 110))
    d.polygon(pts, fill=white)
    d.line(pts + [pts[0]], fill=white, width=int(7 * u), joint="curve")

    # 显示器支架
    d.polygon([(466 * u, 672 * u), (558 * u, 672 * u), (586 * u, 748 * u), (438 * u, 748 * u)], fill=white)
    box, r = R(382, 748, 642, 792, 22)
    d.rounded_rectangle(box, radius=r, fill=white)
    return img


def make_logo(size=1024):
    img = make_background(S)
    img = draw_glyph(img)
    return img.resize((size, size), Image.LANCZOS)


def make_tray(size_px, scale=1):
    """macOS 菜单栏模板图：黑色 + alpha。"""
    w = size_px * scale
    img = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    k = w / 18.0
    # 显示器外框
    d.rounded_rectangle([1.6 * k, 3.4 * k, 16.4 * k, 12.6 * k], radius=2.1 * k, outline=(0, 0, 0, 255), width=max(1, int(round(1.5 * k))))
    # 屏幕里的指针点
    d.polygon([(6.6 * k, 6.2 * k), (6.6 * k, 10.6 * k), (8.2 * k, 9.2 * k), (9.4 * k, 11.4 * k), (10.5 * k, 10.9 * k), (9.3 * k, 8.8 * k), (11.2 * k, 8.8 * k)], fill=(0, 0, 0, 255))
    # 底座
    d.line([(7.0 * k, 12.6 * k), (7.0 * k, 14.4 * k)], fill=(0, 0, 0, 255), width=max(1, int(round(1.5 * k))))
    d.line([(11.0 * k, 12.6 * k), (11.0 * k, 14.4 * k)], fill=(0, 0, 0, 255), width=max(1, int(round(1.5 * k))))
    d.rounded_rectangle([5.2 * k, 14.4 * k, 12.8 * k, 15.7 * k], radius=0.6 * k, fill=(0, 0, 0, 255))
    return img


def main():
    logo = make_logo(1024)
    logo.save(os.path.join(ASSETS, "logo.png"))
    for sz in (16, 24, 32, 48, 64, 128, 256, 512):
        logo.resize((sz, sz), Image.LANCZOS).save(os.path.join(ASSETS, f"logo_{sz}.png"))

    # Windows .ico（多尺寸）
    ico = logo.resize((256, 256), Image.LANCZOS)
    ico.save(os.path.join(ASSETS, "icon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

    # macOS .icns
    iconset = os.path.join(ASSETS, "AppIcon.iconset")
    shutil.rmtree(iconset, ignore_errors=True)
    os.makedirs(iconset)
    specs = [
        ("icon_16x16.png", 16), ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32), ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128), ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256), ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512), ("icon_512x512@2x.png", 1024),
    ]
    for name, sz in specs:
        logo.resize((sz, sz), Image.LANCZOS).save(os.path.join(iconset, name))
    subprocess.run(["iconutil", "-c", "icns", iconset, "-o", os.path.join(ASSETS, "AppIcon.icns")], check=True)
    shutil.rmtree(iconset, ignore_errors=True)

    # 菜单栏模板图标
    make_tray(18, 1).save(os.path.join(ASSETS, "tray_mac.png"))
    make_tray(18, 2).save(os.path.join(ASSETS, "tray_mac@2x.png"))

    print("icons written to", ASSETS)
    for f in sorted(os.listdir(ASSETS)):
        p = os.path.join(ASSETS, f)
        print(" ", f, os.path.getsize(p))


if __name__ == "__main__":
    main()
