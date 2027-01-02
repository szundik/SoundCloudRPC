"""Fetch the highest useful SoundCloud artwork variant available."""

from io import BytesIO
import re
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

import requests
from PIL import Image


_SIZE_SUFFIX = re.compile(
    r"-(?:original|t\d+x\d+|large|crop|badge|small|mini)(?=\.[^./]+$)",
    re.IGNORECASE,
)
MAX_COVER_BYTES = 12 * 1024 * 1024
MAX_COVER_PIXELS = 16_000_000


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
    deadline = monotonic() + max(0.0, float(timeout))

    for candidate in artwork_url_candidates(url):
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            # Share the budget between connection and read timeouts instead
            # of granting a full timeout to every candidate size.
            request_timeout = max(0.001, min(4.0, remaining / 2))
            response = requests.get(candidate, headers=headers, timeout=request_timeout, stream=True)
            try:
                if response.status_code != 200:
                    continue
                content = BytesIO()
                for chunk in response.iter_content(chunk_size=65536):
                    if monotonic() >= deadline or content.tell() + len(chunk) > MAX_COVER_BYTES:
                        raise ValueError("Artwork download exceeded its limit")
                    content.write(chunk)
            finally:
                response.close()
            content.seek(0)
            with Image.open(content) as source:
                area = source.width * source.height
                if area <= 0 or area > MAX_COVER_PIXELS:
                    continue
                source.load()
                if area > best_area:
                    best_image = source.convert("RGB").copy()
                    best_area = area
            if best_area >= 500 * 500:
                break
        except Exception:
            continue

    return best_image
