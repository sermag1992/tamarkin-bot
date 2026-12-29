import io
import os
import unittest
from unittest.mock import patch
from pathlib import Path

from PIL import Image

from watermark import apply_watermark, ASSET


class WatermarkTests(unittest.TestCase):
    def make_photo(self, size, fmt="PNG"):
        f = io.BytesIO()
        Image.new("RGB", size, (230, 230, 230)).save(f, format=fmt)
        return f.getvalue()

    def test_asset_is_transparent(self):
        with Image.open(ASSET) as asset:
            self.assertEqual(asset.mode, "RGBA")
            self.assertEqual(asset.getchannel("A").getextrema(), (0, 255))

    def test_formats_and_aspect_ratios(self):
        for size, fmt in [((1200, 800), "JPEG"), ((800, 1200), "PNG"), ((600, 600), "WEBP")]:
            with self.subTest(size=size, fmt=fmt):
                data = self.make_photo(size, fmt)
                with Image.open(io.BytesIO(apply_watermark(data))) as image:
                    self.assertEqual(image.size, size)
                    self.assertEqual(image.format, "JPEG")
                    self.assertTrue(all(v > 215 for v in image.getpixel((0, 0))))
                    region = image.crop((int(size[0] * .6), int(size[1] * .8), size[0], size[1]))
                    self.assertLess(min(region.convert("L").getextrema()), 100)

    def test_disabled_missing_invalid(self):
        data = self.make_photo((600, 600))
        with patch.dict(os.environ, {"WATERMARK_ENABLED": "0"}):
            self.assertEqual(apply_watermark(data), data)
        self.assertEqual(apply_watermark(data, Path("does-not-exist.png")), data)
        self.assertEqual(apply_watermark(b"not an image"), b"not an image")


if __name__ == "__main__":
    unittest.main()
