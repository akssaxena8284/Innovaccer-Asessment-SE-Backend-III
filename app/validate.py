"""Field-level validation.

Only a record we cannot tie to a member is rejected. Any other bad field is nulled and
flagged, because dropping the whole record could also drop an opt-out. Consent and
deceased status fail closed: if we cannot read them, the member is not contacted.
"""

import re
from datetime import UTC, date, datetime, timedelta

MEASURES = ("CBP", "COL-E", "EED")
MEMBER_ID = re.compile(r"SYN-M-\d{6}")


class Rejected(ValueError):
    """The record cannot be used. The message is a reason code, never member data."""


def clean_phone(raw):
    digits = re.sub(r"\D", "", raw) if isinstance(raw, str) else ""
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    # North American area codes and exchanges never start with 0 or 1.
    return "+1" + digits if re.fullmatch(r"[2-9]\d{2}[2-9]\d{6}", digits) else None


def parse_date(raw):
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def parse_time(raw):
    try:
        parsed = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


def _text(raw):
    if not isinstance(raw, str):
        return None
    # NUL and lone surrogates are legal in JSON but Postgres cannot store them.
    storable = raw.replace("\0", "").encode("utf-8", "ignore").decode()
    return " ".join(storable.split()) or None


def _require_member_id(raw):
    if not isinstance(raw, dict):
        raise Rejected("not_an_object")
    value = raw.get("mbr_id")
    if not isinstance(value, str) or not MEMBER_ID.fullmatch(value):
        raise Rejected("mbr_id_invalid")
    return value


def clean_member(raw, snapshot_date):
    """Return (clean record, warning codes). Raise Rejected if there is no usable ID."""
    out = {"mbr_id": _require_member_id(raw)}
    warnings = []
    snapshot = date.fromisoformat(snapshot_date)

    for field in ("first_name", "last_name", "care_manager"):
        out[field] = _text(raw.get(field))
        if out[field] is None:
            warnings.append(f"{field}_missing")
    out["preferred_language"] = _text(raw.get("preferred_language"))
    out["last_contact_outcome"] = _text(raw.get("last_contact_outcome"))

    out["sex"] = raw.get("sex") if raw.get("sex") in ("F", "M") else None
    if out["sex"] is None:
        warnings.append("sex_invalid")

    year = raw.get("birth_year")
    out["birth_year"] = year if type(year) is int and 1900 <= year <= snapshot.year else None
    if out["birth_year"] is None:
        warnings.append("birth_year_invalid")

    tier = raw.get("risk_tier")
    out["risk_tier"] = tier if type(tier) is int and 1 <= tier <= 4 else None
    if out["risk_tier"] is None:
        warnings.append("risk_tier_invalid")

    out["phone"] = clean_phone(raw.get("phone"))
    if out["phone"] is None:
        warnings.append("phone_invalid")

    gaps = raw.get("open_gaps")
    known = [g for g in gaps if g in MEASURES] if isinstance(gaps, list) else []
    # None means "unreadable" and never wins a merge; [] is a real "no open gaps".
    out["open_gaps"] = sorted(set(known)) if isinstance(gaps, list) else None
    if not isinstance(gaps, list) or len(known) != len(gaps):
        warnings.append("open_gaps_invalid")

    out["last_contact_at"] = None
    if raw.get("last_contact_at") is not None:
        seen = parse_time(raw["last_contact_at"])
        if seen is None:
            warnings.append("last_contact_at_invalid")
        elif seen.date() >= snapshot + timedelta(days=1):
            # Compared with the snapshot, not the clock, so a replay gives the same answer.
            warnings.append("last_contact_at_future")
        else:
            out["last_contact_at"] = seen.isoformat().replace("+00:00", "Z")

    prefs = raw.get("contact_prefs")
    prefs = prefs if isinstance(prefs, dict) else {}
    dnc = prefs.get("do_not_contact")
    if not isinstance(dnc, bool):
        warnings.append("contact_prefs_invalid")
        dnc = True
    out["contact_prefs"] = {
        "phone": prefs.get("phone") is True,
        "sms": prefs.get("sms") is True,
        "do_not_contact": dnc,
    }

    died = raw.get("deceased_date")
    parsed = parse_date(died)
    out["deceased"] = died is not None
    out["deceased_date"] = parsed.isoformat() if parsed else None
    if died is not None and parsed is None:
        warnings.append("deceased_date_invalid")
    return out, warnings


def clean_claim(raw):
    out = {"mbr_id": _require_member_id(raw)}
    warnings = []
    out["code"] = _text(raw.get("code"))
    if out["code"] is None:
        raise Rejected("code_invalid")
    service, received = parse_date(raw.get("service_date")), parse_date(raw.get("received_date"))
    if service is None:
        warnings.append("service_date_invalid")
    elif received and service > received:
        warnings.append("service_date_future")
        service = None
    out["service_date"] = service.isoformat() if service else None
    out["received_date"] = received.isoformat() if received else None
    return out, warnings
