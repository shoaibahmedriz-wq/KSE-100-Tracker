"""Tidies company logos so they look designed rather than screen-grabbed: the plain background is cut away
(only the part joined to the edges, so white lettering inside a badge stays), empty margins are trimmed,
every logo gets the same breathing room and is resized smoothly to a common height. Also gives each picture a
fingerprint (dhash) so logos checked by eye and turned down are not fetched again."""
import io
import numpy as np
import cv2
from PIL import Image, ImageFilter

OUT_H, OUT_W = 96, 340          # stored size: sharp on high-density screens at the size the page shows them


def to_image(data, ext):
    if ext == "svg":
        import cairosvg
        png = cairosvg.svg2png(bytestring=data, output_height=320)
        return Image.open(io.BytesIO(png)).convert("RGBA")
    return Image.open(io.BytesIO(data)).convert("RGBA")


def dhash(im, n=12):
    g = im.convert("RGBA")
    bg = Image.new("RGBA", g.size, "white"); bg.alpha_composite(g)
    a = np.asarray(bg.convert("L").resize((n + 1, n), Image.LANCZOS), dtype=np.int16)
    bits = (a[:, 1:] > a[:, :-1]).flatten()
    return "".join("1" if b else "0" for b in bits)


def close(h1, h2, tol=14):
    return len(h1) == len(h2) and sum(a != b for a, b in zip(h1, h2)) <= tol


def polish(im):
    """Returns (picture, notes) or (None, reason)."""
    im = im.convert("RGBA")
    a = np.asarray(im).copy()
    h, w = a.shape[:2]
    alpha = a[:, :, 3]
    notes = []
    if (alpha > 230).mean() > 0.97:                       # an opaque picture: find its plain background
        rgb = a[:, :, :3].astype(np.int16)
        border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
        med = np.median(border, axis=0)
        near_b = (np.abs(border - med).sum(1) < 42).mean()
        lum = 0.299 * med[0] + 0.587 * med[1] + 0.114 * med[2]
        if near_b >= 0.8 and lum > 185:                    # light plain ground: cut it away
            near = (np.abs(rgb - med).sum(2) < 42).astype(np.uint8)
            n, lab = cv2.connectedComponents(near, connectivity=4)
            edge = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))) - {0}
            bgm = np.isin(lab, list(edge)) & (near > 0)
            soft = cv2.GaussianBlur(bgm.astype(np.float32), (3, 3), 0)   # a soft edge, no jaggies
            a[:, :, 3] = np.minimum(alpha, ((1 - soft) * 255).astype(np.uint8))
            notes.append("background removed")
        elif near_b >= 0.8:
            notes.append("logo on its own coloured panel")
        else:
            notes.append("busy edges")
    al = a[:, :, 3]
    ys, xs = np.where(al > 24)
    if len(xs) == 0:
        return None, "blank"
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    cw, ch = x1 - x0, y1 - y0
    if ch < 12 or cw < 24 or (ch < 30 and cw < 90):        # a tiny icon would only be a blur when enlarged
        return None, "too small to read"
    cut = Image.fromarray(a[y0:y1, x0:x1], "RGBA")
    pad = int(round(max(cw, ch) * 0.06)) + 2
    box = Image.new("RGBA", (cw + 2 * pad, ch + 2 * pad), (255, 255, 255, 0))
    box.alpha_composite(cut, (pad, pad))
    s = min(OUT_H / box.height, OUT_W / box.width)
    if s > 1:
        notes.append(f"enlarged x{s:.1f}" if s > 2.2 else "")
    out = box.resize((max(1, round(box.width * s)), max(1, round(box.height * s))), Image.LANCZOS)
    if s > 1.6:                                           # enlarged: sharpen the edges back up a little
        out = out.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))
    return out, ", ".join(n for n in notes if n)
