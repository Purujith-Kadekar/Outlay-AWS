"""Back up and restore everything (tables + receipt photos) to a local folder.

LocalStack Community keeps its data in memory, so `docker compose down` or a
restart wipes it. Export before you stop the stack; import after it is back up.

  python backup.py export            -> ./backup/
  python backup.py import            <- ./backup/
  python backup.py export --dir D    use another folder

Talks to AWS_ENDPOINT_URL (default http://localhost:4566).
"""
import argparse
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import boto3
from botocore.client import Config

import schema

os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
REGION = os.environ.get("AWS_REGION", "us-east-1")
ENDPOINT = os.environ.get("AWS_ENDPOINT_URL", "http://localhost:4566")
TABLE_KEYS = {"receipts": "expense_id", "groups": "group_id", "counters": "name", "fingerprints": "file_hash"}


def _json_default(o):
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    raise TypeError(type(o))


def _load(items):
    def conv(v):
        if isinstance(v, float):
            return Decimal(str(v))
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if isinstance(v, list):
            return [conv(x) for x in v]
        return v
    return [conv(i) for i in items]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["export", "import"])
    ap.add_argument("--dir", default="backup")
    a = ap.parse_args()
    out = Path(a.dir)
    n = schema.names()
    kw = {"region_name": REGION, "endpoint_url": ENDPOINT}
    s3 = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "path"}), **kw)
    ddb = boto3.resource("dynamodb", **kw)

    if a.action == "export":
        (out / "photos").mkdir(parents=True, exist_ok=True)
        for label in TABLE_KEYS:
            t, items, kwargs = ddb.Table(n[label]), [], {}
            while True:
                r = t.scan(**kwargs)
                items += r["Items"]
                if "LastEvaluatedKey" not in r:
                    break
                kwargs["ExclusiveStartKey"] = r["LastEvaluatedKey"]
            (out / f"{label}.json").write_text(json.dumps(items, default=_json_default, indent=1))
            print(f"exported {len(items):>4} {label}")
        count = 0
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=n["bucket"], Prefix="receipts/"):
            for obj in page.get("Contents", []):
                s3.download_file(n["bucket"], obj["Key"], str(out / "photos" / Path(obj["Key"]).name))
                count += 1
        print(f"exported {count:>4} photos -> {out.resolve()}")
    else:
        if not out.is_dir():
            sys.exit(f"No backup folder at {out.resolve()}")
        for label in TABLE_KEYS:
            f = out / f"{label}.json"
            if f.exists():
                items = _load(json.loads(f.read_text()))
                with ddb.Table(n[label]).batch_writer() as bw:
                    for it in items:
                        bw.put_item(Item=it)
                print(f"imported {len(items):>4} {label}")
        count = 0
        for p in (out / "photos").glob("*"):
            s3.upload_file(str(p), n["bucket"], f"receipts/{p.name}")
            count += 1
        print(f"imported {count:>4} photos")


if __name__ == "__main__":
    main()
