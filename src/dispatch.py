"""Start one Standard Step Functions execution per upload ticket."""

import json
import logging
import os
import re
from urllib.parse import unquote_plus

import boto3

LOGGER = logging.getLogger(__name__)


def dispatch_message(sfn, body, source_bucket, workflow_arn):
    notification = json.loads(body)
    if notification.get("Event") == "s3:TestEvent":
        return

    for record in notification["Records"]:
        if record["eventSource"] != "aws:s3" or not record["eventName"].startswith("ObjectCreated:"):
            raise ValueError("Unexpected event in the upload queue.")

        source = record["s3"]
        key = unquote_plus(source["object"]["key"])
        match = re.fullmatch(r"uploads/([0-9a-f]{32})", key)
        if source["bucket"]["name"] != source_bucket or not match:
            raise ValueError("Unexpected bucket or object key in the upload queue.")

        version = source["object"]["versionId"]
        if not version or version == "null":
            raise ValueError("Expected a versioned upload.")

        data = {
            "job_id": match[1],
            "key": key,
            "version": version,
            "uploaded_at": record["eventTime"],
        }
        try:
            sfn.start_execution(
                stateMachineArn=workflow_arn,
                name=data["job_id"],
                input=json.dumps(data, sort_keys=True),
            )
        except sfn.exceptions.ExecutionAlreadyExists:
            # S3 can redeliver notifications and a form can be reused until it expires.
            # The first accepted event binds this ticket to its immutable object version.
            LOGGER.info("Execution already exists for %s", data["job_id"])


def handler(event, context):
    sfn = boto3.client("stepfunctions")
    source_bucket = os.environ["SOURCE_BUCKET"]
    workflow_arn = os.environ["WORKFLOW_ARN"]
    failures = []
    for record in event["Records"]:
        try:
            dispatch_message(sfn, record["body"], source_bucket, workflow_arn)
        except Exception:
            LOGGER.exception("Could not dispatch SQS message %s", record["messageId"])
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
