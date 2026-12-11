#!/usr/bin/env python3
"""Lay images out on a checkerboard contact sheet, nearest-neighbour scaled (Pillow only).

Every image in a row is cropped to the same box (the union of the row's opaque areas, alpha >= --alpha-cut) so
relative sprite sizes stay comparable. Rows are separated with a lone "/".

    python3 contact_sheet.py --out sheet.png --tile 384 --labels orig,idle,walk a.png b.png c.png / a2.png b2.png c2.png
"""
import argparse

from PIL import Image, ImageDraw


def checker(w, h, cell=16, a=(200, 200, 200), b=(140, 140, 140)):
    im = Image.new("RGB", (w, h), a)
    d = ImageDraw.Draw(im)
    for y in range(0, h, cell):
        for x in range((y // cell) % 2 * cell, w, cell * 2):
            d.rectangle([x, y, x + cell - 1, y + cell - 1], fill=b)
    return im


def union_box(images, cut):
    boxes = [im.getchannel("A").point(lambda v: 255 if v >= cut else 0).getbbox() for im in images]
    boxes = [b for b in boxes if b] or [(0, 0, *images[0].size)]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    pad = max(x1 - x0, y1 - y0) // 20
    w, h = images[0].size
    return max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--tile", type=int, default=384)
    ap.add_argument("--labels", default="")
    ap.add_argument("--alpha-cut", type=int, default=128)
    ap.add_argument("images", nargs="+")
    a = ap.parse_args()
    rows, cur = [], []
    for p in a.images:
        if p == "/":
            rows.append(cur); cur = []
        else:
            cur.append(p)
    rows.append(cur)
    labels = a.labels.split(",") if a.labels else []
    cols, gap, label_h = max(len(r) for r in rows), 8, 20 if labels else 0
    sheet = Image.new("RGB", (cols * (a.tile + gap) + gap, label_h + len(rows) * (a.tile + gap) + gap), (40, 40, 40))
    d = ImageDraw.Draw(sheet)
    for c, text in enumerate(labels):
        d.text((gap + c * (a.tile + gap) + 4, 4), text, fill=(230, 230, 230))
    for r, paths in enumerate(rows):
        ims = [Image.open(p).convert("RGBA") for p in paths]
        box = union_box(ims, a.alpha_cut)
        for c, im in enumerate(ims):
            crop = im.crop(box)
            s = a.tile / max(crop.size)
            crop = crop.resize((max(1, round(crop.width * s)), max(1, round(crop.height * s))), Image.NEAREST)
            tile = checker(a.tile, a.tile)
            tile.paste(crop, ((a.tile - crop.width) // 2, (a.tile - crop.height) // 2), crop)
            sheet.paste(tile, (gap + c * (a.tile + gap), label_h + gap + r * (a.tile + gap)))
    sheet.save(a.out)
    print(a.out, sheet.size)


if __name__ == "__main__":
    main()
