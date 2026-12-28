import io
import json
import logging

import pytest

from app import logs
from tests.factories import member, prefs
from tests.test_ingest import ingest


def test_health_needs_no_key(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").json() == {"status": "ready"}


@pytest.mark.parametrize(
    "path",
    ["/v1/members/SYN-M-000001", "/v1/worklist?care_manager=x", "/v1/admin/status", "/admin"],
)
def test_member_and_admin_routes_need_a_key(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-API-Key": "wrong"}).status_code == 401


def test_reader_cannot_ingest_or_administer(client, reader):
    assert client.post("/v1/ingest", json={"members": []}, headers=reader).status_code == 403
    assert client.get("/v1/admin/status", headers=reader).status_code == 403


def test_tenants_are_isolated(client, admin, beta):
    ingest(client, admin, member(1))
    golden_id = client.get("/v1/members/SYN-M-000001", headers=admin).json()["golden_id"]
    for ref in (golden_id, "SYN-M-000001"):
        assert client.get(f"/v1/members/{ref}", headers=beta).status_code == 404
    found = client.post("/v1/members/search", json={"last_name": "Testcase"}, headers=beta).json()
    assert found["total"] == 0
    assert client.get("/v1/worklist?care_manager=Alvarez R.", headers=beta).status_code == 404
    assert client.get("/v1/admin/status", headers=beta).json()["counts"]["golden_records"] == 0


def test_same_member_id_in_two_tenants_stays_separate(client, admin, beta):
    ingest(client, admin, member(1, risk_tier=1))
    ingest(client, beta, member(1, risk_tier=4))
    assert client.get("/v1/members/SYN-M-000001", headers=admin).json()["risk_tier"] == 1


def search(client, headers, **criteria):
    return client.post("/v1/members/search", json=criteria, headers=headers)


def test_search(client, reader, admin):
    ingest(client, admin, member(1), member(2, first_name="Bill"), member(3, last_name="Other"))
    assert search(client, reader, last_name="testCASE").json()["total"] == 1
    assert search(client, reader, first_name="bill", last_name="Testcase").json()["total"] == 1
    assert search(client, reader, phone="909-555-0111").json()["total"] == 2
    assert search(client, reader, mbr_id="SYN-M-000002").json()["total"] == 1
    assert search(client, reader, last_name="%").json()["total"] == 0
    assert search(client, reader).status_code == 422
    assert search(client, reader, phone="N/A").status_code == 422


def test_worklist_order_and_suppression_counts(client, admin, reader):
    ingest(
        client,
        admin,
        member(1, first_name="Ana", risk_tier=1),
        member(2, first_name="Leon", risk_tier=4),
        member(3, first_name="Rosa", risk_tier=4, contact_prefs=prefs(dnc=True)),
        member(4, first_name="Irene", deceased_date="2026-11-01"),
        member(5, first_name="Kenji", care_manager="Brooks T."),
    )
    body = client.get("/v1/worklist", params={"care_manager": "Alvarez R."}, headers=reader).json()
    assert [(i["rank"], i["first_name"]) for i in body["items"]] == [(1, "Leon"), (2, "Ana")]
    assert body["suppressed"] == {"deceased": 1, "do_not_contact": 1}
    second = client.get(
        "/v1/worklist",
        params={"care_manager": "Alvarez R.", "limit": 1, "offset": 1},
        headers=reader,
    ).json()
    assert second["total"] == 2 and second["items"][0]["rank"] == 2


def test_admin_page_shows_no_member_data(client, admin):
    ingest(
        client, admin, member(1, phone="N/A"), member(2, first_name="Bill"), member(3, mbr_id="Zq9")
    )
    response = client.get("/admin", auth=("admin", "alpha-admin"))
    assert response.status_code == 200 and "phone_invalid" in response.text
    for secret in ("Testcase", "William", "Bill", "SYN-M-", "Zq9", "555"):
        assert secret not in response.text


def test_logs_carry_no_member_data_even_on_errors(client, admin, monkeypatch):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logs.JsonFormatter())
    logging.getLogger().addHandler(handler)
    try:
        ingest(client, admin, member(1, phone="N/A"))
        client.get("/v1/members/SYN-M-000001", headers=admin)
        search(client, admin, last_name="Testcase")

        def boom(*_):
            raise RuntimeError("Testcase SYN-M-000001")

        monkeypatch.setattr("app.store.find_member", boom)
        assert client.get("/v1/members/SYN-M-000001", headers=admin).status_code == 500
    finally:
        logging.getLogger().removeHandler(handler)
    text = stream.getvalue()
    for secret in ("SYN-M-", "Testcase", "William", "555"):
        assert secret not in text
    lines = [json.loads(line) for line in text.splitlines()]
    assert any(line.get("route") == "/v1/members/{member_ref}" for line in lines)
    assert any(line.get("error_type") == "RuntimeError" for line in lines)


def test_metrics(client, admin):
    ingest(client, admin, member(1), "junk")
    text = client.get("/metrics").text
    assert "ingest_records_total" in text and "http_request_seconds" in text


def test_admin_page_times_are_really_utc():
    from datetime import datetime, timedelta, timezone

    from app.admin_page import _cell

    local = datetime(2026, 12, 28, 23, 0, tzinfo=timezone(timedelta(hours=8)))
    assert _cell(local) == "2026-12-28 15:00:00 UTC"


def test_status_page_can_be_opened_for_one_synthetic_tenant_only(client, admin, monkeypatch):
    ingest(client, admin, member(1))
    monkeypatch.setenv("PUBLIC_STATUS_TENANT", "alpha")
    assert "Ingest status: alpha" in client.get("/admin").text
    assert client.get("/", follow_redirects=False).headers["location"] == "/admin"
    assert client.get("/v1/admin/status").status_code == 401
    assert client.get("/admin", auth=("admin", "wrong")).status_code == 401
