"""Validate and transform images, using private S3 staging between workflow steps."""

import io
import os
import time
from contextlib import closing

import boto3
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from upload import MAX_UPLOAD_BYTES

MAX_PIXELS = 16_000_000
THUMBNAIL_SIZE = (320, 320)
VARIANTS = ("full", "thumbnail")
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class InvalidImage(ValueError):
    """The object does not meet the supported image constraints."""


def read_object(s3, bucket, key, *, version=None):
    arguments = {"Bucket": bucket, "Key": key}
    if version is not None:
        arguments["VersionId"] = version

    result = s3.get_object(**arguments)
    with closing(result["Body"]) as body:
        if version is None:
            return body.read()
        data = body.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise InvalidImage("Upload exceeds 10 MiB.")
        return data


def open_source(data):
    try:
        image = Image.open(io.BytesIO(data), formats=("JPEG", "PNG"))
    except (UnidentifiedImageError, Image.DecompressionBombError) as error:
        raise InvalidImage("Expected a JPEG or PNG of at most 16 megapixels.") from error

    if image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
        image.close()
        raise InvalidImage("Images must have one frame and at most 16 megapixels.")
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


def stage_key(job_id, step, variant, extension):
    return f"work/{job_id}/{step}/{variant}.{extension}"


def write_image(s3, bucket, key, image, image_format, **encoding):
    with io.BytesIO() as buffer:
        image.save(buffer, format=image_format, **encoding)
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=buffer.getvalue(),
            ContentType=f"image/{image_format.lower()}",
        )


def job_metadata(job, status, **detail):
    boto3.resource("dynamodb").Table(os.environ["JOB_TABLE"]).put_item(
        Item={
            "job_id": job["job_id"],
            "uploaded_at": job["uploaded_at"],
            "status": status,
            "expires_at": int(time.time()) + 30 * 24 * 60 * 60,
            **detail,
        }
    )


def validate(s3, job):
    data = read_object(s3, os.environ["SOURCE_BUCKET"], job["key"], version=job["version"])
    try:
        with open_source(data) as image:
            image.verify()
    except (OSError, SyntaxError) as error:
        raise InvalidImage("The upload is incomplete or corrupted.") from error
    job_metadata(job, "PROCESSING")
    return job


def resize(s3, job, bucket):
    data = read_object(s3, os.environ["SOURCE_BUCKET"], job["key"], version=job["version"])
    with open_source(data) as source:
        full = to_rgb(source)
    thumbnail = full.copy()
    thumbnail.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
    for variant, image in zip(VARIANTS, (full, thumbnail), strict=True):
        key = stage_key(job["job_id"], "resized", variant, "png")
        write_image(s3, bucket, key, image, "PNG", compress_level=1)
    return job


def watermark(s3, job, bucket):
    dimensions = {}
    for variant in VARIANTS:
        key = stage_key(job["job_id"], "resized", variant, "png")
        data = read_object(s3, bucket, key)
        with Image.open(io.BytesIO(data), formats=("PNG",)) as image:
            watermarked = stamp(image.convert("RGB"))
        target = stage_key(job["job_id"], "watermarked", variant, "jpg")
        write_image(s3, bucket, target, watermarked, "JPEG", quality=88)
        dimensions[variant] = {"width": watermarked.width, "height": watermarked.height}
    return {**job, "dimensions": dimensions}


def store(s3, job, bucket):
    job_id = job["job_id"]
    outputs = {}
    for variant in VARIANTS:
        key = f"processed/{job_id}/{variant}.jpg"
        s3.copy_object(
            Bucket=bucket,
            Key=key,
            CopySource={"Bucket": bucket, "Key": stage_key(job_id, "watermarked", variant, "jpg")},
            MetadataDirective="REPLACE",
            ContentType="image/jpeg",
            CacheControl="public, max-age=300",
        )
        outputs[variant] = {
            "url": f'{os.environ["CLOUDFRONT_URL"]}/{key}',
            **job["dimensions"][variant],
        }

    job_metadata(job, "COMPLETE", outputs=outputs)
    return {"job_id": job_id, "status": "COMPLETE", "outputs": outputs}


def handler(event, context):
    job = event["job"]
    step = event["step"]
    if step == "fail":
        job_metadata(job, "FAILED", error=job["failure"]["Error"])
        return {"job_id": job["job_id"], "status": "FAILED"}

    s3 = boto3.client("s3")
    if step == "validate":
        return validate(s3, job)
    operation = {"resize": resize, "watermark": watermark, "store": store}[step]
    return operation(s3, job, os.environ["OUTPUT_BUCKET"])
