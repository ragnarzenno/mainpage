#!/usr/bin/env python3
"""Likeness pipeline: real photos/videos -> identity -> Viking base -> face swap -> restore -> score.

  pipeline.py scan    --media DIR --anchor PHOTO [--anchor PHOTO ...] --work WORK
  pipeline.py pick    --work WORK                     # identity_src.npy, identity_centroid.npy, refs/ref_XX.jpg, refs_sheet.jpg
  pipeline.py compose --work WORK BASE.png [...]      # WORK/final/BEST_<base>.png + scores

Models: see faceutil.py ($FACE_MODELS). Base images: viking_portrait.py with refs from `pick`
(use bald/frontal/closed-mouth refs; photos with a distinctive pose leak into composition).
Scale: own real photos score ~0.85-0.87 vs centroid; swapped finals 0.80-0.84.
"""
from __future__ import annotations

import argparse
import glob
import json
import os

import cv2
import numpy as np

import faceutil as fu

SWAP_CHAINS = ["inswapper_128+hyperswap_1b_256", "hyperswap_1b_256+hyperswap_1b_256"]


def cmd_scan(a):
    os.makedirs(f"{a.work}/hits", exist_ok=True)
    anchors = []
    for p in a.anchor:
        img = cv2.imread(p)
        anchors.append(fu.embed(img, fu.main_face(img)).nemb)
    C = np.mean(anchors, 0)
    C /= np.linalg.norm(C)
    recs = []

    def process(img, src, t=None):
        h, w = img.shape[:2]
        if max(h, w) > 1600:
            s = 1600 / max(h, w)
            img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
        for f in fu.detect(img, 0.7):
            if f.box[2] < 40:
                continue
            fu.embed(img, f)
            sim = fu.cos(C, f.nemb)
            if sim < a.min_sim:
                continue
            path = f"{a.work}/hits/{len(recs):05d}.jpg"
            cv2.imwrite(path, img, [cv2.IMWRITE_JPEG_QUALITY, 95])
            recs.append({"i": len(recs), "src": src, "t": t, "sim": sim, **fu.quality(img, f),
                         "kps": f.kps.tolist(), "box": f.box.tolist(), "emb": f.emb.tolist(), "frame": path})

    files = sorted(glob.glob(f"{a.media}/**/*", recursive=True))
    for p in files:
        ext = p.lower().rsplit(".", 1)[-1]
        if ext in ("jpg", "jpeg", "png", "webp"):
            img = cv2.imread(p)
            if img is not None:
                process(img, p)
        elif ext in ("mp4", "mov", "webm", "mkv"):
            cap = cv2.VideoCapture(p)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25
            step, k = max(int(round(fps / a.fps)), 1), 0
            while cap.grab():
                if k % step == 0:
                    ok, fr = cap.retrieve()
                    if ok:
                        process(fr, p, round(k / fps, 2))
                k += 1
            print(os.path.basename(p), "hits", len(recs), flush=True)
    json.dump(recs, open(f"{a.work}/hits.json", "w"))
    print("hits", len(recs))


