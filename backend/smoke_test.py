"""End-to-end check of the whole API with no Docker:

    pip install -r requirements.txt -r requirements-dev.txt
    MOCK_AWS=1 python smoke_test.py

Draws a fake receipt, uploads it, and exercises every route. Uses a real OCR
engine, so Tesseract (or EasyOCR) must be installed.
"""
import io
import os

os.environ["MOCK_AWS"] = "1"

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import app as backend  # noqa: E402

client = backend.app.test_client()
MONTH = "2026-12"


def receipt_png(lines):
    img = Image.new("RGB", (520, 90 + 46 * len(lines)), "white")
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=30)
    for i, line in enumerate(lines):
        d.text((24, 24 + i * 46), line, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def ok(resp, status=200):
    assert resp.status_code == status, (resp.status_code, resp.get_data(as_text=True)[:300])
    return resp.get_json() if resp.is_json else resp


def upload(buf, group_id=None):
    data = {"file": (buf, "r.png", "image/png")}
    if group_id:
        data["group_id"] = str(group_id)
    return client.post("/api/receipts/upload", data=data, content_type="multipart/form-data")


# --- groups
g = ok(client.post("/api/groups", json={"name": "Tech Summit", "emoji": "🎤", "color": "#FFE14A", "budget": "5000"}), 201)
assert g["id"] == 1 and g["budget"] == 5000, g
g2 = ok(client.post("/api/groups", json={"name": "Robotics", "budget": ""}), 201)
assert g2["id"] == 2 and g2["budget"] is None
assert ok(client.post("/api/groups", json={"name": " "}), 400) is not None
print("groups ok")

# --- upload a real image: S3 -> Lambda -> OCR -> DynamoDB
png = receipt_png(["ROBU ELECTRONICS", "Date: 14/12/2026", "Arduino Uno       1200.00", "Sensor kit         1180.00", "Total: Rs 2380.00"])
raw = png.getvalue()
r = ok(upload(io.BytesIO(raw), g["id"]), 201)
print("parsed:", {k: r[k] for k in ("vendor", "date", "amount", "category", "status", "flags")})
assert r["group_id"] == 1 and r["date"] == "2026-12-14", r
assert abs(r["amount"] - 2380) < 0.01, "OCR should read the total"
assert r["image_url"].startswith("/uploads/")
img = client.get(r["image_url"])
assert img.status_code == 200 and img.mimetype == "image/png"

dup = upload(io.BytesIO(raw), g["id"])
assert dup.status_code == 409 and dup.get_json()["receipt_id"] == r["id"], dup.get_json()
print("upload + duplicate guard ok")

# an unreadable photo is still saved, flagged for a human
blank = io.BytesIO()
Image.new("RGB", (300, 300), "white").save(blank, "PNG")
b = ok(upload(io.BytesIO(blank.getvalue())), 201)
assert b["status"] == "review" and "no_amount" in b["flags"] and b["group_id"] is None, b
print("blank photo flagged:", b["flags"])

# --- manual + edit
m = ok(client.post("/api/receipts", json={"vendor": "Mehta Caterers", "amount": "9650.5", "date": "2026-12-08", "category": "food", "group_id": 1}), 201)
assert m["amount"] == 9650.5 and m["group_name"] == "Tech Summit"
ok(client.post("/api/receipts", json={"vendor": "Xerox", "amount": 86, "date": "2026-11-02", "category": "printing"}), 201)
e = ok(client.patch(f"/api/receipts/{b['id']}", json={"vendor": "Campus Xerox", "amount": 120, "date": "2026-12-03", "category": "printing", "group_id": 2}))
assert e["status"] == "ok" and e["group_id"] == 2 and e["amount"] == 120, e
e = ok(client.patch(f"/api/receipts/{b['id']}", json={"group_id": None}))
assert e["group_id"] is None and e["group_name"] is None
assert client.patch(f"/api/receipts/{b['id']}", json={"date": "bad"}).status_code == 400
print("manual add + edit ok")

# --- lists + summary
lst = ok(client.get(f"/api/receipts?month={MONTH}"))
assert [x["id"] for x in lst][0] in (r["id"], m["id"]) and len(lst) == 3, len(lst)
assert len(ok(client.get(f"/api/receipts?month={MONTH}&group=none"))) == 1
assert len(ok(client.get("/api/receipts?group=1"))) == 2
assert len(ok(client.get("/api/receipts?q=mehta"))) == 1

s = ok(client.get(f"/api/summary?month={MONTH}"))
assert s["count"] == 3 and abs(s["total"] - (2380 + 9650.5 + 120)) < 0.01, s
assert s["groups"][0]["name"] == "Tech Summit" and abs(s["groups"][0]["total"] - 12030.5) < 0.01, s["groups"]
assert s["prev_total"] == 86, s["prev_total"]
assert {d["date"] for d in s["daily"]} == {"2026-12-14", "2026-12-08", "2026-12-03"}
print("summary ok:", s["total"], [(g["name"], g["total"]) for g in s["groups"]])

ms = ok(client.get("/api/months"))
assert [x["month"] for x in ms] == ["2026-12", "2026-11"], ms
gl = ok(client.get(f"/api/groups?month={MONTH}"))
tech = next(x for x in gl if x["id"] == 1)
assert tech["count"] == 2 and abs(tech["total"] - 12030.5) < 0.01 and abs(tech["month_total"] - 12030.5) < 0.01, tech
gd = ok(client.get("/api/groups/1"))
assert gd["by_month"] == [{"month": "2026-12", "total": 12030.5, "count": 2}], gd

csv = ok(client.get(f"/api/report.csv?month={MONTH}")).get_data(as_text=True)
assert csv.splitlines()[0].lstrip("\ufeff").startswith("Date,Vendor") and csv.strip().endswith("12150.50,"), csv
print("lists, months, groups, csv ok")

# --- deletes
ok(client.delete(f"/api/receipts/{m['id']}"))
assert client.get(f"/api/receipts?q=mehta").get_json() == []
ok(client.delete("/api/groups/1"))  # keep receipts: they become "No group"
left = ok(client.get(f"/api/receipts?month={MONTH}&group=none"))
assert [x["id"] for x in left].count(r["id"]) == 1 and left[0]["group_id"] is None
ok(client.delete(f"/api/receipts/{r['id']}"))
assert upload(io.BytesIO(raw)).status_code == 201, "a deleted receipt can be uploaded again"
assert client.get("/api/groups/1").status_code == 404
st = ok(client.get("/api/system/storage"))
assert st["s3"]["reachable"] and st["tables"]["receipts"]["status"] == "ACTIVE"
print("deletes + storage diagnostics ok")
# --- SNS alert when a group goes over budget (the Lambda publishes; capture it)
import lambda_function  # noqa: E402

sent = []
lambda_function._publish_alert = lambda subject, message: sent.append(subject)
tiny = ok(client.post("/api/groups", json={"name": "Tiny budget", "budget": 1000}), 201)
over = receipt_png(["PRINT HUB", "Date: 15/12/2026", "Total: Rs 2500.00"])
ok(upload(over, tiny["id"]), 201)
assert any("over budget" in x for x in sent), sent
print("SNS over-budget alert ok:", sent)
print("\nALL GOOD")
