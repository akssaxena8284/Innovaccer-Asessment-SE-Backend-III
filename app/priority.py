"""Worklist order and the Today's 20 rules. No database and no clock."""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    boost: float = 1.5
    window_days: int = 30
    bilingual_managers: tuple | None = None  # None: the plan has not told us yet.


def open_count(record):
    return sum(gap["status"] == "open" for gap in record["gaps"])


def score(record, boost=1.0):
    """Risk tier first, then open gaps. There are three measures, so gaps never outrank a tier.

    The boost needs an open gap. A possibly closed gap does not count.
    """
    gaps = open_count(record)
    # Assumption: tier 4 is the highest risk. Unknown risk sorts last.
    return (10 * (record["risk_tier"] or 0) + gaps) * (boost if gaps else 1.0)


def rank(records, boost=1.0):
    """Highest score first. Ties: never contacted, then longest since contact, then ID."""
    return sorted(
        (r for r in records if r["contactable"] and r["gaps"]),
        key=lambda r: (-score(r, boost), r["last_contact_at"] or "", r["anchor"]),
    )


def days_left(as_of):
    """Days after as_of until the measure year ends on 31 December."""
    return (date(as_of.year, 12, 31) - as_of).days


def boost_for(settings, as_of):
    active = settings.enabled and days_left(as_of) < settings.window_days
    return settings.boost if active else 1.0


def next_action(record):
    if not record["phone"] or record["last_contact_outcome"] == "wrong_number":
        return "find_phone"
    return "call" if "phone" in record["channels"] else "text"


def dial_block(record):
    """Why a contactable member cannot have a dial slot, or None if we can phone them."""
    if "phone" not in record["channels"]:
        return "text_only"
    if not record["phone"]:
        return "no_valid_phone"
    return "wrong_number" if record["last_contact_outcome"] == "wrong_number" else None


def language_flag(record, settings):
    """Spanish-preferring members belong with a bilingual care manager. Flag, never reassign."""
    if (record["preferred_language"] or "").casefold() != "es":
        return None
    if settings.bilingual_managers is None:
        return "confirm_bilingual"
    known = record["care_manager"] in settings.bilingual_managers
    return None if known else "needs_bilingual_manager"
