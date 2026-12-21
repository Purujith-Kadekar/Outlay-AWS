"""The one place that builds boto3 clients.

Three ways to run, picked by environment:

  AWS_ENDPOINT_URL=http://localhost:4566   LocalStack (docker compose up localstack)
  MOCK_AWS=1                               in-process moto mock: no Docker at all,
                                           data lives in memory until you stop the app
  neither                                  real AWS (after `python localstack/init.py --aws`)
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# lambda/ and localstack/ sit beside backend/ in the repo; in Docker they are at /lambda and /localstack.
for _p in (ROOT / "lambda", ROOT / "localstack", Path("/lambda"), Path("/localstack")):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import boto3  # noqa: E402
from botocore.client import Config  # noqa: E402

import schema  # noqa: E402

MOCK = os.environ.get("MOCK_AWS", "").strip().lower() in {"1", "true", "yes", "on"}

if MOCK:
    os.environ.pop("AWS_ENDPOINT_URL", None)
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    from moto import mock_aws  # noqa: E402

    _mock = mock_aws()
    _mock.start()

REGION = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
ENDPOINT = os.environ.get("AWS_ENDPOINT_URL") or None
NAMES = schema.names()

# Fail fast when LocalStack is down instead of hanging a request for a minute.
_FAST = Config(connect_timeout=3, read_timeout=15, retries={"max_attempts": 2})
# Path-style S3: virtual-host style would build receipts-bucket.localhost:4566, which resolves nowhere.
_S3 = Config(signature_version="s3v4", s3={"addressing_style": "path"},
             connect_timeout=3, read_timeout=30, retries={"max_attempts": 2})


def _kwargs(config):
    kw = {"region_name": REGION, "config": config}
    if ENDPOINT:
        kw["endpoint_url"] = ENDPOINT
    return kw


def client(service):
    return boto3.client(service, **_kwargs(_S3 if service == "s3" else _FAST))


def resource(service):
    return boto3.resource(service, **_kwargs(_FAST))


def mode():
    if MOCK:
        return "mock"
    return "localstack" if ENDPOINT else "aws"


if MOCK:
    schema.ensure_all(client("s3"), client("dynamodb"), client("sns"), REGION)
