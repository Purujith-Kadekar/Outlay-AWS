"""Demo data: three groups and a few months of receipts.

    python backend/seed.py              into whatever storage AWS_ENDPOINT_URL points at
    MOCK_AWS=1 SEED_DEMO=1 python backend/app.py     seeds the in-memory mock at startup
"""
from datetime import datetime, timezone

import db


def _day(months_ago, day):
    now = datetime.now(timezone.utc)
    total = now.year * 12 + now.month - 1 - months_ago
    return f"{total // 12:04d}-{total % 12 + 1:02d}-{day:02d}"


def run(force=False):
    if db.scan_receipts(["month"]) and not force:
        print("Storage already has receipts; pass --force to add demo data anyway.")
        return
    stamp = datetime.now(timezone.utc).isoformat()
    ids = {}
    for key, name, emoji, color, budget in [
        ("summit", "Tech Summit", "🎤", "#FFE14A", 25000),
        ("robo", "Robotics Club", "🤖", "#7AD7FF", 12000),
        ("hack", "Hack Night", "💻", "#FF7A59", None),
    ]:
        g = {"group_id": db.next_id("groups"), "name": name, "emoji": emoji, "color": color, "created_at": stamp}
        if budget:
            g["budget"] = budget
        db.put_group(g)
        ids[key] = g["group_id"]

    rows = [
        ("summit", "Sri Balaji Flex & Prints", 0, 3, 4200, "printing"), ("summit", "Mehta Caterers", 0, 8, 9650.5, "food"),
        ("summit", "Robu Electronics", 0, 9, 2380, "components"), ("summit", "Ola Cabs", 0, 11, 612, "travel"),
        ("summit", "Anand Stationers", 0, 5, 745.25, "supplies"), ("robo", "Sunrom Electronics", 0, 4, 3890, "components"),
        ("robo", "Evelta Robotics", 0, 12, 2150, "components"), ("hack", "Domino's Pizza", 0, 6, 1798, "food"),
        ("hack", "Cafe Coffee Day", 0, 6, 540, "food"), (None, "Campus Xerox", 0, 2, 86, "printing"),
        ("summit", "Mehta Caterers", 1, 21, 6100, "food"), ("summit", "Rapido", 1, 18, 244, "travel"),
        ("robo", "Robu Electronics", 1, 10, 5420.75, "components"), ("robo", "Anand Stationers", 1, 15, 390, "supplies"),
        ("hack", "Swiggy", 1, 27, 2210, "food"), (None, "Campus Xerox", 1, 7, 120, "printing"),
        ("robo", "Evelta Robotics", 2, 14, 4725, "components"), ("hack", "Zomato", 2, 22, 1640, "food"),
        ("summit", "Sri Balaji Flex & Prints", 2, 25, 1800, "printing"),
    ]
    for gkey, vendor, ago, day, amount, cat in rows:
        date = _day(ago, day)
        item = {"expense_id": db.next_id("receipts"), "group_key": ids.get(gkey, 0), "vendor": vendor, "date": date,
                "month": date[:7], "amount": amount, "currency": "INR", "category": cat, "note": "",
                "status": "ok", "flags": [], "created_at": stamp}
        if gkey:
            item["group_id"] = ids[gkey]
        db.put_receipt(item)
    print(f"Added 3 groups and {len(rows)} receipts.")


if __name__ == "__main__":
    import sys
    run(force="--force" in sys.argv)
