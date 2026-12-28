import itertools

from app.merge import Version, build
from app.validate import clean_claim, clean_member
from tests.factories import SNAPSHOT, claim, member, prefs


def v(raw, snapshot=SNAPSHOT):
    return Version(snapshot, clean_member(raw, snapshot)[0])


def golden(*versions, claims=(), decisions=None):
    return build(list(versions), [clean_claim(c)[0] for c in claims], decisions or {})


def only(result):
    assert len(result.golden) == 1
    return result.golden[0]


# --- matching ---------------------------------------------------------------


def test_nickname_duplicates_with_shared_contact_event_merge():
    result = golden(v(member(1)), v(member(2, first_name="Bill")))
    record = only(result)
    assert record["mbr_ids"] == ["SYN-M-000001", "SYN-M-000002"]
    assert record["first_name"] == "William"


def test_formal_name_wins_whichever_id_is_lower():
    result = golden(v(member(1, first_name="Bill")), v(member(2)))
    assert only(result)["first_name"] == "William"


def test_same_phone_different_people_do_not_merge():
    result = golden(v(member(1)), v(member(2, first_name="Walter")))
    assert len(result.golden) == 2 and result.reviews == []


def test_match_without_shared_contact_event_waits_for_review():
    other = member(2, first_name="Bill", last_contact_at="2026-09-01T00:00:00Z")
    result = golden(v(member(1)), v(other))
    assert len(result.golden) == 2
    assert [r.pair for r in result.reviews] == [("SYN-M-000001", "SYN-M-000002")]


def test_two_missing_phones_or_times_are_not_evidence():
    for blank in ({"phone": ""}, {"last_contact_at": None}):
        result = golden(v(member(1, **blank)), v(member(2, first_name="Bill", **blank)))
        assert len(result.golden) == 2 and len(result.reviews) == 1


def test_different_sex_or_birth_year_never_match():
    for change in ({"sex": "F"}, {"birth_year": 1951}, {"last_name": "Other"}):
        result = golden(v(member(1)), v(member(2, **change)))
        assert len(result.golden) == 2 and result.reviews == []


def test_merge_survives_a_later_contact_on_one_record():
    a, b = member(1), member(2, first_name="Bill")
    later = member(1, last_contact_at="2026-12-18T10:00:00Z", last_contact_outcome="reached")
    record = only(golden(v(a), v(b), v(later, "2026-12-20")))
    assert record["last_contact_outcome"] == "reached"


def test_split_decision_undoes_a_merge_and_link_decision_forces_one():
    pair = ("SYN-M-000001", "SYN-M-000002")
    a, b = v(member(1)), v(member(2, first_name="Bill"))
    split = golden(a, b, decisions={pair: "split"})
    assert len(split.golden) == 2 and split.reviews == []
    c = v(member(2, first_name="Bill", last_contact_at=None))
    assert len(golden(a, c, decisions={pair: "link"}).golden) == 1


def test_split_is_respected_through_a_third_record():
    versions = [v(member(1)), v(member(2, first_name="Bill")), v(member(3, first_name="Will"))]
    result = golden(*versions, decisions={("SYN-M-000001", "SYN-M-000002"): "split"})
    for record in result.golden:
        assert not {"SYN-M-000001", "SYN-M-000002"} <= set(record["mbr_ids"])


# --- survivorship -----------------------------------------------------------


def test_newest_contact_time_wins_not_arrival_or_snapshot():
    new = member(1, phone="(909) 555-0199", last_contact_at="2026-11-01T00:00:00Z")
    old = member(1, phone="(909) 555-0100", last_contact_at="2026-09-01T00:00:00Z")
    record = only(golden(v(new, "2026-12-15"), v(old, "2026-12-16")))
    assert record["phone"] == "+19095550199"
    assert record["provenance"]["phone"]["event_time"] == "2026-11-01T00:00:00Z"


def test_result_does_not_depend_on_arrival_order():
    versions = [
        v(member(1)),
        v(member(2, first_name="Bill", open_gaps=["EED"], care_manager="Brooks T.")),
        v(member(1, phone="(909) 555-0122", last_contact_at="2026-12-01T00:00:00Z"), "2026-12-16"),
        v(member(1, open_gaps=[]), "2026-12-01"),
    ]
    results = [golden(*order).golden for order in itertools.permutations(versions)]
    assert all(r == results[0] for r in results)


