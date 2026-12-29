"""Brand approved news photos without changing their aspect ratio."""
import io
import logging
import os
from pathlib import Path

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)
ASSET = Path(__file__).resolve().parent / "assets" / "watermark.png"


def apply_watermark(image_bytes: bytes, asset: Path = ASSET) -> bytes:
    """Return a JPEG with a compact badge; preserve original bytes on failure."""
    if os.getenv("WATERMARK_ENABLED", "1").strip().lower() in {"0", "false", "no", "off"}:
        return image_bytes
    try:
        with Image.open(io.BytesIO(image_bytes)) as source, Image.open(asset) as overlay:
            base = ImageOps.exif_transpose(source).convert("RGBA")
            badge = overlay.convert("RGBA")
            # Ignore faint stray alpha pixels around the badge; retain the design itself.
            bounds = badge.getchannel("A").point(lambda x: 255 if x >= 32 else 0).getbbox()
            if not bounds:
                raise ValueError("Empty watermark")
            badge = badge.crop(bounds)
            width, height = base.size
            margin = max(1, round(min(width, height) * 0.02))
            max_width = min(round(width * 0.38), width - 2 * margin)
            max_height = min(round(height * 0.18), height - 2 * margin)
            if min(max_width, max_height) < 12:
                return image_bytes
            scale = min(max_width / badge.width, max_height / badge.height)
            badge = badge.resize(
                (max(1, round(badge.width * scale)), max(1, round(badge.height * scale))),
                Image.Resampling.LANCZOS,
            )
            base.alpha_composite(badge, (width - badge.width - margin, height - badge.height - margin))
            # JPEG does not support alpha. Composite transparent source pixels on white.
            background = Image.new("RGBA", base.size, "white")
            background.alpha_composite(base)
            result = io.BytesIO()
            background.convert("RGB").save(result, format="JPEG", quality=92, optimize=True)
            return result.getvalue()
    except Exception as exc:
        logger.warning("Watermark skipped: %s", exc)
        return image_bytes
