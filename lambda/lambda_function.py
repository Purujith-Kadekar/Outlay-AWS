"""
Outlay ingestion Lambda.

One receipt photo in S3  ->  one structured record in DynamoDB.

  1. Download the photo from S3.
  2. Clean it up (grayscale, contrast, upscale) and OCR it locally with
     EasyOCR or Tesseract (lambda/ocr_engine.py). No Textract, no paid API.
  3. Parse shop / total / date / currency (lambda/parse_ocr.py).
  4. Convert foreign currency to INR at the live rate, once, and freeze it
     (lambda/fx.py). The record keeps the original amount and the rate used.
  5. Write the record to DynamoDB (`ExpenseRecords`).
  6. Publish to SNS (`ExpenseAlerts`) if the receipt looks like a duplicate
     or pushes its group over budget.

The Flask backend calls `lambda_handler` in-process (LocalStack Community's
S3 -> Lambda notifications are unreliable, and this avoids mounting the Docker
socket). The same function deploys unchanged as a real Lambda.

Event:  {"bucket", "key", "expense_id", "group_id"?, "file_hash"?}
"""
import json
import os
import tempfile
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from PIL import Image, ImageOps

import ocr_engine
from categories import guess_category
from fx import convert_to_inr
from parse_ocr import parse_ocr_text

_clients = {}


def _kwargs():
    kw = {"region_name": os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"}
    if os.environ.get("AWS_ENDPOINT_URL"):
        kw["endpoint_url"] = os.environ["AWS_ENDPOINT_URL"]
    return kw


def _client(service):
    if service not in _clients:
        _clients[service] = boto3.client(service, **_kwargs())
    return _clients[service]


def _table(env_name, default):
    key = "t:" + env_name
    if key not in _clients:
        _clients[key] = boto3.resource("dynamodb", **_kwargs()).Table(os.environ.get(env_name, default))
    return _clients[key]


def _to_dynamo(obj):
    """DynamoDB rejects Python floats; Decimal(str(x)) keeps them exact."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: _to_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_dynamo(v) for v in obj]
    return obj


def _to_native(obj):
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, dict):
        return {k: _to_native(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_native(v) for v in obj]
    return obj


def download_image_from_s3(bucket, key):
    suffix = os.path.splitext(key)[-1] or ".jpg"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.close()
    _client("s3").download_file(bucket, key, tmp.name)
    return tmp.name


def preprocess(path):
    """Grayscale, stretch contrast, upscale small phone photos. OCR quality
    depends far more on the input than on the engine. Falls back to the
    original file if anything goes wrong."""
    try:
        with Image.open(path) as img:
            img = ImageOps.autocontrast(ImageOps.grayscale(ImageOps.exif_transpose(img)))
            long_side = max(img.size)
            if long_side < 1000:
                scale = min(3, 1000 / long_side)
                img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
            elif long_side > 2600:
                img.thumbnail((2600, 2600))
            out = path + ".pre.png"
            img.save(out)
            return out
    except Exception as exc:  # noqa: BLE001
        print(f"[ingest] preprocess skipped: {exc}")
        return path


def run_ocr(image_path):
    """Thin wrapper so tests can monkey-patch OCR. Never raises; returns ''."""
    return ocr_engine.run_ocr(image_path)


def _twin_exists(table, expense_id, month, date, vendor, amount):
    """Same shop + date + amount already on file (a likely double upload)?"""
    resp = table.query(
        IndexName="month-date-index",
        KeyConditionExpression=Key("month").eq(month) & Key("date").eq(date),
    )
    for item in _to_native(resp.get("Items", [])):
        if (
            int(item["expense_id"]) != expense_id
            and str(item.get("vendor", "")).lower() == vendor.lower()
            and abs(float(item.get("amount", 0)) - amount) < 0.01
        ):
            return True
    return False


def _publish_alert(subject, message):
    topic = os.environ.get("SNS_TOPIC_ARN", "").strip()
    if not topic:
        topic = _client("sns").create_topic(Name=os.environ.get("SNS_TOPIC_NAME", "ExpenseAlerts"))["TopicArn"]
    _client("sns").publish(TopicArn=topic, Subject=subject[:100], Message=message)


def _alerts(table, record):
    """Best-effort: an SNS hiccup must never lose the receipt."""
    try:
        if "possible_duplicate" in record["flags"]:
            _publish_alert("Possible duplicate receipt",
                           f"{record['vendor']} on {record['date']} for INR {record['amount']:.2f} looks like a repeat.")
        gid = record.get("group_id")
        if gid:
            group = _to_native(_table("GROUPS_TABLE_NAME", "Groups").get_item(Key={"group_id": gid}).get("Item"))
            if group and group.get("budget"):
                rows = _to_native(table.query(IndexName="group-date-index",
                                              KeyConditionExpression=Key("group_key").eq(gid)).get("Items", []))
                total = sum(float(r.get("amount", 0)) for r in rows)
                if total > float(group["budget"]):
                    _publish_alert(f"{group['name']} is over budget",
                                   f"{group['name']} has INR {total:.2f} of receipts against a budget of INR {float(group['budget']):.2f}.")
    except Exception as exc:  # noqa: BLE001
        print(f"[ingest] alert skipped: {exc}")


def lambda_handler(event, context=None):
    bucket, key = event["bucket"], event["key"]
    expense_id = int(event["expense_id"])
    group_id = event.get("group_id")

    path = download_image_from_s3(bucket, key)
    cleaned = preprocess(path)
    try:
        text = run_ocr(cleaned) or ""
    finally:
        for p in {path, cleaned}:
            try:
                os.remove(p)
            except OSError:
                pass

    parsed = parse_ocr_text(text)
    flags = []
    if not text.strip():
        flags.append("ocr_failed")
    if not parsed["amount"]:
        flags.append("no_amount")
    if not parsed["date"]:
        flags.append("no_date")

    currency = parsed["currency"] or "INR"
    fx = convert_to_inr(parsed["amount"] or 0, currency)
    amount = round(float(fx["amount_inr"]), 2)
    if currency != "INR":
        flags.append("foreign_currency")

    vendor = (parsed["vendor"] or "Unknown")[:120]
    date = parsed["date"] or datetime.now(timezone.utc).date().isoformat()
    month = date[:7]

    table = _table("TABLE_NAME", "ExpenseRecords")
    if amount > 0 and _twin_exists(table, expense_id, month, date, vendor, amount):
        flags.append("possible_duplicate")

    record = {
        "expense_id": expense_id,
        "group_key": int(group_id) if group_id else 0,  # 0 = no group (keeps the GSI key populated)
        "vendor": vendor,
        "date": date,
        "month": month,
        "amount": amount,
        "currency": currency,
        "category": guess_category(vendor, text),
        "note": "",
        "s3_key": key,
        "ocr_text": text,
        "status": "review" if any(f != "foreign_currency" for f in flags) else "ok",
        "flags": flags,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if group_id:
        record["group_id"] = int(group_id)
    if event.get("file_hash"):
        record["file_hash"] = event["file_hash"]
    if currency != "INR":
        record["original_amount"] = fx["original_amount"]
        record["fx_rate"] = fx["rate"]
        record["fx_source"] = fx["source"]

    table.put_item(Item=_to_dynamo(record))
    _alerts(table, record)
    return {"statusCode": 201, "body": json.dumps({"expense_id": expense_id, "flags": flags})}
