"""Builders for synthetic records used across the tests."""

import copy

SNAPSHOT = "2026-12-15"

BASE = {
    "mbr_id": "SYN-M-000001",
    "first_name": "William",
    "last_name": "Testcase",
    "sex": "M",
    "birth_year": 1950,
    "preferred_language": "en",
    "phone": "(909) 555-0111",
    "care_manager": "Alvarez R.",
    "risk_tier": 2,
    "open_gaps": ["CBP"],
    "last_contact_at": "2026-10-01T12:00:00Z",
    "last_contact_outcome": "voicemail",
    "contact_prefs": {"phone": True, "sms": True, "do_not_contact": False},
    "deceased_date": None,
}


def member(n=1, **changes):
    record = copy.deepcopy(BASE)
    record["mbr_id"] = f"SYN-M-{n:06d}"
    record.update(changes)
    return record


def prefs(dnc=False, phone=True, sms=True):
    return {"phone": phone, "sms": sms, "do_not_contact": dnc}


def page(records, number=1, total=1, snapshot=SNAPSHOT):
    return {"snapshot_date": snapshot, "page": number, "total_pages": total, "data": records}


def claim(n=1, code="EED", service="2026-11-01", received="2026-12-01"):
    return {
        "mbr_id": f"SYN-M-{n:06d}",
        "code": code,
        "service_date": service,
        "received_date": received,
    }
