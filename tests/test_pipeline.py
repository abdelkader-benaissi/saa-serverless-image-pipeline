"""Exercise the real Lambda handlers with isolated AWS service boundaries."""

import base64
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import boto3
from PIL import Image

from scripts.sample import make_sample
import dispatch
import imaging
import processor
import upload


ROOT = Path(__file__).resolve().parents[1]
JOB_ID = "a" * 32
JOB = {
    "job_id": JOB_ID,
    "key": f"uploads/{JOB_ID}",
    "version": "version-1",
    "uploaded_at": "2026-01-01T00:00:00Z",
}
ENVIRONMENT = {
    "SOURCE_BUCKET": "demo-source",
    "OUTPUT_BUCKET": "demo-output",
    "JOB_TABLE": "jobs",
    "WORKFLOW_ARN": "demo-workflow",
    "CLOUDFRONT_URL": "https://example.invalid",
}


class MemoryS3:
    def __init__(self, data):
        self.objects = {("demo-source", JOB["key"], JOB["version"]): data}

    def get_object(self, Bucket, Key, VersionId=None):
        return {"Body": io.BytesIO(self.objects[Bucket, Key, VersionId])}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[Bucket, Key, None] = Body

    def copy_object(self, Bucket, Key, CopySource, **kwargs):
        self.objects[Bucket, Key, None] = self.objects[CopySource["Bucket"], CopySource["Key"], None]

    def published(self, variant):
        return self.objects["demo-output", f"processed/{JOB_ID}/{variant}.jpg", None]


