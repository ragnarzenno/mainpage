#!/usr/bin/env python3
"""Viking portrait generator: face reference(s) + style reference -> FLUX.2 [klein] on Cloudflare Workers AI.

Env:
  CF_ACCOUNT_ID   Cloudflare account id
  CF_API_TOKEN    API token with Workers AI permission

Examples:
  viking_portrait.py --face refs/face1.jpg --face refs/face2.jpg --scene jarl
  viking_portrait.py --face refs/face1.jpg --scene raid --model 4b --count 4
  viking_portrait.py --face refs/face1.jpg --prompt "custom prompt" --no-style
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
MODELS = {
    "9b": "@cf/black-forest-labs/flux-2-klein-9b",  # best quality, ~7 free 1MP images/day
    "4b": "@cf/black-forest-labs/flux-2-klein-4b",  # drafts, Apache 2.0
}
MAX_REFS = 4          # API accepts input_image_0..input_image_3
REF_MAX_SIDE = 511    # klein-9b: every input image must be < 512x512
DEFAULT_STYLE = next((p for p in (HERE / "style_ref.jpg", HERE.parent.parent / "me.jpg") if p.exists()),
                     HERE / "style_ref.jpg")


def load_scenes() -> dict:
    return json.loads((HERE / "scenes.json").read_text(encoding="utf-8"))


def prep_ref(path: Path) -> bytes:
    """EXIF-rotate, convert to RGB, fit into REF_MAX_SIDE, encode JPEG."""
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    im.thumbnail((REF_MAX_SIDE, REF_MAX_SIDE), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=95)
    return buf.getvalue()


def build_prompt(scene: dict, n_faces: int, has_style: bool) -> str:
    face_idx = ", ".join(f"image {i + 1}" for i in range(n_faces))
    parts = [
        f"Use the face of the man in {face_idx} exactly as it is: same age, same face shape, same skin "
        "without added wrinkles, same eyes, same nose, same beard color, same hairline. Do not age him, "
        "no frown, no scowl. Calm, cold, intense direct gaze, mouth closed. Dress him as follows:",
        scene["prompt"],
    ]
    if has_style:
        parts.append(
            f"Match the painterly cinematic style, color grading and costume detail of image {n_faces + 1}, "
            f"but do NOT copy the face from image {n_faces + 1}."
        )
    parts.append(
        "Hyperdetailed, dramatic low-key lighting, sharp focus on the eyes, film grain, "
        "epic dark Norse atmosphere, masterpiece."
    )
    return " ".join(parts)


def multipart(fields: dict[str, str], files: dict[str, bytes]) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    out = io.BytesIO()
    for k, v in fields.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    for k, data in files.items():
        out.write(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{k}.jpg\"\r\n"
            "Content-Type: image/jpeg\r\n\r\n".encode()
        )
        out.write(data + b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


def extract_image(ctype: str, body: bytes) -> bytes:
    """Workers AI may answer raw image bytes or JSON {result:{image:<b64>}}; handle both."""
    if ctype.startswith("image/"):
        return body
    data = json.loads(body)
    if not data.get("success", True):
        raise RuntimeError(f"API error: {data.get('errors')}")
    res = data.get("result", data)
    b64 = res.get("image") if isinstance(res, dict) else None
    if not b64:
        raise RuntimeError(f"No image in response: {str(data)[:500]}")
    return base64.b64decode(b64)


def run(account: str, token: str, model: str, fields: dict, files: dict, base_url: str, retries: int = 3) -> bytes:
    url = f"{base_url}/client/v4/accounts/{account}/ai/run/{model}"
    body, ctype = multipart(fields, files)
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": ctype},
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return extract_image(r.headers.get("Content-Type", ""), r.read())
        except urllib.error.HTTPError as e:
            msg = e.read()[:800].decode(errors="replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(5 * attempt)
                continue
            raise RuntimeError(f"HTTP {e.code}: {msg}") from None
    raise RuntimeError("unreachable")


def main() -> int:
    scenes = load_scenes()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--face", action="append", required=True, type=Path, help="face reference photo (repeatable)")
    ap.add_argument("--style", type=Path, default=DEFAULT_STYLE, help="style reference image")
    ap.add_argument("--no-style", action="store_true", help="do not send a style reference")
    ap.add_argument("--scene", choices=sorted(scenes), default="jarl")
    ap.add_argument("--prompt", help="override scene prompt entirely")
    ap.add_argument("--model", choices=MODELS, default="9b")
    ap.add_argument("--width", type=int, default=1024)
    ap.add_argument("--height", type=int, default=1280)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--count", type=int, default=1)
    ap.add_argument("--out", type=Path, default=HERE / "out")
    ap.add_argument("--dry-run", action="store_true", help="print prompt and request shape, no API call")
    ap.add_argument("--base-url", default=os.environ.get("CF_API_BASE", "https://api.cloudflare.com"))
    a = ap.parse_args()

    use_style = not a.no_style and a.style and a.style.exists()
    n_faces = min(len(a.face), MAX_REFS - (1 if use_style else 0))
    if n_faces < len(a.face):
        print(f"warn: using first {n_faces} face refs (API max {MAX_REFS} images)", file=sys.stderr)
    files = {f"input_image_{i}": prep_ref(p) for i, p in enumerate(a.face[:n_faces])}
    if use_style:
        files[f"input_image_{n_faces}"] = prep_ref(a.style)

    prompt = a.prompt or build_prompt(scenes[a.scene], n_faces, use_style)
    if a.dry_run:
        print(json.dumps({"model": MODELS[a.model], "prompt": prompt, "width": a.width, "height": a.height,
                          "images": {k: len(v) for k, v in files.items()}}, ensure_ascii=False, indent=2))
        return 0

    account, token = os.environ.get("CF_ACCOUNT_ID"), os.environ.get("CF_API_TOKEN")
    if not account or not token:
        print("CF_ACCOUNT_ID and CF_API_TOKEN must be set", file=sys.stderr)
        return 2

    a.out.mkdir(parents=True, exist_ok=True)
    for i in range(a.count):
        seed = a.seed + i if a.seed is not None else random.randint(0, 2**31 - 1)
        fields = {"prompt": prompt, "width": str(a.width), "height": str(a.height), "seed": str(seed)}
        img = run(account, token, MODELS[a.model], fields, files, a.base_url)
        name = f"{datetime.now():%Y%m%d-%H%M%S}_{a.scene}_{a.model}_s{seed}.png"
        path = a.out / name
        Image.open(io.BytesIO(img)).save(path)
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
