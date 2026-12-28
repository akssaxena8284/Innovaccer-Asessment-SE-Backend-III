"""One ingest: check the envelope, store new versions, rebuild golden records, all or nothing."""

import logging

from app import logs, store
from app.merge import build
from app.validate import Rejected, clean_claim, clean_member, parse_date


class BadEnvelope(ValueError):
    """The payload is not a page of records, so nothing from it was stored."""


def _check_pages(pages):
    """Return the page numbers that should exist but were not sent."""
    by_snapshot = {}
    for page in pages:
        if not isinstance(page.get("data"), list):
            raise BadEnvelope("member page has no data list")
        if parse_date(page.get("snapshot_date")) is None:
            raise BadEnvelope("member page has no valid snapshot_date")
        number, total = page.get("page"), page.get("total_pages")
        if type(number) is not int or type(total) is not int or not 1 <= number <= total <= 100_000:
            raise BadEnvelope("member page has invalid page numbers")
        seen = by_snapshot.setdefault(page["snapshot_date"], {"total": 0, "seen": set()})
        seen["total"] = max(seen["total"], total)
        seen["seen"].add(number)
    return sorted(
        {n for s in by_snapshot.values() for n in set(range(1, s["total"] + 1)) - s["seen"]}
    )


def _read(pages, claims):
    accepted, rejected = [], []
    for page in pages:
        snapshot = page["snapshot_date"]
        for raw in page["data"]:
            try:
                clean, warnings = clean_member(raw, snapshot)
                accepted.append(("members", clean["mbr_id"], snapshot, raw, clean, warnings))
            except Rejected as reason:
                rejected.append(("members", raw, str(reason)))
    for raw in claims:
        try:
            clean, warnings = clean_claim(raw)
            # Claims carry no ID of their own. The key ignores received_date so a resend matches.
            key = f"{clean['mbr_id']}|{clean['code']}|{raw.get('service_date')}"
            accepted.append(("claims", key, clean["received_date"] or "", raw, clean, warnings))
        except Rejected as reason:
            rejected.append(("claims", raw, str(reason)))
    return accepted, rejected


def rebuild(conn, tenant):
    versions, claims, decisions, warnings = store.load_inputs(conn, tenant)
    result = build(versions, claims, decisions)
    changed = store.save_golden(conn, tenant, result.golden)
    store.save_issues(
        conn, tenant, warnings + [("merge", key, code) for key, code in result.issues]
    )
    matches = {r.pair: ("auto_merge", r.evidence) for r in result.auto_links}
    matches |= {r.pair: ("review", r.evidence) for r in result.reviews}
    store.save_matches(conn, tenant, matches)
    return changed


def ingest(tenant, pages, claims):
    missing = _check_pages(pages)
    accepted, rejected = _read(pages, claims)
    run_id = store.start_run(tenant)
    try:
        with store.pool().connection() as conn:
            store.lock_tenant(conn, tenant)
            inserted = store.add_versions(conn, tenant, run_id, accepted)
            store.add_rejects(conn, tenant, run_id, rejected)
            summary = {
                "received": len(accepted) + len(rejected),
                "inserted": inserted,
                "unchanged": len(accepted) - inserted,
                "rejected": len(rejected),
                "golden_changed": rebuild(conn, tenant),
                "missing_pages": missing[:100],
            }
            status = "incomplete" if missing else "complete"
            store.finish_run(conn, tenant, run_id, status, summary)
    except Exception as error:
        logs.event(
            "ingest_failed",
            logging.ERROR,
            tenant=tenant,
            run_id=str(run_id),
            error_type=type(error).__name__,
        )
        with store.pool().connection() as conn:
            store.finish_run(conn, tenant, run_id, "failed", {"error_type": type(error).__name__})
        raise
    logs.event(f"ingest_{status}", tenant=tenant, run_id=str(run_id), **summary)
    return {"run_id": str(run_id), "status": status, **summary}


def decide(tenant, public_ids, choice, actor, reason):
    """Record a reviewer's link or split and rebuild. Return False if the pair is unknown."""
    with store.pool().connection() as conn:
        store.lock_tenant(conn, tenant)
        pair = store.resolve_pair(conn, tenant, public_ids)
        if pair is None:
            return False
        store.save_decision(conn, tenant, pair, choice, actor, reason)
        rebuild(conn, tenant)
    return True
