"""Artwork fallback should not spend a full timeout on every candidate."""

from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import artwork


def image_bytes(size):
    buffer = BytesIO()
    Image.new("RGB", size, "orange").save(buffer, format="PNG")
    return buffer.getvalue()


class ArtworkBudgetTests(unittest.TestCase):
    def test_budget_stops_additional_variants_and_keeps_best_result(self):
        clock = [0.0]
        response = Mock(status_code=200, content=image_bytes((30, 40)))
        response.iter_content.return_value = [response.content]
        timeouts = []

        def fetch(_url, **kwargs):
            timeouts.append(kwargs["timeout"])
            clock[0] += 2.0
            return response

        with patch.object(artwork, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(artwork.requests, "get", side_effect=fetch) as get:
            image = artwork.fetch_best_cover("https://example.test/cover-large.jpg", timeout=3)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(image.size, (30, 40))
        self.assertLess(timeouts[1], timeouts[0])

    def test_large_success_stops_without_other_requests(self):
        response = Mock(status_code=200, content=image_bytes((500, 500)))
        response.iter_content.return_value = [response.content]
        with patch.object(artwork.requests, "get", return_value=response) as get:
            image = artwork.fetch_best_cover("https://example.test/cover-large.jpg", timeout=5)
        self.assertEqual(image.size, (500, 500))
        self.assertEqual(get.call_count, 1)

    def test_oversized_download_falls_back_and_closes_response(self):
        oversized = Mock(status_code=200)
        oversized.iter_content.return_value = [b"x" * 101]
        small = Mock(status_code=200)
        small.iter_content.return_value = [image_bytes((8, 8))]
        with patch.object(artwork, "MAX_COVER_BYTES", 100), \
             patch.object(artwork.requests, "get", side_effect=[oversized, small, small, small, small]):
            image = artwork.fetch_best_cover("https://example.test/cover-large.jpg", timeout=5)
        self.assertEqual(image.size, (8, 8))
        oversized.close.assert_called_once()
        self.assertGreaterEqual(small.close.call_count, 1)

    def test_oversized_dimensions_fall_back_before_decoding(self):
        oversized = Mock(status_code=200)
        oversized.iter_content.return_value = [image_bytes((11, 11))]
        small = Mock(status_code=200)
        small.iter_content.return_value = [image_bytes((8, 8))]
        with patch.object(artwork, "MAX_COVER_PIXELS", 100), \
             patch.object(artwork.requests, "get", side_effect=[oversized, small, small, small, small]):
            image = artwork.fetch_best_cover("https://example.test/cover-large.jpg", timeout=5)
        self.assertEqual(image.size, (8, 8))
        oversized.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
