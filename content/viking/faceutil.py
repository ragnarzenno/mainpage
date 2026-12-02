"""Local face pipeline on ONNX (CPU): detect -> identify -> swap -> restore.

Models (FaceFusion builds from huggingface.co/facefusion/models-3.x), dir from $FACE_MODELS:
  yunet_2023_mar.onnx      face detector + 5 landmarks
  arcface_w600k_r50.onnx   identity embedding (512-d) — selection and likeness scoring
  hyperswap_1{a,b,c}_256   face swap 256px (+ own face mask)
  inswapper_128.onnx       face swap 128px (fallback)
  gfpgan_1.4 / gpen_bfr_512 / codeformer   face restoration 512px
  bisenet_resnet_34.onnx   face parsing for region masks
"""
from __future__ import annotations

import functools
import os
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

MODELS = Path(os.environ.get("FACE_MODELS", Path(__file__).resolve().parent / "models"))

# 5-point templates (left eye, right eye, nose, mouth left, mouth right), normalized to crop size
T_ARC112 = np.array([[0.34191607, 0.46157411], [0.65653393, 0.45983393], [0.50022500, 0.64050536],
                     [0.37097589, 0.82469196], [0.63151696, 0.82325089]], np.float32)
T_ARC128 = np.array([[0.36167656, 0.40387734], [0.63696719, 0.40235469], [0.50019687, 0.56044219],
                     [0.38710391, 0.72160547], [0.61507734, 0.72034453]], np.float32)
T_FFHQ512 = np.array([[0.37691676, 0.46864664], [0.62285697, 0.46912813], [0.50123859, 0.61331904],
                      [0.39308822, 0.72541100], [0.61150205, 0.72490465]], np.float32)

# bisenet classes: 1 skin, 2/3 brows, 4/5 eyes, 6 glasses, 7/8 ears, 10 nose, 11 mouth, 12/13 lips, 17 hair
FACE_REGIONS = (1, 2, 3, 4, 5, 10, 11, 12, 13)


@functools.lru_cache(None)
def sess(name: str) -> ort.InferenceSession:
    so = ort.SessionOptions()
    so.log_severity_level = 3
    so.intra_op_num_threads = int(os.environ.get("FACE_THREADS", os.cpu_count() or 4))
    return ort.InferenceSession(str(MODELS / name), so, providers=["CPUExecutionProvider"])


@dataclass
class Face:
    box: np.ndarray          # x, y, w, h
    kps: np.ndarray          # 5x2
    score: float
    emb: np.ndarray | None = None    # raw arcface embedding
    nemb: np.ndarray | None = None   # L2-normalized
    meta: dict = field(default_factory=dict)


# ---------------- detection ----------------
def detect(img: np.ndarray, thr: float = 0.6) -> list[Face]:
    h, w = img.shape[:2]
    s = 640.0 / max(h, w)
    canvas = np.zeros((640, 640, 3), np.uint8)
    canvas[: round(h * s), : round(w * s)] = cv2.resize(img, (round(w * s), round(h * s)))
    x = canvas.astype(np.float32).transpose(2, 0, 1)[None]  # BGR 0..255
    out = sess("yunet_2023_mar.onnx").run(None, {"input": x})
    boxes, kpss, scores = [], [], []
    for i, st in enumerate((8, 16, 32)):
        cls, obj, bb, kp = out[i][0, :, 0], out[i + 3][0, :, 0], out[i + 6][0], out[i + 9][0]
        sc = np.sqrt(np.clip(cls * obj, 0, 1))
        keep = np.where(sc >= thr)[0]
        if not len(keep):
            continue
        n = 640 // st
        gy, gx = np.divmod(np.arange(n * n), n)
        ax, ay = gx[keep] * st, gy[keep] * st
        cx, cy = bb[keep, 0] * st + ax, bb[keep, 1] * st + ay
        w, h = np.exp(bb[keep, 2]) * st, np.exp(bb[keep, 3]) * st
        boxes.append(np.stack([cx - w / 2, cy - h / 2, w, h], 1))
        k = kp[keep].reshape(-1, 5, 2) * st + np.stack([ax, ay], 1)[:, None, :]
        kpss.append(k)
        scores.append(sc[keep])
    if not boxes:
        return []
    boxes, kpss, scores = np.concatenate(boxes), np.concatenate(kpss), np.concatenate(scores)
    idx = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), thr, 0.3)
    return [Face(box=boxes[i] / s, kps=kpss[i] / s, score=float(scores[i])) for i in np.array(idx).reshape(-1)]


