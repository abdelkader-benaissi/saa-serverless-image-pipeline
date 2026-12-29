"""Issue a size-limited, short-lived S3 upload form to an IAM-authenticated caller."""

import base64
import json
import os
from uuid import uuid4

import boto3
from botocore.config import Config

from limits import MAX_UPLOAD_BYTES

ALLOWED_TYPES = {"image/jpeg", "image/png"}


def reply(status, data):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(data),
    }


def handler(event, context):
    try:
        body = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            body = base64.b64decode(body, validate=True)
        content_type = json.loads(body)["content_type"]
    except (KeyError, ValueError, TypeError):
        return reply(400, {"error": "Provide content_type as image/jpeg or image/png."})

    if not isinstance(content_type, str) or content_type not in ALLOWED_TYPES:
        return reply(400, {"error": "Only JPEG and PNG uploads are accepted."})

    job_id = uuid4().hex
    # S3 POST bodies cannot reliably follow redirects from the global endpoint.
    config = Config(
        signature_version="s3v4",
        s3={"addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"},
    )
    s3 = boto3.client("s3", config=config)
    presigned = s3.generate_presigned_post(
        Bucket=os.environ["SOURCE_BUCKET"],
        Key=f"uploads/{job_id}",
        Fields={"Content-Type": content_type},
        Conditions=[
            {"Content-Type": content_type},
            ["content-length-range", 1, MAX_UPLOAD_BYTES],
        ],
        ExpiresIn=300,
    )
    return reply(201, {"job_id": job_id, "upload": presigned})
