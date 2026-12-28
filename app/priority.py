"""Worklist order. Every part of the sort key is a field the care manager can see."""


def open_count(record):
    return sum(gap["status"] == "open" for gap in record["gaps"])


def sort_key(record):
    return (
        -(record["risk_tier"] or 0),  # Assumption: tier 4 is the highest risk.
        -open_count(record),
        record["last_contact_at"] or "",  # Never contacted first, then longest ago.
        record["anchor"],
    )


def rank(records):
    return sorted((r for r in records if r["contactable"] and r["gaps"]), key=sort_key)


def next_action(record):
    if not record["phone"] or record["last_contact_outcome"] == "wrong_number":
        return "find_phone"
    return "call" if "phone" in record["channels"] else "text"
