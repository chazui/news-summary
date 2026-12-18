"""Upload data/index.html to a Cloudflare R2 bucket."""

import os
from pathlib import Path

import boto3
from botocore.config import Config #type: ignore
from dotenv import load_dotenv

BUCKET = "rexnews"
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parent.parent / "data")
LOCAL_FILE = DATA_DIR / "index.html"
OBJECT_KEY = "index.html"


def push(local_file: Path = LOCAL_FILE) -> None:
    load_dotenv()

    s3 = boto3.client(
        "s3",
        endpoint_url=os.environ["CLOUDFLARE_S3_ENDPOINT"],
        aws_access_key_id=os.environ["CLOUDFLARE_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["CLOUDFLARE_SECRET"],
        region_name="auto",
        # Newer boto3 releases add checksum headers by default; send them
        # only when an operation requires them, for R2 compatibility.
        config=Config(
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )

    s3.put_object(
        Bucket=BUCKET,
        Key=OBJECT_KEY,
        Body=local_file.read_bytes(),
        ContentType="text/html; charset=utf-8",
        CacheControl="no-cache",
    )
    print(f"Uploaded {local_file} -> {BUCKET}/{OBJECT_KEY}")


if __name__ == "__main__":
    push()