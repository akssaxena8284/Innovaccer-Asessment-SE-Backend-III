import pytest

from app.validate import Rejected, clean_claim, clean_member, clean_phone
from tests.factories import SNAPSHOT, claim, member


def codes(result):
    return {code for code in result[1]}


@pytest.mark.parametrize("raw", ["", "N/A", "000-000-0000", "5550100", "(909) 555-01", None, 5])
def test_unusable_phones_become_null(raw):
    assert clean_phone(raw) is None


def test_good_phone_is_normalised():
    assert clean_phone("(909) 555-0121") == clean_phone("+1 909 555 0121") == "+19095550121"


def test_clean_record_has_no_warnings():
    assert clean_member(member(), SNAPSHOT)[1] == []


def test_bad_phone_keeps_the_member_with_a_warning():
    cleaned, warnings = clean_member(member(phone="N/A"), SNAPSHOT)
    assert cleaned["phone"] is None and warnings == ["phone_invalid"]


@pytest.mark.parametrize("bad", [None, "", "123", "SYN-M-12", 7])
def test_unusable_member_id_is_rejected(bad):
    with pytest.raises(Rejected, match="mbr_id_invalid"):
        clean_member(member(mbr_id=bad), SNAPSHOT)


def test_non_object_is_rejected():
    with pytest.raises(Rejected, match="not_an_object"):
        clean_member(["x"], SNAPSHOT)


def test_future_contact_time_is_flagged_and_cannot_be_used():
    cleaned, warnings = clean_member(member(last_contact_at="2027-05-01T00:00:00Z"), SNAPSHOT)
    assert cleaned["last_contact_at"] is None and "last_contact_at_future" in warnings


def test_contact_on_snapshot_day_is_not_future():
    cleaned, warnings = clean_member(member(last_contact_at="2026-12-15T23:59:00Z"), SNAPSHOT)
    assert cleaned["last_contact_at"] and warnings == []


def test_offsets_are_normalised_to_utc():
    cleaned, _ = clean_member(member(last_contact_at="2026-10-01T08:00:00-04:00"), SNAPSHOT)
    assert cleaned["last_contact_at"] == "2026-10-01T12:00:00Z"


@pytest.mark.parametrize("raw", [None, {}, {"do_not_contact": "true"}, {"do_not_contact": None}])
def test_unreadable_consent_fails_closed(raw):
    cleaned, warnings = clean_member(member(contact_prefs=raw), SNAPSHOT)
    assert cleaned["contact_prefs"]["do_not_contact"] is True
    assert "contact_prefs_invalid" in warnings


def test_unreadable_deceased_date_fails_closed():
    cleaned, warnings = clean_member(member(deceased_date="last week"), SNAPSHOT)
    assert cleaned["deceased"] is True and cleaned["deceased_date"] is None
    assert "deceased_date_invalid" in warnings


def test_bad_soft_fields_are_nulled_not_dropped():
    cleaned, warnings = clean_member(
        member(risk_tier=9, birth_year="1950", open_gaps=["CBP", "XYZ", "CBP"]), SNAPSHOT
    )
    assert cleaned["risk_tier"] is None and cleaned["birth_year"] is None
    assert cleaned["open_gaps"] == ["CBP"]
    assert {"risk_tier_invalid", "birth_year_invalid", "open_gaps_invalid"} == set(warnings)


def test_unreadable_gaps_are_unknown_not_closed():
    cleaned, warnings = clean_member(member(open_gaps="CBP"), SNAPSHOT)
    assert cleaned["open_gaps"] is None and warnings == ["open_gaps_invalid"]


def test_claim_service_date_after_received_date_is_flagged():
    cleaned, warnings = clean_claim(claim(service="2026-12-05", received="2026-12-01"))
    assert cleaned["service_date"] is None and warnings == ["service_date_future"]


def test_claim_without_code_is_rejected():
    with pytest.raises(Rejected, match="code_invalid"):
        clean_claim(claim(code=""))


def test_unstorable_characters_are_removed():
    cleaned, _ = clean_member(member(last_name="Te\0st\ud800 case"), SNAPSHOT)
    assert cleaned["last_name"] == "Test case"
