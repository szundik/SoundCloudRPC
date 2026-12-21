"""Fetch the highest useful SoundCloud artwork variant available."""

from io import BytesIO
import re
from urllib.parse import urlsplit, urlunsplit

import requests
from PIL import Image


_SIZE_SUFFIX = re.compile(
    r"-(?:original|t\d+x\d+|large|crop|badge|small|mini)(?=\.[^./]+$)",
    re.IGNORECASE,
)


def artwork_url_candidates(url):
    parts = urlsplit(str(url or "").strip())
    match = _SIZE_SUFFIX.search(parts.path)
    if not parts.scheme or not parts.netloc or match is None:
        return [url] if url else []

    prefix = parts.path[:match.start()]
    suffix = parts.path[match.end():]
    current_variant = parts.path[match.start() + 1:match.end()]
    variants = ("original", "t500x500", "t300x300", "crop", current_variant)
    candidates = []
    for variant in variants:
        if not variant:
            continue
        path = f"{prefix}-{variant}{suffix}"
        candidate = urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))
        if candidate not in candidates:
            candidates.append(candidate)
    original = urlunsplit(parts)
    if original not in candidates:
        candidates.append(original)
    return candidates


def fetch_best_cover(url, timeout=8):
    best_image = None
    best_area = 0
    headers = {"User-Agent": "SoundCloudRPC/1.0.5"}

    for candidate in artwork_url_candidates(url):
        try:
            response = requests.get(candidate, headers=headers, timeout=timeout)
            if response.status_code != 200:
                continue
            with Image.open(BytesIO(response.content)) as source:
                source.load()
                area = source.width * source.height
                if area > best_area:
                    best_image = source.convert("RGB").copy()
                    best_area = area
            if best_area >= 500 * 500:
                break
        except Exception:
            continue

    return best_image
