"""Receipt categories and the keyword guesser used at ingest time."""
import re

CATEGORIES = ["components", "food", "travel", "printing", "supplies", "other"]

_RULES = [
    ("components", r"electronic|component|robu|sunrom|mouser|digi-?key|arduino|sensor|pcb|circuit|lcsc|evelta|\bic\b|resistor"),
    ("printing", r"print|xerox|photo\s*copy|flex|banner|poster|lamina"),
    ("food", r"cafe|café|restaurant|mess|canteen|bakery|pizza|swiggy|zomato|biryani|hotel|juice|tea|coffee|food|snack|sweets|dhaba"),
    ("travel", r"uber|\bola\b|rapido|bus|metro|train|irctc|cab|fuel|petrol|diesel|travel"),
    ("supplies", r"stationer|paper|hardware|tape|store|mart|general|bazaar|supermarket|amazon|flipkart|traders|enterprises"),
]


def guess_category(*texts):
    hay = " ".join(t for t in texts if t)
    for cat, pattern in _RULES:
        if re.search(pattern, hay, re.I):
            return cat
    return "other"
