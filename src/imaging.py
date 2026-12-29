"""Image validation and transformations shared by Lambda and the offline demo."""

import io

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

MAX_PIXELS = 16_000_000
MAX_SIDE = 16_384
THUMBNAIL_SIZE = (320, 320)
VARIANTS = ("full", "thumbnail")
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class InvalidImage(ValueError):
    """The object does not meet the supported image constraints."""


def open_source(data):
    try:
        image = Image.open(io.BytesIO(data), formats=("JPEG", "PNG"))
    except (UnidentifiedImageError, Image.DecompressionBombError) as error:
        raise InvalidImage("Expected a JPEG or PNG of at most 16 megapixels.") from error

    if (image.width * image.height > MAX_PIXELS
            or max(image.size) > MAX_SIDE
            or getattr(image, "is_animated", False)):
        image.close()
        raise InvalidImage("Expected one frame, at most 16 megapixels and at most 16384 pixels per side.")
    return image


def to_rgb(image):
    oriented = ImageOps.exif_transpose(image).convert("RGBA")
    flattened = Image.new("RGB", oriented.size, "white")
    flattened.paste(oriented, mask=oriented.getchannel("A"))
    return flattened


def stamp(image):
    """Size the watermark to fit and preserve the original canvas dimensions."""
    font = ImageFont.load_default(size=44)
    text = "SAA DEMO"
    left, top, right, bottom = font.getbbox(text)
    padding = 10
    mark = Image.new("RGB", (right - left + 2 * padding, bottom - top + 2 * padding), "#172139")
    ImageDraw.Draw(mark).text((padding - left, padding - top), text, fill="white", font=font)
    mark.thumbnail((max(1, image.width // 3), max(1, image.height // 5)), Image.Resampling.LANCZOS)
    image.paste(mark, (image.width - mark.width, image.height - mark.height))
    return image


def inspect_image(data):
    try:
        with open_source(data) as image:
            source = {
                "format": image.format,
                "width": image.width,
                "height": image.height,
                "bytes": len(data),
            }
            image.verify()
        # JPEG verification alone can accept a truncated entropy stream.
        with open_source(data) as image:
            image.load()
    except (OSError, SyntaxError) as error:
        raise InvalidImage("The upload is incomplete or corrupted.") from error
    return source


def resize_image(data):
    with open_source(data) as source:
        full = to_rgb(source)
    thumbnail = full.copy()
    thumbnail.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
    return {"full": full, "thumbnail": thumbnail}
