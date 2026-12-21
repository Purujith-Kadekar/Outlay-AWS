import hashlib
import re
import time
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, Response, jsonify, request

import aws
import db
from categories import CATEGORIES

bp = Blueprint("api", __name__, url_prefix="/api")
uploads_bp = Blueprint("uploads", __name__)

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ALLOWED = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
NO_GROUP = {"name": "No group", "emoji": "📥", "color": "#BFC6FF"}


class ApiError(Exception):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.message, self.status, self.extra = message, status, extra


def bad(message, status=400, **extra):
    return ApiError(message, status, **extra)


def round2(n):
    return float(Decimal(str(n)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def today():
    return datetime.now(timezone.utc).date().isoformat()


def body():
    return request.get_json(silent=True) or {}


def prev_month(m):
    y, mo = map(int, m.split("-"))
    return f"{y - 1}-12" if mo == 1 else f"{y}-{mo - 1:02d}"


# ------------------------------------------------------------- filtering
def parse_filters(args):
    month = args.get("month")
    if month == "all" or not month:
        month = None
    elif not MONTH_RE.match(month):
        raise bad("Month must look like 2027-03, or 'all'.")
    group = args.get("group")
    if not group:
        gk = None
    elif group == "none":
        gk = 0
    elif group.isdigit():
        gk = int(group)
    else:
        raise bad("Unknown group.")
    return month, gk, (args.get("q") or "").strip().lower()


def shape(item, groups):
    gid = item.get("group_id")
    g = groups.get(gid) if gid else None
    file = item["s3_key"].rsplit("/", 1)[-1] if item.get("s3_key") else None
    return {
        "id": item["expense_id"],
        "group_id": gid,
        "vendor": item.get("vendor", "Unknown"),
        "date": item["date"],
        "amount": item.get("amount", 0),
        "currency": item.get("currency", "INR"),
        "original_amount": item.get("original_amount"),
        "fx_rate": item.get("fx_rate"),
        "category": item.get("category", "other"),
        "note": item.get("note", ""),
        "file": file,
        "ocr_text": item.get("ocr_text"),
        "status": item.get("status", "ok"),
        "flags": item.get("flags", []),
        "created_at": item.get("created_at"),
        "group_name": g["name"] if g else None,
        "group_emoji": g["emoji"] if g else None,
        "group_color": g["color"] if g else None,
        "image_url": f"/uploads/{file}" if file else None,
    }


def groups_by_id():
    return {g["group_id"]: g for g in db.list_groups()}


def sorted_receipts(items, reverse=True):
    return sorted(items, key=lambda i: (i["date"], i["expense_id"]), reverse=reverse)


def load_receipt(expense_id):
    item = db.get_receipt(expense_id)
    if not item:
        raise bad("Receipt not found.", 404)
    return item


# ------------------------------------------------------------ validation
def receipt_fields(b):
    out = {}
    if "vendor" in b:
        out["vendor"] = str(b["vendor"]).strip()[:120] or "Unknown"
    if "date" in b:
        if not DATE_RE.match(str(b["date"])):
            raise bad("Date must look like 2027-03-14.")
        out["date"] = b["date"]
        out["month"] = b["date"][:7]
    if "amount" in b:
        try:
            n = float(b["amount"])
        except (TypeError, ValueError):
            raise bad("Amount must be a number, 0 or more.")
        if n != n or n < 0:
            raise bad("Amount must be a number, 0 or more.")
        out["amount"] = round2(n)
    if "category" in b:
        out["category"] = b["category"] if b["category"] in CATEGORIES else "other"
    if "note" in b:
        out["note"] = str(b["note"] or "")[:500]
    if "group_id" in b:
        raw = b["group_id"]
        gid = None if raw in (None, "") else int(raw) if str(raw).isdigit() else -1
        if gid is not None and (gid < 0 or not db.get_group(gid)):
            raise bad("That group no longer exists.")
        out["group_id"] = gid
    return out


def group_fields(b):
    name = str(b.get("name") or "").strip()[:60]
    if not name:
        raise bad("Give the group a name.")
    color = b.get("color") if re.match(r"^#[0-9a-fA-F]{6}$", str(b.get("color") or "")) else "#FFE14A"
    budget = b.get("budget")
    if budget in (None, ""):
        budget = None
    else:
        try:
            budget = float(budget)
        except (TypeError, ValueError):
            raise bad("Budget must be more than 0, or left empty.")
        if budget <= 0:
            raise bad("Budget must be more than 0, or left empty.")
    return {"name": name, "color": color, "emoji": str(b.get("emoji") or "🧾")[:8], "budget": budget}


def public_group(g):
    return {k: g.get(k) for k in ("group_id", "name", "emoji", "color", "budget", "created_at")} | {"id": g["group_id"]}


# ----------------------------------------------------------------- info
@bp.get("/info")
def info():
    return {"engine": "tesseract/easyocr in the Lambda", "first_scan_download": False}


@bp.get("/system/storage")
def storage():
    """The 'why isn't my data saving?' endpoint."""
    out = {"mode": aws.mode(), "endpoint": aws.ENDPOINT, "tables": {}, "s3": {"bucket": aws.NAMES["bucket"]}}
    ddb = aws.client("dynamodb")
    for label in ("receipts", "groups", "counters", "fingerprints"):
        try:
            t = ddb.describe_table(TableName=aws.NAMES[label])["Table"]
            out["tables"][label] = {"table": aws.NAMES[label], "status": t["TableStatus"], "items": t.get("ItemCount", 0)}
        except Exception as exc:  # noqa: BLE001
            out["tables"][label] = {"table": aws.NAMES[label], "error": str(exc)}
    try:
        aws.client("s3").head_bucket(Bucket=aws.NAMES["bucket"])
        out["s3"]["reachable"] = True
    except Exception as exc:  # noqa: BLE001
        out["s3"].update(reachable=False, error=str(exc))
    return out


# --------------------------------------------------------------- groups
def group_stats(month=""):
    """One pass over receipts gives every group its totals."""
    stats = {}
    for r in db.scan_receipts(["group_id", "amount", "month"]):
        gid = r.get("group_id")
        if not gid:
            continue
        s = stats.setdefault(gid, {"total": 0.0, "count": 0, "month_total": 0.0})
        s["total"] += r.get("amount", 0)
        s["count"] += 1
        if month and r.get("month") == month:
            s["month_total"] += r.get("amount", 0)
    return stats


@bp.get("/groups")
def list_groups():
    month = request.args.get("month", "")
    month = month if MONTH_RE.match(month) else ""
    stats = group_stats(month)
    rows = []
    for g in sorted(db.list_groups(), key=lambda g: (g.get("created_at", ""), g["group_id"]), reverse=True):
        s = stats.get(g["group_id"], {"total": 0.0, "count": 0, "month_total": 0.0})
        rows.append(public_group(g) | {"total": round2(s["total"]), "count": s["count"], "month_total": round2(s["month_total"])})
    return jsonify(rows)


@bp.get("/groups/<int:gid>")
def get_group(gid):
    g = db.get_group(gid)
    if not g:
        raise bad("Group not found.", 404)
    items = db.query_receipts(group_key=gid)
    by = {}
    for r in items:
        m = by.setdefault(r["month"], {"month": r["month"], "total": 0.0, "count": 0})
        m["total"] += r.get("amount", 0)
        m["count"] += 1
    by_month = [m | {"total": round2(m["total"])} for m in sorted(by.values(), key=lambda m: m["month"], reverse=True)]
    return jsonify(public_group(g) | {
        "total": round2(sum(r.get("amount", 0) for r in items)),
        "count": len(items),
        "month_total": 0,
        "by_month": by_month,
    })


@bp.post("/groups")
def create_group():
    f = group_fields(body())
    g = {"group_id": db.next_id("groups"), "created_at": datetime.now(timezone.utc).isoformat(), **f}
    if g["budget"] is None:
        del g["budget"]
    db.put_group(g)
    return jsonify(public_group(g) | {"budget": g.get("budget")}), 201


@bp.patch("/groups/<int:gid>")
def update_group(gid):
    old = db.get_group(gid)
    if not old:
        raise bad("Group not found.", 404)
    g = old | group_fields(body())
    if g["budget"] is None:
        g.pop("budget")
    db.put_group(g)
    return jsonify(public_group(g) | {"budget": g.get("budget")})


def purge_receipt(item):
    if item.get("file_hash"):
        db.delete_fingerprint(item["file_hash"])
    db.delete_receipt(item["expense_id"])
    if item.get("s3_key"):
        try:
            aws.client("s3").delete_object(Bucket=aws.NAMES["bucket"], Key=item["s3_key"])
        except Exception:  # noqa: BLE001  (an orphaned photo is harmless)
            pass


@bp.delete("/groups/<int:gid>")
def delete_group(gid):
    items = db.query_receipts(group_key=gid)
    for r in items:
        if request.args.get("receipts") == "delete":
            purge_receipt(r)
        else:  # DynamoDB has no ON DELETE SET NULL, so ungroup them by hand
            db.update_receipt(r["expense_id"], sets={"group_key": 0}, removes=["group_id"])
    db.delete_group(gid)
    return {"ok": True}


# ------------------------------------------------------------- receipts
@bp.get("/receipts")
def list_receipts():
    month, gk, q = parse_filters(request.args)
    items = db.query_receipts(month, gk)
    if q:
        items = [i for i in items if q in i.get("vendor", "").lower() or q in i.get("note", "").lower()]
    groups = groups_by_id()
    return jsonify([shape(i, groups) for i in sorted_receipts(items)[:2000]])


@bp.post("/receipts")
def add_receipt():
    f = receipt_fields({"date": today(), "category": "other", "note": "", "group_id": None, **body()})
    gid = f.pop("group_id")
    item = {
        "expense_id": db.next_id("receipts"),
        "group_key": gid or 0,
        "vendor": f.get("vendor", "Unknown"),
        "currency": "INR",
        "amount": f.get("amount", 0.0),
        "status": "ok",
        "flags": [],
        "created_at": datetime.now(timezone.utc).isoformat(),
        **f,
    }
    item.pop("group_id", None)
    if gid:
        item["group_id"] = gid
    db.put_receipt(item)
    return jsonify(shape(item, groups_by_id())), 201


@bp.post("/receipts/upload")
def upload_receipt():
    import lambda_function  # imported late: it must see the env/mock that aws.py set up

    file = request.files.get("file")
    if not file or file.mimetype not in ALLOWED:
        raise bad("Add a JPG, PNG or WebP photo of the receipt.")
    data = file.read()
    digest = hashlib.sha256(data).hexdigest()

    seen = db.get_fingerprint(digest)
    if seen:
        prior = db.get_receipt(seen["expense_id"])
        if prior:
            raise bad(f"Already uploaded: {prior.get('vendor', 'Unknown')} on {prior['date']}.", 409,
                      receipt_id=prior["expense_id"])
        db.delete_fingerprint(digest)  # stale: its receipt was deleted

    raw_gid = request.form.get("group_id")
    gid = None
    if raw_gid:
        gid = int(raw_gid) if raw_gid.isdigit() else -1
        if gid < 0 or not db.get_group(gid):
            raise bad("That group no longer exists.")

    key = f"receipts/{int(time.time() * 1000)}-{digest[:8]}.{ALLOWED[file.mimetype]}"
    s3 = aws.client("s3")
    s3.put_object(Bucket=aws.NAMES["bucket"], Key=key, Body=data, ContentType=file.mimetype)

    expense_id = db.next_id("receipts")
    try:
        result = lambda_function.lambda_handler({
            "bucket": aws.NAMES["bucket"], "key": key, "expense_id": expense_id,
            "group_id": gid, "file_hash": digest,
        }, None)
        if result.get("statusCode") != 201:
            raise RuntimeError(result)
    except Exception:
        s3.delete_object(Bucket=aws.NAMES["bucket"], Key=key)
        raise
    db.put_fingerprint(digest, expense_id)
    return jsonify(shape(db.get_receipt(expense_id), groups_by_id())), 201


@bp.patch("/receipts/<int:rid>")
def update_receipt(rid):
    load_receipt(rid)
    f = receipt_fields(body())
    if not f:
        raise bad("Nothing to update.")
    removes = []
    if "group_id" in f:
        gid = f.pop("group_id")
        f["group_key"] = gid or 0
        if gid:
            f["group_id"] = gid
        else:
            removes.append("group_id")
    f["status"] = "ok"  # saving an edit means a person has looked at it
    db.update_receipt(rid, sets=f, removes=removes)
    return jsonify(shape(db.get_receipt(rid), groups_by_id()))


@bp.delete("/receipts/<int:rid>")
def delete_receipt(rid):
    purge_receipt(load_receipt(rid))
    return {"ok": True}


# -------------------------------------------------------------- summary
@bp.get("/months")
def months():
    by = {}
    for r in db.scan_receipts(["month", "amount"]):
        m = by.setdefault(r["month"], {"month": r["month"], "total": 0.0, "count": 0})
        m["total"] += r.get("amount", 0)
        m["count"] += 1
    return jsonify([m | {"total": round2(m["total"])} for m in sorted(by.values(), key=lambda m: m["month"], reverse=True)])


@bp.get("/summary")
def summary():
    month = request.args.get("month") or "all"
    if month != "all" and not MONTH_RE.match(month):
        raise bad("Month must look like 2027-03, or 'all'.")
    items = db.query_receipts(None if month == "all" else month)
    gs = groups_by_id()

    by_group, by_cat, by_day = {}, {}, {}
    for r in items:
        gid = r.get("group_id")
        g = by_group.setdefault(gid, {"total": 0.0, "count": 0})
        g["total"] += r.get("amount", 0); g["count"] += 1
        c = by_cat.setdefault(r.get("category", "other"), {"total": 0.0, "count": 0})
        c["total"] += r.get("amount", 0); c["count"] += 1
        by_day[r["date"]] = by_day.get(r["date"], 0.0) + r.get("amount", 0)

    groups = []
    for gid, s in by_group.items():
        meta = gs.get(gid) if gid else None
        meta = meta or ({"group_id": None, **NO_GROUP, "budget": None} if not gid else {"group_id": gid, **NO_GROUP, "budget": None})
        groups.append({"id": gid, "name": meta["name"], "emoji": meta["emoji"], "color": meta["color"],
                       "budget": meta.get("budget"), "total": round2(s["total"]), "count": s["count"]})
    groups.sort(key=lambda g: g["total"], reverse=True)

    prev_total = None
    if month != "all":
        prev = db.query_receipts(prev_month(month))
        if prev:
            prev_total = round2(sum(r.get("amount", 0) for r in prev))

    return jsonify({
        "month": month,
        "total": round2(sum(r.get("amount", 0) for r in items)),
        "count": len(items),
        "review": sum(1 for r in items if r.get("status") == "review"),
        "groups": groups,
        "categories": sorted(
            [{"category": k, "total": round2(v["total"]), "count": v["count"]} for k, v in by_cat.items()],
            key=lambda c: c["total"], reverse=True),
        "daily": [] if month == "all" else [{"date": d, "total": round2(t)} for d, t in sorted(by_day.items())],
        "prev_total": prev_total,
    })


@bp.get("/report.csv")
def report_csv():
    month, gk, _ = parse_filters(request.args)
    items = sorted_receipts(db.query_receipts(month, gk), reverse=False)
    gs = groups_by_id()

    def esc(v):
        s = "" if v is None else str(v)
        if s[:1] in ("=", "+", "-", "@"):
            s = "'" + s  # keep spreadsheets from running text as formulas
        return '"' + s.replace('"', '""') + '"' if any(c in s for c in ',"\n') else s

    lines = [",".join(["Date", "Vendor", "Group", "Category", "Amount (INR)", "Note"])]
    total = 0.0
    for r in items:
        total += r.get("amount", 0)
        g = gs.get(r.get("group_id")) if r.get("group_id") else None
        lines.append(",".join(esc(v) for v in [
            r["date"], r.get("vendor"), g["name"] if g else "No group", r.get("category"),
            f"{r.get('amount', 0):.2f}", r.get("note", "")]))
    lines.append(",".join(["", "", "", "Total", f"{round2(total):.2f}", ""]))
    label = month or "all-time"
    return Response("\ufeff" + "\r\n".join(lines), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="outlay-{label}.csv"'})


# --------------------------------------------------------------- photos
@uploads_bp.get("/uploads/<name>")
def photo(name):
    if not re.match(r"^[\w.\-]+$", name):
        raise bad("Not found.", 404)
    try:
        obj = aws.client("s3").get_object(Bucket=aws.NAMES["bucket"], Key=f"receipts/{name}")
    except Exception:  # noqa: BLE001
        raise bad("Not found.", 404)
    return Response(obj["Body"].read(), mimetype=obj.get("ContentType", "image/jpeg"),
                    headers={"Cache-Control": "public, max-age=604800"})
