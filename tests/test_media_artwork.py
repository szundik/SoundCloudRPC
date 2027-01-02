"""Artwork downloads must not change earlier songs' cover files."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import media


class CoverIsolationTests(unittest.TestCase):
    def test_new_cover_does_not_replace_previous_song_cover(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(media, "CACHE_DIR", Path(folder)), \
             patch.object(media, "_last_cover_url", None), \
             patch.object(media, "_last_cover_path", None), \
             patch.object(media, "_last_cover_attempt", 0.0), \
             patch.object(media, "fetch_best_cover", side_effect=[
                 Image.new("RGB", (16, 16), "red"), Image.new("RGB", (16, 16), "blue")
             ]):
            first = media._download_cover("https://example.test/first.jpg")
            second = media._download_cover("https://example.test/second.jpg")
            self.assertNotEqual(first, second)
            with Image.open(first) as image:
                red, _, blue = image.getpixel((8, 8))
                self.assertGreater(red, blue)
            with Image.open(second) as image:
                red, _, blue = image.getpixel((8, 8))
                self.assertGreater(blue, red)

    def test_failed_write_does_not_replace_existing_cover(self):
        class BadImage:
            def save(self, stream, **_kwargs):
                stream.write(b"partial")
                raise OSError("simulated failure")

        with tempfile.TemporaryDirectory() as folder, \
             patch.object(media, "CACHE_DIR", Path(folder)), \
             patch.object(media, "_last_cover_url", None), \
             patch.object(media, "_last_cover_path", None), \
             patch.object(media, "_last_cover_attempt", 0.0), \
             patch.object(media, "fetch_best_cover", side_effect=[Image.new("RGB", (8, 8), "red"), BadImage()]):
            url = "https://example.test/cover.jpg"
            first = media._download_cover(url)
            original = first.read_bytes()
            media._last_cover_url = None  # Force a refresh of the same URL.
            self.assertIsNone(media._download_cover(url))
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])