@patch.dict(os.environ, ENVIRONMENT)
class PipelineTests(unittest.TestCase):
    def test_upload_policy_and_regional_endpoint(self):
        # Sign locally with synthetic credentials to exercise botocore's URL selection.
        session = boto3.Session(
            aws_access_key_id="test", aws_secret_access_key="test", region_name="eu-west-1"
        )
        with patch.object(boto3, "client", session.client):
            response = upload.handler({"body": '{"content_type":"image/png"}'}, None)
        self.assertEqual(response["statusCode"], 201)
        result = json.loads(response["body"])
        form = result["upload"]
        self.assertEqual(form["url"], "https://demo-source.s3.eu-west-1.amazonaws.com/")
        policy = json.loads(base64.b64decode(form["fields"]["policy"]))
        self.assertIn({"key": f"uploads/{result['job_id']}"}, policy["conditions"])
        self.assertIn({"Content-Type": "image/png"}, policy["conditions"])
        self.assertIn(["content-length-range", 1, 10485760], policy["conditions"])

    def test_bad_requests(self):
        for body in ("bad json", "[]", "{}", '{"content_type":[]}', '{"content_type":"image/gif"}'):
            with self.subTest(body=body):
                self.assertEqual(upload.handler({"body": body}, None)["statusCode"], 400)

    def test_partial_retry_and_duplicate_delivery(self):
        record = {
            "eventSource": "aws:s3",
            "eventName": "ObjectCreated:Post",
            "eventTime": JOB["uploaded_at"],
            "s3": {
                "bucket": {"name": "demo-source"},
                "object": {"key": f"uploads%2F{JOB_ID}", "versionId": JOB["version"]},
            },
        }
        message = {"messageId": "valid", "body": json.dumps({"Records": [record]})}
        client = Mock()
        client.exceptions.ExecutionAlreadyExists = type("ExecutionAlreadyExists", (Exception,), {})
        record["s3"]["object"]["versionId"] = "null"
        invalid = {"messageId": "invalid", "body": json.dumps({"Records": [record]})}
        test_event = {"messageId": "test", "body": '{"Event":"s3:TestEvent"}'}
        with patch.object(boto3, "client", return_value=client):
            with self.assertLogs(dispatch.LOGGER, level="ERROR"):
                response = dispatch.handler({"Records": [message, invalid, test_event]}, None)
            self.assertEqual(response, {"batchItemFailures": [{"itemIdentifier": "invalid"}]})
            client.start_execution.assert_called_once_with(
                stateMachineArn="demo-workflow", name=JOB_ID, input=json.dumps(JOB, sort_keys=True)
            )
            client.start_execution.side_effect = client.exceptions.ExecutionAlreadyExists
            self.assertEqual(dispatch.handler({"Records": [message]}, None), {"batchItemFailures": []})

    def test_workflow_outputs(self):
        source = make_sample()
        s3 = MemoryS3(source)
        table = Mock()
        states = json.loads((ROOT / "workflow.asl.json").read_text())["States"]
        name, job = "Validate", JOB
        with patch.object(boto3, "client", return_value=s3), patch.object(boto3, "resource") as db:
            db.return_value.Table.return_value = table
            for expected in ("Validate", "Resize", "Watermark", "Store"):
                self.assertEqual(name, expected)
                state = states[name]
                self.assertEqual(state["OutputPath"], "$.Payload")
                step = state["Parameters"]["Payload"]["step"]
                job = processor.handler({"step": step, "job": job}, None)
                name = state["Next"]
        self.assertEqual(name, "NotifySuccess")
        self.assertEqual(states[name]["Next"], "Succeeded")
        writes = [call.kwargs["Item"] for call in table.put_item.call_args_list]
        self.assertEqual([item["status"] for item in writes], ["PROCESSING", "COMPLETE"])
        self.assertEqual(writes[-1]["source"]["bytes"], len(source))
        self.assertEqual(writes[-1]["uploaded_at"], JOB["uploaded_at"])
        for variant, size in (("full", (800, 480)), ("thumbnail", (320, 192))):
            output = job["outputs"][variant]
            self.assertEqual((output["width"], output["height"]), size)
            self.assertEqual(output["url"], f"https://example.invalid/processed/{JOB_ID}/{variant}.jpg")
            with Image.open(io.BytesIO(s3.published(variant))) as image:
                self.assertEqual(image.size, size)
                self.assertEqual(image.format, "JPEG")
                self.assertLess(max(image.getpixel((image.width - 2, image.height - 2))), 110)

    def test_invalid_images(self):
        buffer = io.BytesIO()
        Image.new("RGB", (100, 60)).save(buffer, format="JPEG")
        for data in (b"bad bytes", buffer.getvalue()[:-15], bytes(upload.MAX_UPLOAD_BYTES + 1)):
            with self.assertRaises(processor.InvalidImage):
                processor.validate(MemoryS3(data), JOB)

    def test_failure_records_stage_and_notifies(self):
        states = json.loads((ROOT / "workflow.asl.json").read_text())["States"]
        for name in ("Validate", "Resize", "Watermark", "Store"):
            failure = states[states[name]["Catch"][0]["Next"]]
            self.assertEqual(failure["Result"], name)
            self.assertEqual(failure["Next"], "RecordFailure")
        failed = {**JOB, "failure": {"Error": "InvalidImage"}, "failed_step": "Validate"}
        with patch.object(boto3, "resource") as db:
            processor.handler({"step": "fail", "job": failed}, None)
            item = db.return_value.Table.return_value.put_item.call_args.kwargs["Item"]
        self.assertEqual((item["status"], item["failed_step"]), ("FAILED", "Validate"))
        self.assertEqual(states["RecordFailure"]["Catch"][0]["Next"], "NotifyFailure")
        self.assertEqual(states["NotifyFailure"]["Next"], "Failed")

    def test_orientation_transparency_and_metadata(self):
        original = Image.new("RGBA", (20, 30), (255, 0, 0, 0))
        original.getexif()[274] = 6
        result = imaging.to_rgb(original)
        self.assertEqual(result.size, (30, 20))
        self.assertEqual(result.getpixel((0, 0)), (255, 255, 255))
        self.assertFalse(result.getexif())
