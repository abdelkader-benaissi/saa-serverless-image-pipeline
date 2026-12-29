"""Exercise the deployed upload, processing, catalog, and CloudFront delivery path."""

import argparse
import io
import json
import time

import boto3
import requests
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from PIL import Image, ImageDraw


def make_sample():
    image = Image.new("RGB", (800, 480), "#e9f1fb")
    draw = ImageDraw.Draw(image)
    draw.ellipse((190, 70, 590, 410), fill="#1d6c89")
    draw.rectangle((370, 155, 670, 355), fill="#ffac68")
    with io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return buffer.getvalue()


def get_ticket(session, api_url, content_type):
    credentials = session.get_credentials()
    if credentials is None:
        raise RuntimeError("Configure AWS credentials before running the smoke test.")
    body = json.dumps({"content_type": content_type}).encode()
    signed = AWSRequest(
        method="POST",
        url=api_url,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    SigV4Auth(credentials.get_frozen_credentials(), "execute-api", session.region_name).add_auth(signed)
    response = requests.post(api_url, data=body, headers=dict(signed.headers), timeout=20)
    response.raise_for_status()
    return response.json()


def wait_for_job(table, job_id):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        job = table.get_item(Key={"job_id": job_id}, ConsistentRead=True).get("Item", {})
        if job.get("status") in {"COMPLETE", "FAILED"}:
            return job
        time.sleep(2)

    raise TimeoutError(f"Job {job_id} did not finish within 150 seconds.")


def run(args):
    session = boto3.Session(region_name=args.region, profile_name=args.profile)
    stack = session.client("cloudformation").describe_stacks(StackName=args.stack)["Stacks"][0]
    outputs = {output["OutputKey"]: output["OutputValue"] for output in stack["Outputs"]}
    table = session.resource("dynamodb").Table(outputs["JobTableName"])

    anonymous = requests.post(
        outputs["UploadApiUrl"], json={"content_type": "image/png"}, timeout=20
    )
    if anonymous.status_code not in {401, 403}:
        raise RuntimeError(f"Expected an IAM authorization error, got {anonymous.status_code}.")

    ticket = get_ticket(session, outputs["UploadApiUrl"], "image/png")
    print(f"Testing upload ticket {ticket['job_id']}")

    upload = ticket["upload"]
    data = b"not an image" if args.invalid else make_sample()
    response = requests.post(
        upload["url"], data=upload["fields"],
        files={"file": ("sample.png", data, "image/png")}, timeout=30,
    )
    response.raise_for_status()

    job = wait_for_job(table, ticket["job_id"])
    expected = "FAILED" if args.invalid else "COMPLETE"
    if job["status"] != expected:
        raise RuntimeError(f"Expected job status {expected}; got {job['status']}.")
    if args.invalid:
        if job.get("error") != "InvalidImage":
            raise RuntimeError(f"Expected InvalidImage; got {job.get('error')}.")
        print("Corrupt upload was rejected by validation.")
        return

    for variant, expected_size in {"full": (800, 480), "thumbnail": (320, 192)}.items():
        output = job["outputs"][variant]
        response = requests.get(output["url"], timeout=25)
        response.raise_for_status()
        with Image.open(io.BytesIO(response.content)) as image:
            image.load()
            if image.format != "JPEG" or image.size != expected_size:
                raise RuntimeError(f"Unexpected format or dimensions for {variant}.")
        print(f"{variant}: {expected_size[0]}x{expected_size[1]}  {output['url']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack", default="saa-image-pipeline")
    parser.add_argument("--region", default="eu-west-1")
    parser.add_argument("--profile")
    parser.add_argument("--invalid", action="store_true", help="Expect a corrupt upload to fail.")
    run(parser.parse_args())
