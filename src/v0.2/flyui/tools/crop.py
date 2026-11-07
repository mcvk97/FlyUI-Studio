"""截图裁剪（开发用）。

界面截图是整屏（几 MB），看细节不方便。这里用 PySide6 的 QImage
裁出需要的区域并缩放，方便逐像素检查界面。

用法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\crop.py <源> <目标> x y w h [缩放]
"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter


def crop(src, dst, x, y, w, h, scale=1.0):
    img = QImage(src)
    if img.isNull():
        raise SystemExit("读不出图片：%s" % src)
    rect = QRect(x, y, w, h).intersected(img.rect())
    if rect.isEmpty():
        raise SystemExit("裁剪区域超出图片范围：%dx%d+%d+%d（图片 %dx%d）"
                         % (w, h, x, y, img.width(), img.height()))
    part = img.copy(rect)
    if scale != 1.0:
        part = part.scaled(int(part.width() * scale), int(part.height() * scale),
                           Qt.KeepAspectRatio, Qt.SmoothTransformation)
    part.save(dst)
    print("%s  %dx%d  ← %s (%d,%d %dx%d)" % (dst, part.width(), part.height(),
                                           os.path.basename(src), x, y, w, h))


def main():
    args = sys.argv[1:]
    if len(args) < 6:
        print(__doc__)
        raise SystemExit(2)
    src, dst = args[0], args[1]
    x, y, w, h = (int(v) for v in args[2:6])
    scale = float(args[6]) if len(args) > 6 else 1.0
    crop(src, dst, x, y, w, h, scale)


if __name__ == "__main__":
    main()
