#!/usr/bin/env python3
"""Print mode, size and alpha statistics for PNGs (needs Pillow and numpy).

    python3 check_alpha.py <image.png>...
"""
import sys
from PIL import Image
import numpy as np
for p in sys.argv[1:]:
    im = Image.open(p); print(p, im.mode, im.size)
    if im.mode == "RGBA":
        a = np.asarray(im)[..., 3]
        print(f"   alpha min {a.min()} max {a.max()} opaque(255) {(a == 255).mean():.1%} transparent(0) {(a == 0).mean():.1%} partial {((a > 0) & (a < 255)).mean():.1%} all_opaque {bool((a == 255).all())}")
