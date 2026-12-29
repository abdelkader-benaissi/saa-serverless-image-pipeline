# Serverless Image Processing Pipeline

**Manara · AWS Solutions Architect – Associate · Project 2**

A single upload produces a watermarked full-size JPEG and a thumbnail for a gallery. The client uploads directly to Amazon S3. Processing runs asynchronously, so a burst of uploads can queue while the client continues working.

| Uploaded PNG · 800 × 480 | Full JPEG · 800 × 480 | Thumbnail · 320 × 192 |
| --- | --- | --- |
| [![Original landscape](docs/source.png)](docs/source.png) | [![Watermarked full image](docs/full.jpg)](docs/full.jpg) | [![Watermarked thumbnail](docs/thumbnail.jpg)](docs/thumbnail.jpg) |

These files came from the [offline demo](#run-locally). The AWS deployment includes a separate [end-to-end check](#verify-the-deployment).

## Solution architecture

[![S3 upload to SQS, Lambda and Step Functions, with DynamoDB metadata, SNS alerts and CloudFront delivery](docs/architecture.svg)](docs/architecture.svg)

### From upload to delivery

1. **Authorize the upload.** An IAM caller signs a request to `POST /uploads` on API Gateway. A Lambda function returns a job ID and a presigned S3 POST URL with form fields. The five-minute form fixes the object key, declared media type and upload size range of 1 byte to 10 MiB.
2. **Buffer events.** S3 publishes object-created events from `uploads/` to a standard SQS queue. Lambda polls up to five messages per batch and starts a Step Functions Standard execution per ticket. It reports individual failures so successful messages can leave the queue.
3. **Process the image.** Step Functions invokes a Python 3.12 worker with a Pillow Lambda layer. Each task passes object references and metadata to the next step. Intermediate image bytes stay in private S3 storage.
4. **Publish results.** The worker records job status, upload time, source version, original dimensions and output details in DynamoDB. SNS publishes the job ID and image URLs on success or the failed step and error type on failure.
5. **Deliver the JPEGs.** CloudFront uses signed origin requests to read only the destination bucket’s `processed/` prefix. It redirects HTTP viewers to HTTPS and caches each JPEG for five minutes. **The finished URLs are public.** Use images suitable for sharing.

| Workflow step | Work performed | Result |
| --- | --- | --- |
| Validate | Read the exact source version, check and decode a single-frame JPEG or PNG | Source metadata and a `PROCESSING` record |
| Resize | Apply EXIF orientation, flatten transparency onto white and keep the original aspect ratio | Full image and a thumbnail bounded by 320 × 320 in `work/` |
| Watermark | Scale the mark to each image and encode JPEGs without the original EXIF data | Two staged JPEGs and their dimensions |
| Store | Copy both JPEGs to `processed/<job_id>/` and save their URLs | `COMPLETE` record followed by an SNS notification |

The image must fit within 16 million pixels and 16,384 pixels on either side. Small originals retain their dimensions. The API accepts `image/png` and `image/jpeg`. The worker validates the actual file before publishing it.

## Run locally

From the repository root, use Python 3.12 and a POSIX shell. The demo draws a small landscape and runs the same Pillow transformations used by the Lambda worker. It writes the original, full image and thumbnail to `demo-output/`. The tests use in-memory AWS substitutes and synthetic signing credentials.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r layer/requirements.txt boto3 requests
PYTHONPATH=src python scripts/demo.py
PYTHONPATH=src python -m unittest discover -s tests -v
```

The tests cover upload policy constraints, partial SQS retries, duplicate deliveries, image validation, EXIF rotation, transparency, watermarking, metadata, and failure routing. The [test suite](tests/test_pipeline.py) follows the task order defined in the [state machine](workflow.asl.json).

## Deploy to AWS

Use an AWS sandbox account, AWS CLI credentials, the AWS SAM CLI and Docker. Run these commands from the project root. The example uses Ireland and creates resources that can incur charges.

```bash
sam validate --lint --region eu-west-1
sam build --use-container
sam deploy --stack-name saa-image-pipeline --region eu-west-1 \
  --resolve-s3 --capabilities CAPABILITY_IAM
```

For email notifications, add `--parameter-overrides NotificationEmail=you@example.com` to the deploy command with your own address, then confirm the SNS subscription. With the default settings the topic publishes without an email subscriber. For a second stack in the same account and Region, use a distinct stack name and supply a unique `ProjectPrefix` in the same parameter list.

Allow up to 15 minutes for versioning on a new source bucket to propagate before the first upload. Wait for the CloudFront distribution to finish deploying.

### Upload contract

Send a SigV4-signed request with the body `{"content_type":"image/png"}` to the stack’s `UploadApiUrl`. The API responds with HTTP 201 and three values.

| Response field | Client action |
| --- | --- |
| `job_id` | Use this value as the DynamoDB partition key and the Step Functions execution name. |
| `upload.url` | Send a multipart POST directly to this regional S3 URL. |
| `upload.fields` | Include every returned field unchanged, followed by the binary `file` field last. |

Treat the signed fields as temporary credentials. A successful S3 POST acknowledges receipt. Wait for `COMPLETE` before fetching the two CloudFront URLs. The [smoke script](scripts/smoke.py) implements this contract.

### Verify the deployment

Use the virtual environment from the local setup. The caller needs `cloudformation:DescribeStacks` on this stack, `execute-api:Invoke` on the upload route and `dynamodb:GetItem` on the job table. Pass `--profile` or `--stack` to override the defaults.

```bash
python scripts/smoke.py --region eu-west-1
python scripts/smoke.py --region eu-west-1 --invalid
```

| Check | Expected result |
| --- | --- |
| Unsigned ticket request | API Gateway returns 401 or 403. |
| Valid sample | DynamoDB reports `COMPLETE` and both watermarked JPEGs load through CloudFront with the dimensions shown above. |
| Staged image requested through CloudFront | The origin denies access with HTTP 403. |
| Invalid sample | DynamoDB reports `FAILED` with `InvalidImage` at Validate. This deliberately produces a failed workflow execution. |

## Reliability and operations

- **Repeated notifications.** One ticket has one execution name. If the upload form is reused, the first event accepted for that ticket pins a specific S3 version. Later events for that ticket cannot replace the input to an active job. Use a new ticket for a new attempt.
- **Dispatch failures.** The queue visibility timeout is 180 seconds. After five failed receives, SQS moves the event to the dead-letter queue. A CloudWatch alarm sends an SNS alert when the queue becomes nonempty. Inspect the event and dispatcher logs, fix the cause, then redrive valid messages while their source versions still exist.
- **Processing failures.** The workflow retries selected service and network errors with backoff. It records the failing stage and attempts to notify SNS even if the failure record cannot be written. A failed store can leave an individual JPEG in S3. The job record is the completion signal for the pair.
- **Troubleshooting.** Look up the execution using the job ID under the stack’s `WorkflowArn`. If there is no execution, check the queue, the dispatcher log and `DeadLetterQueueUrl`. If a job is complete but an email is missing, check the SNS subscription and the NotifySuccess state.
- **Access control.** Both buckets block public access and enforce TLS for client requests. S3 events are restricted to the source bucket and account. Separate roles handle signing, dispatch and processing. The dispatcher can consume only the upload queue and start only this state machine.

### Retention and cost

| Resource | Retention policy |
| --- | --- |
| Versioned S3 source | Current uploads expire after 7 days. Noncurrent versions expire 7 days after becoming noncurrent. |
| S3 destination | Intermediate files expire after 1 day and published images after 30 days. |
| DynamoDB | Job records use a 30-day TTL. Expired records can remain visible until asynchronous deletion. |
| SQS dead-letter queue | 14-day retention, measured from the original enqueue time for this standard queue. |

The pipeline uses on-demand DynamoDB capacity. Larger images increase worker duration and S3 staging traffic. Each workflow incurs state transitions, and CloudFront requests and data transfer depend on viewer traffic. The alarm and logs can also incur charges.

### Clean up

After jobs finish, use the S3 console to empty the two project buckets named by the `SourceBucketName` and `OutputBucketName` stack outputs. Include every source version and delete marker. Then run the following command.

```bash
sam delete --stack-name saa-image-pipeline --region eu-west-1
```

CloudFront deletion can take several minutes. Check CloudWatch Logs for remaining demo log groups and remove them when you no longer need the logs.

## Implementation

| Component | Files |
| --- | --- |
| Infrastructure, permissions and workflow | [SAM template](template.yaml) · [State machine](workflow.asl.json) |
| Upload and dispatch | [Ticket signer](src/upload.py) · [Queue consumer](src/dispatch.py) |
| Processing | [Worker](src/processor.py) · [Image functions](src/imaging.py) · [Pillow layer](layer/requirements.txt) |
| Verification | [Offline demo](scripts/demo.py) · [Tests](tests/test_pipeline.py) · [AWS smoke checks](scripts/smoke.py) |

### AWS references

[Presigned POST forms](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3/client/generate_presigned_post.html) · [SQS partial batch responses](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-errorhandling.html) · [Step Functions execution names](https://docs.aws.amazon.com/step-functions/latest/apireference/API_StartExecution.html) · [CloudFront origin access control](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html)
