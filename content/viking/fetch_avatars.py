#!/usr/bin/env python3
"""Download public profile photos (og:image) to use as face references.

  fetch_avatars.py --tg ragnarzenno --vk <id_or_handle> --ig <handle> [--out refs]

Works only for public profiles. Instagram almost always answers datacenter IPs with a
login wall; VK hides avatars of closed profiles. Whatever cannot be fetched is reported,
not invented. Avatars are small (Telegram ~320-640px), so 1-2 extra frontal photos
dropped into refs/ by hand will improve likeness noticeably.
"""
from __future__ import annotations

import argparse
import html
import re
import sys
import urllib.request
from io import BytesIO
from pathlib import Path

from PIL import Image

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
SOURCES = {
    "tg": "https://t.me/{}",
    "vk": "https://vk.com/{}",
    "ig": "https://www.instagram.com/{}/",
}
OG_RE = re.compile(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', re.I)
TG_RE = re.compile(r'<img[^>]+class="tgme_page_photo_image"[^>]+src="([^"]+)"', re.I)


def get(url: str) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(), r.headers.get("Content-Type", "")


def find_image(src: str, page: str) -> str | None:
    m = (TG_RE.search(page) if src == "tg" else None) or OG_RE.search(page)
    if not m:
        return None
    url = html.unescape(m.group(1))
    # VK/IG put a site logo into og:image when the profile is closed or behind login
    if any(s in url for s in ("vk.com/images/", "static.cdninstagram.com/rsrc", "/rsrc.php")):
        return None
    return url


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for k in SOURCES:
        ap.add_argument(f"--{k}", help=f"{k} handle")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "refs")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)

    ok = 0
    for src, tmpl in SOURCES.items():
        handle = getattr(a, src)
        if not handle:
            continue
        page_url = tmpl.format(handle)
        try:
            page, _ = get(page_url)
            img_url = find_image(src, page.decode("utf-8", errors="replace"))
            if not img_url:
                print(f"[{src}] no public photo on {page_url} (closed profile / login wall)")
                continue
            data, ctype = get(img_url)
            im = Image.open(BytesIO(data)).convert("RGB")
            path = a.out / f"{src}_{handle}.jpg"
            im.save(path, "JPEG", quality=95)
            ok += 1
            warn = "  <-- small, add a better photo" if min(im.size) < 400 else ""
            print(f"[{src}] {path} {im.size[0]}x{im.size[1]}{warn}")
        except Exception as e:  # report and continue with the next source
            print(f"[{src}] failed: {type(e).__name__}: {e}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
