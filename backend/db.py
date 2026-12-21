"""DynamoDB access. Everything the routes need, nothing else.

Reads go through `to_native` (Decimal -> int/float) and writes through
`to_dynamo` (float -> Decimal), because the DynamoDB resource API refuses
Python floats and hands back Decimals that Flask can't serialise.
"""
from decimal import Decimal

from boto3.dynamodb.conditions import Key

import aws

_ddb = aws.resource("dynamodb")
groups_t = _ddb.Table(aws.NAMES["groups"])
receipts_t = _ddb.Table(aws.NAMES["receipts"])
counters_t = _ddb.Table(aws.NAMES["counters"])
fingerprints_t = _ddb.Table(aws.NAMES["fingerprints"])


def to_native(obj):
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, dict):
        return {k: to_native(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_native(v) for v in obj]
    return obj


def to_dynamo(obj):
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: to_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_dynamo(v) for v in obj]
    return obj


def _paged(fn, **kw):
    """Follow LastEvaluatedKey: a Scan or Query page is capped at 1 MB."""
    items = []
    while True:
        resp = fn(**kw)
        items += resp.get("Items", [])
        if not resp.get("LastEvaluatedKey"):
            return to_native(items)
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def _scan(table, attrs=None):
    kw = {}
    if attrs:  # alias every name: `date`, `month` and `status` are DynamoDB reserved words
        kw["ProjectionExpression"] = ",".join(f"#a{i}" for i in range(len(attrs)))
        kw["ExpressionAttributeNames"] = {f"#a{i}": a for i, a in enumerate(attrs)}
    return _paged(table.scan, **kw)


# ------------------------------------------------------------------ ids
def next_id(name):
    """Atomic counter, so ids are small integers (the UI treats them as numbers)."""
    resp = counters_t.update_item(
        Key={"name": name},
        UpdateExpression="ADD #v :one",
        ExpressionAttributeNames={"#v": "value"},
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    return int(resp["Attributes"]["value"])


# --------------------------------------------------------------- groups
def list_groups():
    return _scan(groups_t)


def get_group(group_id):
    return to_native(groups_t.get_item(Key={"group_id": group_id}).get("Item"))


def put_group(item):
    groups_t.put_item(Item=to_dynamo(item))


def delete_group(group_id):
    groups_t.delete_item(Key={"group_id": group_id})


# ------------------------------------------------------------- receipts
def get_receipt(expense_id):
    return to_native(receipts_t.get_item(Key={"expense_id": expense_id}).get("Item"))


def put_receipt(item):
    receipts_t.put_item(Item=to_dynamo(item))


def delete_receipt(expense_id):
    receipts_t.delete_item(Key={"expense_id": expense_id})


def update_receipt(expense_id, sets=None, removes=None):
    sets, removes = sets or {}, removes or []
    names, values, parts = {}, {}, []
    for i, (k, v) in enumerate(sets.items()):
        names[f"#s{i}"], values[f":s{i}"] = k, to_dynamo(v)
        parts.append(f"#s{i} = :s{i}")
    expr = "SET " + ", ".join(parts) if parts else ""
    if removes:
        for i, k in enumerate(removes):
            names[f"#r{i}"] = k
        expr += " REMOVE " + ", ".join(f"#r{i}" for i in range(len(removes)))
    receipts_t.update_item(
        Key={"expense_id": expense_id},
        UpdateExpression=expr.strip(),
        ExpressionAttributeNames=names,
        **({"ExpressionAttributeValues": values} if values else {}),
    )


def query_receipts(month=None, group_key=None):
    """The access patterns the app needs, each served by an index where possible.

      month (+ group)  -> month-date-index   (a Query, newest data only)
      group alone      -> group-date-index   (a Query; group_key 0 = no group)
      neither          -> Scan               (all-time views)
    """
    if month:
        kw = {"IndexName": "month-date-index", "KeyConditionExpression": Key("month").eq(month)}
        if group_key is not None:
            from boto3.dynamodb.conditions import Attr
            kw["FilterExpression"] = Attr("group_key").eq(group_key)
        return _paged(receipts_t.query, **kw)
    if group_key is not None:
        return _paged(receipts_t.query, IndexName="group-date-index",
                      KeyConditionExpression=Key("group_key").eq(group_key))
    return _paged(receipts_t.scan)


def scan_receipts(attrs):
    return _scan(receipts_t, attrs)


# --------------------------------------------------------- fingerprints
def get_fingerprint(file_hash):
    return to_native(fingerprints_t.get_item(Key={"file_hash": file_hash}).get("Item"))


def put_fingerprint(file_hash, expense_id):
    fingerprints_t.put_item(Item={"file_hash": file_hash, "expense_id": expense_id})


def delete_fingerprint(file_hash):
    fingerprints_t.delete_item(Key={"file_hash": file_hash})
