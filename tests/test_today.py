"""Today's 20, end to end."""

import pytest

from tests.factories import claim, member, prefs
from tests.test_ingest import export, ingest

LATE, EARLY = "2026-12-28", "2026-11-15"


def today(client, headers, **params):
    response = client.get("/v1/today", params={"as_of": LATE, **params}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def change(client, headers, **body):
    body = {"enabled": True, "boost": 1.5, "window_days": 30, **body}
    return client.put("/v1/admin/priority-settings", json=body, headers=headers)


def test_real_export(client, admin, reader):
    client.post("/v1/ingest", json=export(), headers=admin)
    body = today(client, reader)
    assert len(body["items"]) == 20 and body["callable"] == 74
    assert body["left_out"] == {"deceased": 3, "do_not_contact": 6, "needs_phone": 29}
    assert (body["days_left"], body["boost_active"], body["boost"]) == (3, True, 1.5)
    assert [i["rank"] for i in body["items"]] == list(range(1, 21))
    scores = [i["score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True)


def test_blocked_and_unreachable_members_never_appear(client, admin, reader):
    data = export()
    client.post("/v1/ingest", json=data, headers=admin)
    raw = {r["mbr_id"]: r for p in data["members"] for r in p["data"]}
    for manager in sorted({r["care_manager"] for r in raw.values()}):
        for item in today(client, reader, care_manager=manager)["items"]:
            found = client.get(f"/v1/members/{item['golden_id']}", headers=reader).json()
            for source in (raw[m] for m in found["mbr_ids"]):
                assert not source["contact_prefs"]["do_not_contact"]
                assert source["contact_prefs"]["phone"] and not source["deceased_date"]
                assert source["last_contact_outcome"] != "wrong_number"


def boost_cases(client, admin):
    ingest(
        client,
        admin,
        member(1, first_name="Ana", risk_tier=3, open_gaps=["EED"]),
        member(2, first_name="Leon", risk_tier=2, open_gaps=["CBP", "EED"]),
        claims=[claim(1, "EED")],
    )


def names(body):
    return [i["first_name"] for i in body["items"]]


def test_boost_applies_only_inside_the_window(client, admin, reader):
    boost_cases(client, admin)
    assert names(today(client, reader, as_of=EARLY)) == ["Ana", "Leon"]
    assert names(today(client, reader)) == ["Leon", "Ana"]


def test_flag_changes_the_very_next_response_without_a_redeploy(client, admin, reader):
    boost_cases(client, admin)
    assert names(today(client, reader)) == ["Leon", "Ana"]
    assert change(client, admin, enabled=False).status_code == 200
    off = today(client, reader)
    assert names(off) == ["Ana", "Leon"] and off["boost_active"] is False
    change(client, admin, boost=2)
    assert today(client, reader)["boost"] == 2


def test_new_opt_out_leaves_the_very_next_response(client, admin, reader):
    ingest(client, admin, member(1))
    assert len(today(client, reader)["items"]) == 1
    ingest(client, admin, member(1, contact_prefs=prefs(dnc=True)), snapshot="2026-12-16")
    assert today(client, reader)["items"] == []


def test_full_worklist_is_unchanged_by_the_boost(client, admin, reader):
    boost_cases(client, admin)
    body = client.get("/v1/worklist?care_manager=Alvarez R.", headers=reader).json()
    assert names(body) == ["Ana", "Leon"]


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
    assert today(client, beta)["items"] == []
    assert client.get("/v1/today?care_manager=Nobody", headers=admin).status_code == 404


@pytest.mark.parametrize("name", ["<script>alert(1)</script>", "Ana"])
def test_page_shows_the_same_members_escaped(client, admin, name):
    ingest(client, admin, member(1, first_name=name))
    page = client.get(f"/today?as_of={LATE}", auth=("team", "alpha-reader"))
    assert page.status_code == 200 and "Testcase" in page.text
    assert "3 days left" in page.text and "<script>" not in page.text