def test_missing_time_never_beats_a_dated_value():
    undated = member(2, first_name="Bill", last_contact_at=None, phone="(909) 555-0177")
    pair = ("SYN-M-000001", "SYN-M-000002")
    record = only(golden(v(member(1)), v(undated, "2026-12-16"), decisions={pair: "link"}))
    assert record["phone"] == "+19095550111"


def test_gaps_follow_the_newest_snapshot():
    record = only(golden(v(member(1), "2026-12-16"), v(member(1, open_gaps=["EED"]), "2026-12-15")))
    assert [g["measure"] for g in record["gaps"]] == ["CBP"]


def test_tied_conflicts_are_kept_visible():
    other = member(2, first_name="Bill", open_gaps=["CBP", "EED"], care_manager="Brooks T.")
    result = golden(v(member(1)), v(other))
    record = only(result)
    assert [g["measure"] for g in record["gaps"]] == ["CBP", "EED"]
    assert record["care_manager"] == "Alvarez R."
    assert {code for _, code in result.issues} == {"open_gaps_conflict", "care_manager_conflict"}


def test_each_gap_names_the_records_that_reported_it():
    other = member(2, first_name="Bill", open_gaps=["CBP", "EED"])
    record = only(golden(v(member(1)), v(other)))
    assert {g["measure"]: g["reported_by"] for g in record["gaps"]} == {
        "CBP": ["SYN-M-000001", "SYN-M-000002"],
        "EED": ["SYN-M-000002"],
    }


# --- consent and deceased ---------------------------------------------------


def test_opt_out_is_sticky_across_versions_and_duplicates():
    out = member(1, contact_prefs=prefs(dnc=True), last_contact_at="2026-01-01T00:00:00Z")
    later = member(1, last_contact_at="2026-12-01T00:00:00Z")
    assert only(golden(v(out, "2026-12-01"), v(later)))["do_not_contact"] is True
    dup = member(2, first_name="Bill", contact_prefs=prefs(dnc=True))
    assert only(golden(v(member(1)), v(dup)))["do_not_contact"] is True


def test_do_not_contact_overrides_channel_flags():
    record = only(golden(v(member(1, contact_prefs=prefs(dnc=True, phone=True)))))
    assert record["contactable"] is False and record["channels"] == []
    assert record["suppressed_by"] == ["do_not_contact"]


def test_deceased_member_is_suppressed():
    record = only(golden(v(member(1, deceased_date="2026-11-08")), v(member(1), "2026-12-16")))
    assert record["contactable"] is False and record["suppressed_by"] == ["deceased"]


def test_all_channels_off_is_suppressed():
    record = only(golden(v(member(1, contact_prefs=prefs(phone=False, sms=False)))))
    assert record["suppressed_by"] == ["no_allowed_channel"]


# --- claims -----------------------------------------------------------------


def test_matching_claim_marks_gap_possibly_closed_never_closed():
    record = only(golden(v(member(1, open_gaps=["EED", "CBP"])), claims=[claim(code="EED")]))
    assert {g["measure"]: g["status"] for g in record["gaps"]} == {
        "CBP": "open",
        "EED": "possibly_closed",
    }


def test_unrelated_and_undated_claims_change_no_gap():
    noise = [claim(code=c) for c in ("AWV", "FLU", "A1C-LAB", "CBP")]
    noise.append(claim(code="EED", service=None))
    record = only(golden(v(member(1, open_gaps=["EED", "CBP"])), claims=noise))
    assert {g["status"] for g in record["gaps"]} == {"open"}


def test_claim_on_a_duplicate_reaches_the_golden_record():
    versions = [
        v(member(n, open_gaps=["EED"], first_name=f)) for n, f in ((1, "Bill"), (2, "William"))
    ]
    record = only(golden(*versions, claims=[claim(2)]))
    assert record["gaps"][0]["status"] == "possibly_closed"


def test_claim_for_unknown_member_is_an_issue():
    assert ("SYN-M-000009", "claim_member_unknown") in golden(
        v(member(1)), claims=[claim(9)]
    ).issues
