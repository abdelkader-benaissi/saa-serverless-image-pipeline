# Serverless Image Processing Pipeline

Manara AWS Solutions Architect – Associate graduation project, Project 2.

Upload a JPEG or PNG and receive two watermarked JPEGs: a full-resolution copy and a thumbnail that fits within 320 × 320 pixels. The pipeline records the upload time, output dimensions, and job status in DynamoDB. CloudFront serves finished images from a private S3 bucket.

## Solution architecture

```mermaid
flowchart LR
    Client["Demo client"]
    API["API Gateway<br/>POST /uploads · IAM"]
    Ticket["Lambda<br/>Issue signed S3 upload form"]
    Source["Private S3 source<br/>Versioned originals"]
    Queue["Amazon SQS<br/>Upload events"]
    DLQ["SQS dead-letter queue"]
    Dispatch["Lambda<br/>Start one execution per ticket"]

    subgraph Workflow["Step Functions Standard"]
        direction TB
        Validate["Validate"] --> Resize["Resize"]
        Resize --> Watermark["Watermark"]
        Watermark --> Store["Publish outputs"]
        Failure["Record a processing failure"]
        Validate -.->|"Invalid image"| Failure
    end

    Worker["Lambda worker<br/>Pillow layer"]
    Dest["Private S3 destination<br/>Staging and finished JPEGs"]
    Catalog["DynamoDB<br/>Job status and metadata"]
    SNS["Amazon SNS<br/>Completion or failure"]
    CDN["Amazon CloudFront<br/>Origin access control"]

    Client -->|"Signed API request"| API --> Ticket
    Ticket -.->|"Returns a five-minute upload form"| Client
    Client -->|"Direct upload"| Source
    Source -->|"Object created"| Queue --> Dispatch --> Validate
    Queue -->|"Retries exhausted"| DLQ
    Workflow -->|"Invokes worker for each step"| Worker
    Workflow -->|"Publishes job outcome"| SNS
    Worker -->|"Reads original version"| Source
    Worker -->|"Stages and publishes"| Dest
    Worker -->|"Writes status and dimensions"| Catalog
    CDN -->|"Reads processed/ only"| Dest
    Client -->|"Fetches finished JPEGs"| CDN
```

### How a job runs

1. An IAM-authorized caller sends `{"content_type":"image/png"}` or `{"content_type":"image/jpeg"}` to `POST /uploads`. The API returns a generated job ID and a five-minute S3 POST form scoped to one object key and a 10 MiB upload limit.
2. The client sends the file directly to the private versioned source bucket. S3 publishes an object-created event to SQS. The dispatcher starts a Standard Step Functions execution named after the job ID and passes the exact S3 version ID. A repeated notification keeps the first accepted execution for that ticket.
3. The workflow validates the image, resizes a copy for the thumbnail, applies a watermark to both outputs, and publishes the final JPEGs. Only object references and metadata pass between steps. The worker converts transparency to white and omits source EXIF metadata from the outputs. The limit is 16 megapixels, and uploads must contain one frame.
4. The worker writes the final job record to DynamoDB. On a processing error, Step Functions records a failed job and publishes a failure notification to SNS. On success, it publishes a completion notification. Subscribe to the topic separately if you want email delivery.
5. CloudFront fetches finished objects through origin access control. The bucket policy grants that distribution read access only to the `processed/` prefix. **Anyone who has a finished image URL can view it. Use images suitable for public sharing.**

### Resilience and storage

- **Queue handling.** SQS buffers upload bursts. Lambda reports individual failed messages, and messages that exceed five receives go to the dead-letter queue. The queue protects event dispatch. Step Functions handles failures after dispatch.
- **Repeatable execution.** One upload ticket maps to one workflow name. A reused upload form can create more source versions, but only the first event accepted by Step Functions is processed. Step retries write to the same staging and output keys.
- **Retention.** S3 expires current source uploads after seven days and noncurrent versions after seven additional days. Intermediate objects expire after one day. Finished images expire after 30 days, and DynamoDB uses a 30-day TTL for job records.
- **Permissions.** The API uses IAM authorization and route throttling. S3 blocks public access on both buckets, and the queue accepts events from the designated source bucket and AWS account. Lambda permissions are scoped to the resources each function uses.

## Deploy to AWS

You need an AWS account, AWS CLI credentials with permission to deploy the stack, the AWS SAM CLI, Docker, and Python 3.12. These resources can incur AWS charges. Use a sandbox account and remove the stack when you finish.

```bash
sam validate --lint
sam build --use-container
sam deploy --stack-name saa-image-pipeline --region eu-west-1 \
  --resolve-s3 --capabilities CAPABILITY_IAM
```

The default prefix works for one deployment per account and Region. For a second stack in the same account and Region, add `--parameter-overrides ProjectPrefix=saa-image-demo2`. After creating the stack, allow the S3 versioning configuration to propagate before uploading your first file. CloudFront initially needs time to deploy as well.

## Run the demo

The smoke script creates an original sample image in memory, checks that the upload API requires IAM authorization, uploads the sample with a signed form, polls DynamoDB, and checks both JPEGs over CloudFront. Run the second command to check rejection of invalid file contents.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install boto3 requests -r layer/requirements.txt
python scripts/smoke.py --region eu-west-1
python scripts/smoke.py --region eu-west-1 --invalid
```

Pass `--stack` or `--profile` if needed. The demo caller needs `cloudformation:DescribeStacks` on this stack, `execute-api:Invoke` on its `POST /uploads` route, and `dynamodb:GetItem` on its job table. Deployment permissions are separate.

The successful run prints a full-size 800 × 480 JPEG URL and a 320 × 192 thumbnail URL. To receive job notifications, use the `NotificationTopicArn` stack output to subscribe an address in the SNS console and confirm the subscription. To investigate a failed job, open the execution named with its job ID in Step Functions.

## Clean up

In the S3 console, empty the two buckets identified by the `SourceBucketName` and `OutputBucketName` stack outputs. Emptying the source bucket must remove all object versions and delete markers. Then run:

```bash
sam delete --stack-name saa-image-pipeline --region eu-west-1
```

CloudFront deletion can take several minutes. Check CloudWatch Logs for any Lambda log groups that remain, and remove the demo log groups if you no longer need them.

## Repository map

| File | Purpose |
| --- | --- |
| [template.yaml](template.yaml) | AWS SAM infrastructure and IAM permissions |
| [workflow.asl.json](workflow.asl.json) | Step Functions workflow, retries, and failure handling |
| [src/upload.py](src/upload.py) | Signed upload endpoint |
| [src/dispatch.py](src/dispatch.py) | SQS event routing and duplicate handling |
| [src/processor.py](src/processor.py) | Image processing, publishing, and DynamoDB job records |
| [scripts/smoke.py](scripts/smoke.py) | Repeatable AWS success and failure smoke checks |