def cmd_pick(a):
    R = json.load(open(f"{a.work}/hits.json"))
    E = np.array([r["emb"] for r in R])
    N = E / np.linalg.norm(E, axis=1, keepdims=True)
    C = N[[r["sim"] > 0.55 for r in R]].mean(0)
    for _ in range(3):
        C /= np.linalg.norm(C)
        s = N @ C
        C = N[s > np.percentile(s, 50)].mean(0)
    C /= np.linalg.norm(C)
    for r, v in zip(R, N @ C):
        r["csim"] = float(v)
    good = [r for r in R if r["csim"] > 0.5]
    good.sort(key=lambda r: (min(r["iod"], 120) / 120) * 0.35 + min(np.log1p(r["sharp"]) / 8, 1) * 0.25
              + (1 - min(r["yaw"], 0.5) / 0.5) * 0.2 + r["csim"] * 0.2 - (r["roll"] > 12) * 0.2, reverse=True)
    np.save(f"{a.work}/identity_src.npy", np.mean([r["emb"] for r in good[:40]], 0))
    np.save(f"{a.work}/identity_centroid.npy", C)
    os.makedirs(f"{a.work}/refs", exist_ok=True)
    picks, tiles = [], []
    for r in good:
        if any(p["src"] == r["src"] and (p["t"] is None or r["t"] is None or abs(p["t"] - r["t"]) < 3) for p in picks):
            continue
        if any(float(N[p["i"]] @ N[r["i"]]) > 0.93 for p in picks):
            continue
        picks.append(r)
        img = cv2.imread(r["frame"])
        x, y, w, h = r["box"]
        side = max(w, h) * 1.9
        x0, y0 = int(max(x + w / 2 - side / 2, 0)), int(max(y + h / 2 - side * 0.45, 0))
        crop = img[y0:int(y0 + side), x0:int(x0 + side)]
        k = len(picks) - 1
        cv2.imwrite(f"{a.work}/refs/ref_{k:02d}.jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 97])
        t = cv2.resize(crop, (240, 240))
        cv2.putText(t, f"{k} {r['csim']:.2f}", (4, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        tiles.append(t)
        if len(picks) == a.n:
            break
    while len(tiles) % 6:
        tiles.append(np.zeros((240, 240, 3), np.uint8))
    cv2.imwrite(f"{a.work}/refs_sheet.jpg", np.vstack([np.hstack(tiles[i:i + 6]) for i in range(0, len(tiles), 6)]))
    print("good", len(good), "picks", len(picks), "self-sim top40 %.3f" % np.mean([r["csim"] for r in good[:40]]))


def finalize(base_img, src, C, chain, blur=0.3, enh="gpen_bfr_512", blend=0.75, overlays=False, clarity=0.0):
    img = base_img
    for m in chain.split("+"):
        img = fu.swap(img, fu.main_face(img), src, m, blur=blur, relight=0.5)
    img = fu.restore(img, fu.main_face(img), enh, blend=blend)
    if overlays:
        img = fu.keep_overlays(img, base_img, fu.main_face(img))
    if clarity:
        img = fu.clarity(img, fu.main_face(img), clarity)
    return img, fu.cos(C, fu.embed(img, fu.main_face(img)).nemb)


def finish4k(img, base_img, src, C, long_side=3840, sr="nomos8k_sc_x4", hires_swap=True, grain=2.2):
    """base-res result -> x4 SR -> identity re-imposed at hi-res -> GPEN-1024 face detail -> grain."""
    up = fu.upscale(img, sr, tile=128, overlap=12)
    h, w = up.shape[:2]
    if max(h, w) > long_side:
        s = long_side / max(h, w)
        up = cv2.resize(up, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
    cands = [fu.restore(up, fu.main_face(up), "gpen_bfr_1024", blend=0.65)]
    if hires_swap:
        hs = fu.swap(up, fu.main_face(up), src, "hyperswap_1b_256", boost=1024, blur=0.4, relight=0.5)
        cands.append(fu.restore(hs, fu.main_face(hs), "gpen_bfr_1024", blend=0.65))
    up = max(cands, key=lambda im: fu.cos(C, fu.embed(im, fu.main_face(im)).nemb))
    # keep_overlays/clarity are opt-in: on 4K they created seams at beard/mask borders
    up = fu.even_skin(up, fu.main_face(up))
    up = fu.film_grain(up, grain, 1.0)
    return up, fu.cos(C, fu.embed(up, fu.main_face(up)).nemb)


def cmd_finish(a):
    """4K finish for images that already have the right face (LoRA renders): no identity swap needed."""
    os.makedirs(a.out, exist_ok=True)
    have_id = a.work and os.path.exists(f"{a.work}/identity_src.npy")
    src = np.load(f"{a.work}/identity_src.npy") if have_id else None
    C = np.load(f"{a.work}/identity_centroid.npy") if have_id else None
    for b in a.images:
        img = cv2.imread(b)
        if fu.main_face(img) is None:
            print("no face:", b)
            continue
        up = fu.upscale(img, "nomos8k_sc_x4", tile=128, overlap=12)
        h, w = up.shape[:2]
        if max(h, w) > a.long_side:
            s = a.long_side / max(h, w)
            up = cv2.resize(up, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
        if a.swap and have_id:
            up = fu.swap(up, fu.main_face(up), src, "hyperswap_1b_256", boost=1024, blur=a.swap_blur, relight=a.relight)
        up = fu.restore(up, fu.main_face(up), "gpen_bfr_1024", blend=a.gpen)
        up = fu.even_skin(up, fu.main_face(up))
        up = fu.film_grain(up, 2.2, 1.0)
        name = os.path.splitext(os.path.basename(b))[0]
        cv2.imwrite(f"{a.out}/{name}_4k.jpg", up, [cv2.IMWRITE_JPEG_QUALITY, 95])
        msg = f" sim {fu.cos(C, fu.embed(up, fu.main_face(up)).nemb):.3f}" if have_id else ""
        print(f"{name}: {up.shape[1]}x{up.shape[0]}{msg}", flush=True)


def cmd_compose(a):
    src = np.load(f"{a.work}/identity_src.npy")
    C = np.load(f"{a.work}/identity_centroid.npy")
    os.makedirs(f"{a.work}/final", exist_ok=True)
    for b in a.bases:
        base = cv2.imread(b)
        if fu.main_face(base) is None:
            print("no face:", b)
            continue
        best = max((finalize(base, src, C, ch) + (ch,) for ch in SWAP_CHAINS), key=lambda r: r[1])
        name = os.path.splitext(os.path.basename(b))[0]
        cv2.imwrite(f"{a.work}/final/BEST_{name}.png", best[0])
        print(f"{name}: {best[1]:.3f} via {best[2]}", flush=True)
        if a.k4:
            img4, s4 = finish4k(best[0], base, src, C)
            cv2.imwrite(f"{a.work}/final/4K_{name}.jpg", img4, [cv2.IMWRITE_JPEG_QUALITY, 95])
            print(f"{name}: 4K {img4.shape[1]}x{img4.shape[0]} sim {s4:.3f}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("scan")
    s.add_argument("--media", required=True)
    s.add_argument("--anchor", action="append", required=True)
    s.add_argument("--work", required=True)
    s.add_argument("--min-sim", type=float, default=0.42)
    s.add_argument("--fps", type=float, default=3)
    p = sp.add_parser("pick")
    p.add_argument("--work", required=True)
    p.add_argument("-n", type=int, default=24)
    c = sp.add_parser("compose")
    c.add_argument("--work", required=True)
    c.add_argument("--k4", action="store_true", help="also produce 4K finish")
    c.add_argument("bases", nargs="+")
    f = sp.add_parser("finish")
    f.add_argument("images", nargs="+")
    f.add_argument("--out", default="final4k")
    f.add_argument("--work", help="dir with identity_*.npy (optional: scoring / --swap)")
    f.add_argument("--swap", action="store_true", help="light hi-res identity pass (only if LoRA likeness is weak)")
    f.add_argument("--swap-blur", type=float, default=0.4, help="swap mask edge softness; 0.8 hides the face/ear seam")
    f.add_argument("--relight", type=float, default=0.5, help="move scene lighting onto the swapped face")
    f.add_argument("--gpen", type=float, default=0.5)
    f.add_argument("--long-side", type=int, default=3840)
    a = ap.parse_args()
    {"scan": cmd_scan, "pick": cmd_pick, "compose": cmd_compose, "finish": cmd_finish}[a.cmd](a)


if __name__ == "__main__":
    main()