# ---------------- geometry ----------------
def affine(kps: np.ndarray, template: np.ndarray, size: int) -> np.ndarray:
    m, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), template * size, method=cv2.RANSAC,
                                       ransacReprojThreshold=100)
    return m


def warp(img, kps, template, size):
    m = affine(kps, template, size)
    crop = cv2.warpAffine(img, m, (size, size), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_AREA)
    return crop, m


def paste(img, crop, m, mask):
    h, w = img.shape[:2]
    inv = cv2.invertAffineTransform(m)
    back = cv2.warpAffine(crop, inv, (w, h), borderMode=cv2.BORDER_REPLICATE)
    a = cv2.warpAffine(mask.astype(np.float32), inv, (w, h)).clip(0, 1)[..., None]
    return (img.astype(np.float32) * (1 - a) + back.astype(np.float32) * a).clip(0, 255).astype(np.uint8)


def box_mask(size: int, blur: float = 0.3, pad=(0, 0, 0, 0)) -> np.ndarray:
    amount = int(size * 0.5 * blur)
    area = max(amount // 2, 1)
    m = np.ones((size, size), np.float32)
    t, r, b, l = (max(area, int(size * p / 100)) for p in pad)
    m[:t, :] = 0
    m[-b:, :] = 0
    m[:, :l] = 0
    m[:, -r:] = 0
    if amount > 0:
        m = cv2.GaussianBlur(m, (0, 0), amount * 0.25)
    return m


def region_mask(crop: np.ndarray, regions=FACE_REGIONS) -> np.ndarray:
    x = cv2.resize(crop, (512, 512))[:, :, ::-1].astype(np.float32) / 255
    x = (x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]
    out = sess("bisenet_resnet_34.onnx").run(None, {"input": x.transpose(2, 0, 1)[None].astype(np.float32)})[0][0]
    lab = out.argmax(0)
    m = np.isin(lab, regions).astype(np.float32)
    m = cv2.resize(m, crop.shape[1::-1])
    m = cv2.GaussianBlur(m.clip(0, 1), (0, 0), 5)
    return m.clip(0.5, 1) * 2 - 1  # sharpen edge a bit, keep soft transition


# ---------------- identity ----------------
def embed(img, face: Face) -> Face:
    crop, _ = warp(img, face.kps, T_ARC112, 112)
    x = (crop.astype(np.float32) / 127.5 - 1)[:, :, ::-1].transpose(2, 0, 1)[None]
    e = sess("arcface_w600k_r50.onnx").run(None, {"input": np.ascontiguousarray(x)})[0][0]
    face.emb, face.nemb = e, e / np.linalg.norm(e)
    return face


def cos(a, b) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def quality(img, face: Face) -> dict:
    """size (inter-ocular px), sharpness, frontal-ness (0..1), eyes level."""
    le, re, nose, ml, mr = face.kps
    iod = float(np.linalg.norm(re - le))
    crop, _ = warp(img, face.kps, T_ARC112, 112)
    sharp = float(cv2.Laplacian(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
    mid = (le + re) / 2
    yaw = abs(float(np.dot(nose - mid, (re - le) / (iod + 1e-6)))) / (iod + 1e-6)  # 0 = frontal
    roll = abs(np.degrees(np.arctan2(re[1] - le[1], re[0] - le[0])))
    return {"iod": iod, "sharp": sharp, "yaw": yaw, "roll": float(roll)}


# ---------------- swap ----------------
@functools.lru_cache(None)
def _emap():
    import onnx
    from onnx import numpy_helper
    return numpy_helper.to_array(onnx.load(str(MODELS / "inswapper_128.onnx")).graph.initializer[-1])


def _implode(crop, size, k):
    """pixel boost: split a (size*k)^2 crop into k*k interleaved size^2 tiles."""
    return crop.reshape(size, k, size, k, -1).transpose(1, 3, 0, 2, 4).reshape(k * k, size, size, -1)


def _explode(tiles, size, k):
    return tiles.reshape(k, k, size, size, -1).transpose(2, 0, 3, 1, 4).reshape(size * k, size * k, -1)


def color_match(res, ref, weight_mask, strength=(0.6, 1.0, 1.0)):
    """Match LAB mean/std of the swapped face to the target crop (lighting/grade of the base image)."""
    a = cv2.cvtColor(res.astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
    b = cv2.cvtColor(ref.astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
    w = weight_mask[..., None] / (weight_mask.sum() + 1e-6)
    for c, s in enumerate(strength):
        ma, mb = (a[..., c:c + 1] * w).sum(), (b[..., c:c + 1] * w).sum()
        sa = np.sqrt(((a[..., c:c + 1] - ma) ** 2 * w).sum()) + 1e-6
        sb = np.sqrt(((b[..., c:c + 1] - mb) ** 2 * w).sum())
        tgt = (a[..., c] - ma) * (sb / sa) + mb
        a[..., c] = a[..., c] * (1 - s) + tgt * s
    return cv2.cvtColor(a.clip(0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)


def transfer_shading(res, ref, alpha=0.6, sigma=24.0):
    """Move low-frequency lighting (key/fill/shadow shape) of the target onto the swapped face."""
    a = cv2.cvtColor(res.clip(0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
    b = cv2.cvtColor(ref.clip(0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
    la, lb = cv2.GaussianBlur(a[..., 0], (0, 0), sigma), cv2.GaussianBlur(b[..., 0], (0, 0), sigma)
    a[..., 0] = (a[..., 0] + alpha * (lb - la)).clip(0, 255)
    return cv2.cvtColor(a.astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)


def _swap_tile(tile_bgr, model, src_emb):
    """tile_bgr float 0..255 -> (result bgr 0..255, mask or None)."""
    if model.startswith("hyperswap"):
        x = ((tile_bgr[:, :, ::-1] / 255) - 0.5) / 0.5
        src = (src_emb / np.linalg.norm(src_emb))[None].astype(np.float32)
        out, omask = sess(model + ".onnx").run(None, {"source": src, "target": x.transpose(2, 0, 1)[None].astype(np.float32)})
        return (out[0].transpose(1, 2, 0) * 0.5 + 0.5).clip(0, 1)[:, :, ::-1] * 255, omask[0, 0].clip(0, 1)
    x = tile_bgr[:, :, ::-1] / 255
    src = (np.dot(src_emb[None], _emap()) / np.linalg.norm(src_emb)).astype(np.float32)
    out = sess("inswapper_128.onnx").run(None, {"target": x.transpose(2, 0, 1)[None].astype(np.float32), "source": src})[0]
    return out[0].transpose(1, 2, 0).clip(0, 1)[:, :, ::-1] * 255, None


def swap(img, target: Face, src_emb: np.ndarray, model="hyperswap_1b_256", use_region=True,
         blur=0.3, pad=(0, 0, 0, 0), boost: int = 512, relight: float = 0.0) -> np.ndarray:
    """src_emb: raw (unnormalized) mean arcface embedding of the identity.
    boost: working resolution (multiple of model size) — FaceFusion-style pixel boost."""
    size = 256 if model.startswith("hyperswap") else 128
    boost = max(boost, size)
    k = boost // size
    crop, m = warp(img, target.kps, T_ARC128, boost)
    tiles = _implode(crop.astype(np.float32), size, k)
    outs, masks = zip(*[_swap_tile(t, model, src_emb) for t in tiles])
    res = _explode(np.stack(outs), size, k)
    res = color_match(res.clip(0, 255), crop.astype(np.float32), box_mask(boost, 0.6, (10, 10, 25, 10)))
    mask = box_mask(boost, blur, pad)
    if masks[0] is not None:
        mask = np.minimum(mask, _explode(np.stack(masks)[..., None], size, k)[..., 0])
    if relight:
        res = transfer_shading(res, crop.astype(np.float32), relight, sigma=boost / 8)  # broad light only
    if use_region:  # parse BOTH: occluders on the target (circlets, hands, hair) stay untouched
        rm = np.minimum(region_mask(crop), region_mask(res.clip(0, 255).astype(np.uint8)))
        # upper-lip zone always comes from the swap: the target's moustache (parsed as hair) must not
        # survive under the new nose, otherwise it shows as a dark blob below the nostril
        lip = np.zeros((boost, boost), np.float32)
        cv2.ellipse(lip, (int(0.5 * boost), int(0.645 * boost)), (int(0.15 * boost), int(0.07 * boost)), 0, 0, 360, 1.0, -1)
        lip = cv2.GaussianBlur(lip, (0, 0), boost / 40)
        mask = np.minimum(mask, np.maximum(rm, lip))
    return paste(img, res.clip(0, 255).astype(np.uint8), m, mask)


# ---------------- restore ----------------
def restore(img, face: Face, model="gfpgan_1.4", blend=0.8, weight=0.7, regions=FACE_REGIONS) -> np.ndarray:
    size = sess(model + ".onnx").get_inputs()[0].shape[2]
    size = size if isinstance(size, int) else 512
    crop, m = warp(img, face.kps, T_FFHQ512, size)
    x = ((crop[:, :, ::-1].astype(np.float32) / 255) - 0.5) / 0.5
    feeds = {"input": x.transpose(2, 0, 1)[None]}
    if model == "codeformer":
        feeds["weight"] = np.array(weight, dtype=np.float64)
    out = sess(model + ".onnx").run(None, feeds)[0][0]
    res = ((out.clip(-1, 1) + 1) / 2).transpose(1, 2, 0)[:, :, ::-1] * 255
    res = cv2.addWeighted(crop.astype(np.float32), 1 - blend, res.astype(np.float32), blend, 0)
    mask = box_mask(size, 0.3)
    if regions:  # restrict to face parts: never repaint circlets, helmets, ears, jewellery
        rm = region_mask(crop, regions)
        k = max(size // 128, 1) * 2 + 1
        rm = cv2.GaussianBlur(cv2.erode(rm, np.ones((k, k), np.uint8)), (0, 0), size / 128)
        mask = np.minimum(mask, rm)
    return paste(img, res.clip(0, 255).astype(np.uint8), m, mask)


def keep_overlays(result, base, face: Face, drop=22, max_chroma=22, size=512) -> np.ndarray:
    """Bring back dark low-chroma marks of the base (war paint, ash, tattoos) on skin only."""
    crop_r, m = warp(result, face.kps, T_FFHQ512, size)
    crop_b, _ = warp(base, face.kps, T_FFHQ512, size)
    lr = cv2.cvtColor(crop_r, cv2.COLOR_BGR2LAB).astype(np.float32)
    lb = cv2.cvtColor(crop_b, cv2.COLOR_BGR2LAB).astype(np.float32)
    chroma = np.hypot(lb[..., 1] - 128, lb[..., 2] - 128)
    mark = ((lr[..., 0] - lb[..., 0]) > drop) & (chroma < max_chroma)
    skin = region_mask(crop_r, (1,)) > 0.5
    a = (mark & skin).astype(np.uint8)
    a = cv2.morphologyEx(a, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    a = cv2.GaussianBlur(a.astype(np.float32), (0, 0), 3)
    if a.max() < 0.1:
        return result
    return paste(result, crop_b, m, a.clip(0, 1))


def clarity(img, face: Face, amount=0.35, radius=6, size=512) -> np.ndarray:
    """Local contrast on the face (unsharp on L) to keep a hard, gritty look after restoration."""
    crop, m = warp(img, face.kps, T_FFHQ512, size)
    lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    blur = cv2.GaussianBlur(lab[..., 0], (0, 0), radius)
    lab[..., 0] = (lab[..., 0] + amount * (lab[..., 0] - blur)).clip(0, 255)
    out = cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2BGR)
    return paste(img, out, m, box_mask(size, 0.4))


def upscale(img, model="nomos8k_sc_x4", tile=256, overlap=24, scale=4) -> np.ndarray:
    """Tiled x4 super-resolution (FaceFusion frame-enhancer models), feathered tile blending."""
    s = sess(model + ".onnx")
    fixed = s.get_inputs()[0].shape[2]
    if isinstance(fixed, int):
        tile = fixed
    h, w = img.shape[:2]
    step = tile - 2 * overlap
    pad = cv2.copyMakeBorder(img, overlap, overlap + tile, overlap, overlap + tile, cv2.BORDER_REFLECT_101)
    out = np.zeros(((h + 2 * overlap + tile) * scale, (w + 2 * overlap + tile) * scale, 3), np.float32)
    wsum = np.zeros(out.shape[:2] + (1,), np.float32)
    ramp = np.minimum(np.arange(tile * scale) + 1, np.arange(tile * scale)[::-1] + 1).astype(np.float32)
    wt = np.minimum(np.minimum.outer(ramp, ramp), overlap * scale)[..., None] + 1e-3
    for y in range(0, h + overlap, step):
        for x in range(0, w + overlap, step):
            t = pad[y:y + tile, x:x + tile]
            inp = (t[:, :, ::-1].astype(np.float32) / 255).transpose(2, 0, 1)[None]
            o = s.run(None, {s.get_inputs()[0].name: inp})[0][0].transpose(1, 2, 0)[:, :, ::-1] * 255
            out[y * scale:(y + tile) * scale, x * scale:(x + tile) * scale] += o.clip(0, 255) * wt
            wsum[y * scale:(y + tile) * scale, x * scale:(x + tile) * scale] += wt
    out = out / np.maximum(wsum, 1e-6)
    o = overlap * scale
    return out[o:o + h * scale, o:o + w * scale].clip(0, 255).astype(np.uint8)


def film_grain(img, strength=3.0, size=1.0, seed=0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = rng.normal(0, 1, img.shape[:2]).astype(np.float32)
    if size > 0:
        n = cv2.GaussianBlur(n, (0, 0), size)
        n /= n.std() + 1e-6
    lum = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    amp = strength * (0.6 + 0.8 * lum * (1 - lum) * 4) / 1.4  # strongest in midtones
    return (img.astype(np.float32) + (n * amp)[..., None]).clip(0, 255).astype(np.uint8)


def main_face(img, thr=0.6) -> Face | None:
    faces = detect(img, thr)
    return max(faces, key=lambda f: f.box[2] * f.box[3]) if faces else None


def even_skin(img, face: Face, size=1024, strength=0.85) -> np.ndarray:
    """Pull washed-out/desaturated skin patches (glare, pale bands from the base) back to the face's skin tone."""
    crop, m = warp(img, face.kps, T_FFHQ512, size)
    lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    skin = region_mask(crop, (1,)) > 0.6
    if skin.sum() < 500:
        return img
    a0, b0, l0 = np.median(lab[..., 1][skin]), np.median(lab[..., 2][skin]), np.median(lab[..., 0][skin])
    chroma = np.hypot(lab[..., 1] - 128, lab[..., 2] - 128)
    c0 = np.hypot(a0 - 128, b0 - 128)
    deficit = np.clip((0.75 * c0 - chroma) / (0.75 * c0 + 1e-6), 0, 1) * skin
    w = cv2.GaussianBlur(deficit.astype(np.float32), (0, 0), size / 64) * strength
    # chroma back to median skin tone, luminance of the pale patch pulled slightly toward median
    lab[..., 1] += (a0 - lab[..., 1]) * w
    lab[..., 2] += (b0 - lab[..., 2]) * w
    lab[..., 0] += np.minimum(l0 - lab[..., 0], 0) * w * 0.5
    out = cv2.cvtColor(lab.clip(0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    return paste(img, out, m, box_mask(size, 0.3))
