from datetime import date

import pytest

from app.priority import Settings, boost_for, can_call, days_left, next_action, rank, score


def rec(anchor, tier=2, gaps=1, maybe=0, last=None, **extra):
    statuses = ["open"] * gaps + ["possibly_closed"] * maybe
    return {
        "anchor": anchor,
        "risk_tier": tier,
        "gaps": [{"measure": str(i), "status": s} for i, s in enumerate(statuses)],
        "last_contact_at": last,
        "contactable": True,
        **extra,
    }


def order(*records):
    return [r["anchor"] for r in rank(records)]


def test_risk_then_gaps_then_longest_since_contact():
    assert order(
        rec("low", tier=1, gaps=3),
        rec("recent", tier=4, gaps=2, last="2026-12-01T00:00:00Z"),
        rec("fewer", tier=4, gaps=1),
        rec("stale", tier=4, gaps=2, last="2026-08-01T00:00:00Z"),
        rec("never", tier=4, gaps=2),
    ) == ["never", "stale", "recent", "fewer", "low"]


def test_possibly_closed_gaps_do_not_raise_priority():
    assert order(rec("a", gaps=1, maybe=2), rec("b", gaps=2)) == ["b", "a"]


def test_suppressed_and_gapless_members_never_appear():
    assert order(rec("x", contactable=False), rec("y", gaps=0), rec("z")) == ["z"]


def test_unknown_risk_sorts_last_and_ties_are_stable():
    assert order(rec("b"), rec("u", tier=None), rec("a")) == ["a", "b", "u"]


def test_next_action():
    base = {"channels": ["phone", "sms"], "phone": "+1", "last_contact_outcome": "voicemail"}
    assert next_action(base) == "call"
    assert next_action({**base, "channels": ["sms"]}) == "text"
    assert next_action({**base, "phone": None}) == "find_phone"
    assert next_action({**base, "last_contact_outcome": "wrong_number"}) == "find_phone"


# --- Today's 20 -------------------------------------------------------------


def callable_rec(anchor, **changes):
    return rec(anchor, channels=["phone"], phone="+1", last_contact_outcome="voicemail") | changes


@pytest.mark.parametrize(
    ("day", "left", "active"),
    [
        ("2026-12-01", 30, False),
        ("2026-12-02", 29, True),
        ("2026-12-31", 0, True),
        ("2027-01-01", 364, False),
    ],
)
def test_boost_starts_when_fewer_than_30_days_remain(day, left, active):
    as_of = date.fromisoformat(day)
    assert days_left(as_of) == left
    assert boost_for(Settings(), as_of) == (1.5 if active else 1.0)


def test_boost_can_be_turned_off_or_changed():
    day = date(2026, 12, 28)
    assert boost_for(Settings(enabled=False), day) == 1.0
    assert boost_for(Settings(boost=2.0), day) == 2.0
    assert boost_for(Settings(window_days=3), day) == 1.0


def test_score_keeps_the_existing_order():
    records = [
        rec(f"{t}{g}{i}", tier=t, gaps=g, last=last)
        for t in (None, 1, 2, 3, 4)
        for g in (1, 2, 3)
        for i, last in enumerate((None, "2026-08-01T00:00:00Z", "2026-12-01T00:00:00Z"))
    ]
    old = sorted(
        records,
        key=lambda r: (
            -(r["risk_tier"] or 0),
            -len(r["gaps"]),
            r["last_contact_at"] or "",
            r["anchor"],
        ),
    )
    assert order(*reversed(records)) == [r["anchor"] for r in old]


def test_boost_lifts_open_gaps_above_possibly_closed_ones():
    maybe = rec("maybe", tier=3, gaps=0, maybe=1)
    still_open = rec("open", tier=2, gaps=3)
    assert [r["anchor"] for r in rank([maybe, still_open])] == ["maybe", "open"]
    assert [r["anchor"] for r in rank([maybe, still_open], boost=1.5)] == ["open", "maybe"]
    assert score(still_open, 1.5) == 1.5 * score(still_open)
    assert score(maybe, 1.5) == score(maybe)


def test_only_members_we_can_phone_are_callable():
    assert can_call(callable_rec("a"))
    assert not can_call(callable_rec("a", phone=None))
    assert not can_call(callable_rec("a", last_contact_outcome="wrong_number"))
    assert not can_call(callable_rec("a", channels=["sms"]))
    assert not can_call(callable_rec("a", contactable=False, channels=[]))
    assert not can_call(callable_rec("a", gaps=[]))
