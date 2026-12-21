"""Creates the bucket, tables and SNS topic, once LocalStack is healthy.

  python init.py          create everything in LocalStack (what docker-compose runs)
  python init.py --aws    create everything in REAL AWS instead (durable storage;
                          needs `aws configure` credentials)
"""
import argparse
import os
import sys
import time
import urllib.error
import urllib.request

import boto3
from botocore.client import Config

import schema

ENDPOINT = os.environ.get("LOCALSTACK_ENDPOINT", "http://localhost:4566")
REGION = os.environ.get("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", REGION)


def wait_for_localstack(timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{ENDPOINT}/_localstack/health", timeout=3) as r:
                if r.status == 200:
                    print(f"[init] LocalStack healthy at {ENDPOINT}")
                    return True
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        print(f"[init] Waiting for LocalStack at {ENDPOINT}...")
        time.sleep(2)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aws", action="store_true", help="target real AWS, not LocalStack")
    args = ap.parse_args()

    kw = {"region_name": REGION}
    if not args.aws:
        if not wait_for_localstack():
            print("[init] LocalStack did not become healthy in time", file=sys.stderr)
            sys.exit(1)
        kw["endpoint_url"] = ENDPOINT
    s3_cfg = None if args.aws else Config(signature_version="s3v4", s3={"addressing_style": "path"})
    s3 = boto3.client("s3", config=s3_cfg, **kw)
    schema.ensure_all(s3, boto3.client("dynamodb", **kw), boto3.client("sns", **kw), REGION)
    print("[init] Done.")


if __name__ == "__main__":
    main()
