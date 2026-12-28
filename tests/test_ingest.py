"""Integration tests against a real Postgres."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app import store
from tests.factories import claim, member, page, prefs

DATA = Path(__file__).parent.parent / "data"


def export():
    def load(name):
        return json.loads((DATA / name).read_text())

    return {
        "members": [load("members_page_1.json"), load("members_page_2.json")],
        "claims": load("recent_claims.json"),
    }


def ingest(client, headers, *records, claims=None, **page_args):
    body = {"members": [page(list(records), **page_args)] if records else []}
    if claims:
        body["claims"] = {"data": claims}
    response = client.post("/v1/ingest", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def dump(
    tables=("golden_record", "issue", "reject", "source_version", "match_state", "merge_audit"),
):
    with store.pool().connection() as conn:
        return {
            t: conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2, 3, 4").fetchall() for t in tables
        }


def test_real_export_counts(client, admin):
    run = client.post("/v1/ingest", json=export(), headers=admin).json()
    assert run["status"] == "complete"
    assert (run["received"], run["inserted"], run["rejected"]) == (119, 119, 0)
    status = client.get("/v1/admin/status", headers=admin).json()
    assert status["counts"] == {
        "source_members": 115,
        "golden_records": 112,
        "do_not_contact": 6,
        "deceased": 3,
        "contactable": 103,
        "rejects": 0,
        "open_issues": 7,
        "pending_reviews": 0,
    }


def test_replay_changes_no_row_at_all(client, admin):
    client.post("/v1/ingest", json=export(), headers=admin)
    before = dump()
    again = client.post("/v1/ingest", json=export(), headers=admin).json()
    assert (again["inserted"], again["unchanged"], again["golden_changed"]) == (0, 119, 0)
    assert dump() == before


def test_page_order_does_not_change_the_result(client, admin, beta):
    first, second = export(), export()
    second["members"].reverse()
    second["members"][1]["data"].reverse()
    client.post("/v1/ingest", json=first, headers=admin)
    client.post("/v1/ingest", json=second, headers=beta)
    with store.pool().connection() as conn:
        rows = conn.execute("SELECT tenant_id, data FROM golden_record ORDER BY anchor").fetchall()
    assert [d for t, d in rows if t == "alpha"] == [d for t, d in rows if t == "beta"]


def test_no_suppressed_member_reaches_any_worklist(client, admin):
    data = export()
    client.post("/v1/ingest", json=data, headers=admin)
    raw = [r for p in data["members"] for r in p["data"]]
    blocked = {
        r["mbr_id"] for r in raw if r["contact_prefs"]["do_not_contact"] or r["deceased_date"]
    }
    queued = set()
    for manager in {r["care_manager"] for r in raw}:
        body = client.get(
            "/v1/worklist", params={"care_manager": manager, "limit": 200}, headers=admin
        ).json()
        for item in body["items"]:
            queued |= set(
                client.get(f"/v1/members/{item['golden_id']}", headers=admin).json()["mbr_ids"]
            )
    assert len(blocked) == 9 and not blocked & queued
    assert len(queued) == 115 - 9


def test_missing_page_is_reported_as_incomplete(client, admin):
    run = ingest(client, admin, member(1), number=1, total=2)
    assert run["status"] == "incomplete" and run["missing_pages"] == [2]


def test_late_older_snapshot_cannot_overwrite(client, admin):
    ingest(client, admin, member(1, risk_tier=4), snapshot="2026-12-15")
    run = ingest(client, admin, member(1, risk_tier=1), snapshot="2026-12-01")
    assert run["inserted"] == 1 and run["golden_changed"] == 0


def test_value_that_reverts_in_a_newer_snapshot_wins(client, admin):
    for snapshot, tier in (("2026-12-01", 1), ("2026-12-02", 4), ("2026-12-03", 1)):
        ingest(client, admin, member(1, risk_tier=tier), snapshot=snapshot)
    assert client.get("/v1/members/SYN-M-000001", headers=admin).json()["risk_tier"] == 1


def test_rejects_are_kept_once_and_do_not_block_the_batch(client, admin):
    for _ in range(2):
        run = ingest(client, admin, member(1), member(2, mbr_id="bad"), "junk")
        assert run["rejected"] == 2
    status = client.get("/v1/admin/status", headers=admin).json()
    assert status["counts"]["rejects"] == 2 and status["counts"]["golden_records"] == 1


def test_issue_resolves_when_the_source_is_fixed(client, admin):
    def open_issues():
        return client.get("/v1/admin/status", headers=admin).json()["counts"]["open_issues"]

    ingest(client, admin, member(1, phone="N/A"), snapshot="2026-12-15")
    assert open_issues() == 1
    ingest(client, admin, member(1), snapshot="2026-12-16")
    assert open_issues() == 0


def test_claim_before_member_attaches_later(client, admin):
    ingest(client, admin, claims=[claim(1, "EED")])
    ingest(client, admin, member(1, open_gaps=["EED"]))
    gaps = client.get("/v1/members/SYN-M-000001", headers=admin).json()["gaps"]
    assert gaps[0]["status"] == "possibly_closed"


@pytest.mark.parametrize(
    "body",
    [
        {"members": [{"page": 1, "total_pages": 1, "data": []}]},
        {"members": [{**page([]), "snapshot_date": "yesterday"}]},
        {"members": [{**page([]), "data": {}}]},
        {},
    ],
)
def test_malformed_envelope_is_refused_whole(client, admin, body):
    assert client.post("/v1/ingest", json=body, headers=admin).status_code == 422
    assert dump()["source_version"] == []


def test_split_undoes_merge_survives_replay_and_is_audited(client, admin):
    records = [member(1), member(2, first_name="Bill", contact_prefs=prefs(dnc=True))]
    ingest(client, admin, *records)
    merged = client.get("/v1/members/SYN-M-000001", headers=admin).json()
    assert merged["contactable"] is False
    link = client.get("/v1/admin/status", headers=admin).json()["auto_merges"][0]
    body = {"pair": link["pair"], "choice": "split", "reason": "different people"}
    assert client.post("/v1/admin/match-decisions", json=body, headers=admin).status_code == 200
    ingest(client, admin, *records)
    one = client.get("/v1/members/SYN-M-000001", headers=admin).json()
    two = client.get("/v1/members/SYN-M-000002", headers=admin).json()
    assert one["golden_id"] != two["golden_id"]
    assert one["contactable"] is True and two["contactable"] is False
    with store.pool().connection() as conn:
        events = conn.execute("SELECT event FROM merge_audit ORDER BY id").fetchall()
    assert [e for (e,) in events] == ["auto_merge", "split", "auto_merge_removed"]


def test_bookmarked_id_still_works_after_a_merge(client, admin):
    ingest(client, admin, member(2))
    bookmark = client.get("/v1/members/SYN-M-000002", headers=admin).json()["golden_id"]
    ingest(client, admin, member(1, first_name="Bill"))
    found = client.get(f"/v1/members/{bookmark}", headers=admin).json()
    assert found["mbr_ids"] == ["SYN-M-000001", "SYN-M-000002"]


def test_concurrent_identical_ingests_store_everything_once(client, admin):
    with ThreadPoolExecutor(4) as workers:
        runs = list(
            workers.map(
                lambda _: client.post("/v1/ingest", json=export(), headers=admin).json(), range(4)
            )
        )
    assert sorted(r["inserted"] for r in runs) == [0, 0, 0, 119]
    assert len(dump()["golden_record"]) == 112


def test_failure_midway_leaves_nothing_behind_and_retry_works(client, admin, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr("app.store.save_issues", lambda *_: 1 / 0)
        response = client.post("/v1/ingest", json=export(), headers=admin)
        assert response.status_code == 500
    assert dump()["source_version"] == [] and dump()["golden_record"] == []
    runs = client.get("/v1/admin/status", headers=admin).json()["runs"]
    assert runs[0]["status"] == "failed"
    assert client.post("/v1/ingest", json=export(), headers=admin).json()["inserted"] == 119
