from app.priority import next_action, rank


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
