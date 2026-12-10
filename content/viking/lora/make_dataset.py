#!/usr/bin/env python3
"""LoRA dataset from `pipeline.py scan` hits: head+shoulders crops from the ORIGINAL photos.

  make_dataset.py sheet --work W --out cands.jpg            # numbered candidates (csim, face px) to review
  make_dataset.py build --work W --pick 0 3 7 ... --out DATASET [--size 1024]
      -> DATASET/rgnrr_XX.jpg (+ empty .txt captions to fill in by hand)

Crops smaller than --size are upscaled with nomos8k_sc_x4 (FACE_MODELS) and resized down to --size.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import faceutil as fu  # noqa: E402


def candidates(work, min_csim=0.5):
    R = json.load(open(f"{work}/hits.json"))
    C = np.load(f"{work}/identity_centroid.npy")
    out = []
    for r in R:
        if r["t"] is not None:  # video frames are not dataset material
            continue
        img = cv2.imread(r["src"])
        H, W = img.shape[:2]
        s = max(H, W) / 1600 if max(H, W) > 1600 else 1.0
        e = np.array(r["emb"])
        cs = float(e @ C / np.linalg.norm(e))
        if cs < min_csim:
            continue
        out.append({**r, "csim": cs, "scale": s, "box_o": [v * s for v in r["box"]]})
    out.sort(key=lambda r: -r["box_o"][2])
    return out


def crop(r, k=3.0):
    """Square head+shoulders crop: side = k * face box width, face centre at 40% from the top."""
    img = cv2.imread(r["src"])
    H, W = img.shape[:2]
    x, y, w, h = r["box_o"]
    side = min(k * w, W, H)
    cx, cy = x + w / 2, y + h / 2
    x0 = int(np.clip(cx - side / 2, 0, W - side))
    y0 = int(np.clip(cy - side * 0.40, 0, H - side))
    return img[y0:y0 + int(side), x0:x0 + int(side)]


def cmd_sheet(a):
    cs = candidates(a.work)
    tiles = []
    for i, r in enumerate(cs):
        t = cv2.resize(crop(r), (256, 256), interpolation=cv2.INTER_AREA)
        cv2.putText(t, f"{i} {r['csim']:.2f} {int(r['box_o'][2])}px", (4, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (0, 255, 255), 2)
        tiles.append(t)
    while len(tiles) % 8:
        tiles.append(np.zeros((256, 256, 3), np.uint8))
    cv2.imwrite(a.out, np.vstack([np.hstack(tiles[i:i + 8]) for i in range(0, len(tiles), 8)]),
                [cv2.IMWRITE_JPEG_QUALITY, 88])
    json.dump([{"i": i, "src": r["src"], "csim": r["csim"], "face_px": r["box_o"][2]} for i, r in enumerate(cs)],
              open(a.out + ".json", "w"), indent=1)
    print(len(cs), "candidates ->", a.out)


def cmd_build(a):
    cs = candidates(a.work)
    os.makedirs(a.out, exist_ok=True)
    meta = []
    for n, i in enumerate(a.pick):
        r = cs[i]
        c = crop(r)
        native = c.shape[0]
        if native < a.size:
            c = fu.upscale(c, "nomos8k_sc_x4", tile=128, overlap=12)
        c = cv2.resize(c, (a.size, a.size), interpolation=cv2.INTER_AREA)
        name = f"rgnrr_{n:02d}"
        cv2.imwrite(f"{a.out}/{name}.jpg", c, [cv2.IMWRITE_JPEG_QUALITY, 97])
        if not os.path.exists(f"{a.out}/{name}.txt"):
            open(f"{a.out}/{name}.txt", "w").close()
        meta.append({"name": name, "cand": i, "src": r["src"], "csim": r["csim"], "native_px": native,
                     "upscaled": native < a.size})
        print(name, i, native, "SR" if native < a.size else "", os.path.basename(r["src"]), flush=True)
    json.dump(meta, open(f"{a.out}/_meta.json", "w"), indent=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("sheet")
    s.add_argument("--work", required=True)
    s.add_argument("--out", required=True)
    b = sp.add_parser("build")
    b.add_argument("--work", required=True)
    b.add_argument("--pick", type=int, nargs="+", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--size", type=int, default=1024)
    a = ap.parse_args()
    {"sheet": cmd_sheet, "build": cmd_build}[a.cmd](a)


if __name__ == "__main__":
    main()
