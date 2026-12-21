"""Every AWS resource Outlay needs, defined once.

Used by init.py (creates them in LocalStack or real AWS) and by the backend's
MOCK_AWS mode (creates them inside the in-process moto mock). Everything is
idempotent, so running it twice is safe.

DynamoDB design
---------------
ExpenseRecords   expense_id (N)                      one item per receipt
  month-date-index   month (S)     + date (S)        "all receipts in 2027-03", already date-sorted.
                                                     This is what makes the monthly total a Query, not a Scan.
  group-date-index   group_key (N) + date (S)        "all receipts in group 7" (group_key 0 = no group)
Groups           group_id (N)                        one item per project/event
Counters         name (S)                            atomic counters, so ids stay small integers
ReceiptFingerprints  file_hash (S)                   exact-duplicate photo detection
"""
import os
import sys

from botocore.exceptions import ClientError


def names():
    env = os.environ.get
    return {
        "bucket": env("S3_BUCKET", "receipts-bucket"),
        "receipts": env("TABLE_NAME", "ExpenseRecords"),
        "groups": env("GROUPS_TABLE_NAME", "Groups"),
        "counters": env("COUNTERS_TABLE_NAME", "Counters"),
        "fingerprints": env("FINGERPRINTS_TABLE_NAME", "ReceiptFingerprints"),
        "topic": env("SNS_TOPIC_NAME", "ExpenseAlerts"),
    }


def _gsi(name, hash_attr, range_attr):
    return {
        "IndexName": name,
        "KeySchema": [
            {"AttributeName": hash_attr, "KeyType": "HASH"},
            {"AttributeName": range_attr, "KeyType": "RANGE"},
        ],
        "Projection": {"ProjectionType": "ALL"},
    }


def table_specs(n):
    return [
        {
            "TableName": n["receipts"],
            "AttributeDefinitions": [
                {"AttributeName": "expense_id", "AttributeType": "N"},
                {"AttributeName": "month", "AttributeType": "S"},
                {"AttributeName": "date", "AttributeType": "S"},
                {"AttributeName": "group_key", "AttributeType": "N"},
            ],
            "KeySchema": [{"AttributeName": "expense_id", "KeyType": "HASH"}],
            "GlobalSecondaryIndexes": [
                _gsi("month-date-index", "month", "date"),
                _gsi("group-date-index", "group_key", "date"),
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": n["groups"],
            "AttributeDefinitions": [{"AttributeName": "group_id", "AttributeType": "N"}],
            "KeySchema": [{"AttributeName": "group_id", "KeyType": "HASH"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": n["counters"],
            "AttributeDefinitions": [{"AttributeName": "name", "AttributeType": "S"}],
            "KeySchema": [{"AttributeName": "name", "KeyType": "HASH"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": n["fingerprints"],
            "AttributeDefinitions": [{"AttributeName": "file_hash", "AttributeType": "S"}],
            "KeySchema": [{"AttributeName": "file_hash", "KeyType": "HASH"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
    ]


def ensure_bucket(s3, region, bucket):
    try:
        if region == "us-east-1":  # us-east-1 must NOT be given a LocationConstraint
            s3.create_bucket(Bucket=bucket)
        else:
            s3.create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": region})
        print(f"[init] Created S3 bucket: {bucket}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            print(f"[init] S3 bucket {bucket} already exists, skipping")
        else:
            raise


def ensure_table(dynamo, spec):
    try:
        dynamo.create_table(**spec)
        dynamo.get_waiter("table_exists").wait(TableName=spec["TableName"])
        print(f"[init] Created DynamoDB table: {spec['TableName']}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceInUseException":
            print(f"[init] Table {spec['TableName']} already exists, skipping")
        else:
            raise


def ensure_all(s3, dynamo, sns, region):
    n = names()
    ensure_bucket(s3, region, n["bucket"])
    for spec in table_specs(n):
        ensure_table(dynamo, spec)
    arn = sns.create_topic(Name=n["topic"])["TopicArn"]  # idempotent
    print(f"[init] SNS topic ready: {arn}")
    return arn
