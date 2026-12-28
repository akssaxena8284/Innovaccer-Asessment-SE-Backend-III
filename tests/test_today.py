"""Today's 20, end to end. Rachel's rule: 20 per care manager."""

import pytest

from tests.factories import claim, member, prefs
from tests.test_ingest import export, ingest

LATE, EARLY = "2026-12-28", "2026-11-15"
MANAGER = "Alvarez R."


def today(client, headers, **params):
    response = client.get("/v1/today", params={"as_of": LATE, **params}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def one(client, headers, **params):
    lists = today(client, headers, care_manager=MANAGER, **params)["lists"]
    assert len(lists) == 1
    return lists[0]


def change(client, headers, **body):
    body = {"enabled": True, "boost": 1.5, "window_days": 30, **body}
    return client.put("/v1/admin/priority-settings", json=body, headers=headers)


def names(group):
    return [i["first_name"] for i in group["items"]]


def test_real_export_accounts_for_every_golden_record(client, admin, reader):
    client.post("/v1/ingest", json=export(), headers=admin)
    body = today(client, reader)
    assert (body["days_left"], body["boost_active"], body["boost"]) == (3, True, 1.5)
    lists = body["lists"]
    assert [g["care_manager"] for g in lists] == sorted(g["care_manager"] for g in lists)
    assert len(lists) == 6
    assert sum(g["callable"] for g in lists) == 74
    assert sum(g["alternate_channel_total"] for g in lists) == 29
    assert sum(sum(g["left_out"].values()) for g in lists) == 9
    for group in lists:
        assert len(group["items"]) == min(20, group["callable"])
        assert [i["rank"] for i in group["items"]] == list(range(1, len(group["items"]) + 1))


def test_real_export_order_is_not_moved_by_the_flat_boost(client, admin, reader):
    """Every callable member has an open gap today. The change note tells leadership this."""
    client.post("/v1/ingest", json=export(), headers=admin)

    def ids(body):
        return [[i["golden_id"] for i in g["items"]] for g in body["lists"]]

    assert ids(today(client, reader)) == ids(today(client, reader, as_of=EARLY))


def test_blocked_duplicate_and_unreachable_members_never_get_a_dial_slot(client, admin, reader):
    data = export()
    client.post("/v1/ingest", json=data, headers=admin)
    raw = {r["mbr_id"]: r for p in data["members"] for r in p["data"]}
    seen = []
    for group in today(client, reader)["lists"]:
        for item in group["items"] + group["alternate_channel"]:
            found = client.get(f"/v1/members/{item['golden_id']}", headers=reader).json()
            seen += found["mbr_ids"]
            assert not any(
                raw[m]["contact_prefs"]["do_not_contact"] or raw[m]["deceased_date"]
                for m in found["mbr_ids"]
            )
        for item in group["items"]:
            assert item["phone"] and item["last_contact_outcome"] != "wrong_number"
    assert len(seen) == len(set(seen)) == 115 - 9


def test_each_care_manager_gets_at_most_20(client, admin, reader):
    first = [member(n, last_name=f"A{n}") for n in range(1, 26)]
    second = [member(n, last_name=f"B{n}", care_manager="Brooks T.") for n in range(31, 34)]
    ingest(client, admin, *first, *second)
    lists = today(client, reader)["lists"]
    assert [(g["care_manager"], len(g["items"]), g["callable"]) for g in lists] == [
        (MANAGER, 20, 25),
        ("Brooks T.", 3, 3),
    ]


def test_members_without_a_working_phone_are_flagged_not_dropped(client, admin, reader):
    ingest(
        client,
        admin,
        member(1, first_name="Ana", phone="N/A"),
        member(2, first_name="Leon", last_contact_outcome="wrong_number"),
        member(3, first_name="Rosa", contact_prefs=prefs(phone=False)),
        member(4, first_name="Irene"),
    )
    group = one(client, reader)
    assert names(group) == ["Irene"]
    assert {i["first_name"]: i["reason"] for i in group["alternate_channel"]} == {
        "Ana": "no_valid_phone",
        "Leon": "wrong_number",
        "Rosa": "text_only",
    }


def boost_cases(client, admin):
    ingest(
        client,
        admin,
        member(1, first_name="Ana", risk_tier=3, open_gaps=["EED"]),
        member(2, first_name="Leon", risk_tier=2, open_gaps=["CBP", "EED"]),
        claims=[claim(1, "EED")],
    )


def test_boost_applies_only_inside_the_window(client, admin, reader):
    boost_cases(client, admin)
    assert names(one(client, reader, as_of=EARLY)) == ["Ana", "Leon"]
    assert names(one(client, reader)) == ["Leon", "Ana"]


def test_flag_changes_the_very_next_response_without_a_redeploy(client, admin, reader):
    boost_cases(client, admin)
    assert names(one(client, reader)) == ["Leon", "Ana"]
    assert change(client, admin, enabled=False).status_code == 200
    assert names(one(client, reader)) == ["Ana", "Leon"]
    assert today(client, reader)["boost_active"] is False
    change(client, admin, boost=2)
    assert today(client, reader)["boost"] == 2


def test_new_opt_out_leaves_the_very_next_response(client, admin, reader):
    ingest(client, admin, member(1))
    assert len(one(client, reader)["items"]) == 1
    ingest(client, admin, member(1, contact_prefs=prefs(dnc=True)), snapshot="2026-12-16")
    group = one(client, reader)
    assert group["items"] == group["alternate_channel"] == []
    assert group["left_out"] == {"do_not_contact": 1}


def test_full_worklist_is_unchanged_by_the_boost(client, admin, reader):
    boost_cases(client, admin)
    body = client.get("/v1/worklist?care_manager=Alvarez R.", headers=reader).json()
    assert names(body) == ["Ana", "Leon"]


def test_spanish_members_are_flagged_until_they_sit_with_a_bilingual_manager(client, admin, reader):
    ingest(client, admin, member(1, preferred_language="es"), member(2, last_name="Other"))

    def flags():
        return {i["preferred_language"]: i["language_flag"] for i in one(client, reader)["items"]}

    assert flags() == {"es": "confirm_bilingual", "en": None}
    change(client, admin, bilingual_managers=["Brooks T."])
    assert flags() == {"es": "needs_bilingual_manager", "en": None}
    change(client, admin, bilingual_managers=[MANAGER])
    assert flags() == {"es": None, "en": None}


def test_settings_are_per_tenant_admin_only_and_validated(client, admin, reader, beta):
    ingest(client, beta, member(1))
    assert change(client, reader).status_code == 403
    change(client, admin, boost=3)
    assert today(client, beta)["boost"] == 1.5
    for bad in ({"boost": 0.5}, {"boost": 99}, {"boost": "NaN"}, {"window_days": -1}):
        assert change(client, admin, **bad).status_code == 422
    history = client.get("/v1/admin/priority-settings", headers=admin).json()
    assert history["current"]["boost"] == 3 and history["history"][0]["actor"].startswith("admin-")


def test_today_needs_a_key_and_stays_inside_the_tenant(client, admin, beta):
    ingest(client, admin, member(1))
    assert client.get("/v1/today").status_code == 401
    assert client.get("/today").status_code == 401
    assert today(client, beta)["lists"] == []
    assert client.get("/v1/today?care_manager=Nobody", headers=admin).status_code == 404


@pytest.mark.parametrize("name", ["<script>alert(1)</script>", "Ana"])
def test_page_shows_the_same_members_escaped(client, admin, name):
    ingest(client, admin, member(1, first_name=name), member(2, last_name="Nophone", phone=""))
    page = client.get(f"/today?as_of={LATE}", auth=("team", "alpha-reader"))
    assert page.status_code == 200 and "Testcase" in page.text and "Nophone" in page.text
    assert "3 days left" in page.text and "<script>" not in page.text


def test_page_explains_a_short_list_and_only_a_short_list(client, admin):
    def text():
        return client.get(f"/today?as_of={LATE}", auth=("team", "alpha-reader")).text

    ingest(client, admin, *[member(n, last_name=f"A{n}") for n in range(1, 4)])
    assert "Fewer than 20 because these are all the members who can be phoned today." in text()
    ingest(client, admin, *[member(n, last_name=f"A{n}") for n in range(4, 25)])
    assert "Fewer than 20" not in text()
