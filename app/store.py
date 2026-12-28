"""All SQL lives here, and every function takes the tenant first."""

import hashlib
import json
import os
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Json, Jsonb
from psycopg_pool import ConnectionPool

from app.merge import Version, formal_names

_pool = None


def open_pool():
    global _pool
    _pool = ConnectionPool(
        os.environ["DATABASE_URL"], min_size=1, max_size=10, timeout=5, open=True
    )
    with _pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(1)")  # Two instances may start together.
        conn.execute((Path(__file__).parent / "schema.sql").read_text())


def close_pool():
    _pool.close()


def pool():
    return _pool


def content_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def lock_tenant(conn, tenant):
    """One writer per tenant until the transaction ends. Readers are not blocked."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 2))", (tenant,))


# --- ingest runs ------------------------------------------------------------


def start_run(tenant):
    with _pool.connection() as conn:
        return conn.execute(
            "INSERT INTO ingest_run (tenant_id, status) VALUES (%s, 'running') RETURNING run_id",
            (tenant,),
        ).fetchone()[0]


def finish_run(conn, tenant, run_id, status, summary):
    conn.execute(
        "UPDATE ingest_run SET status = %s, summary = %s, finished_at = now()"
        " WHERE tenant_id = %s AND run_id = %s",
        (status, Jsonb(summary), tenant, run_id),
    )


def _insert_many(conn, sql, rows):
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(sql, rows)
        return cur.rowcount


def add_versions(conn, tenant, run_id, rows):
    """rows: (feed, record_key, snapshot_date, raw, clean, warnings). Return how many were new."""
    return _insert_many(
        conn,
        "INSERT INTO source_version (tenant_id, feed, record_key, snapshot_date, content_hash,"
        " raw, clean, warnings, first_run_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT DO NOTHING",
        [
            (tenant, feed, key, snap, content_hash(raw), Json(raw), Json(clean), warnings, run_id)
            for feed, key, snap, raw, clean, warnings in rows
        ],
    )


def add_rejects(conn, tenant, run_id, rows):
    _insert_many(
        conn,
        "INSERT INTO reject (tenant_id, feed, content_hash, reason, raw, first_run_id)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        [
            (tenant, feed, content_hash(raw), reason, Json(raw), run_id)
            for feed, raw, reason in rows
        ],
    )


# --- merge inputs and outputs -----------------------------------------------


def load_inputs(conn, tenant):
    rows = conn.execute(
        "SELECT feed, record_key, snapshot_date, clean, warnings FROM source_version"
        " WHERE tenant_id = %s ORDER BY feed, record_key, snapshot_date, content_hash",
        (tenant,),
    ).fetchall()
    versions = [Version(snap, clean) for feed, _, snap, clean, _ in rows if feed == "members"]
    claims = [clean for feed, _, _, clean, _ in rows if feed == "claims"]
    # Rows are sorted by snapshot, so the last one per record is its current version.
    current = {(feed, key): warnings for feed, key, _, _, warnings in rows}
    warnings = [(feed, key, code) for (feed, key), codes in current.items() for code in codes]
    decisions = {
        (a, b): choice
        for a, b, choice in conn.execute(
            "SELECT left_id, right_id, choice FROM match_decision WHERE tenant_id = %s", (tenant,)
        )
    }
    return versions, claims, decisions, warnings


def save_golden(conn, tenant, golden):
    """Write only records whose content changed, so a replay touches nothing."""
    before = dict(
        conn.execute(
            "SELECT anchor, data FROM golden_record WHERE tenant_id = %s", (tenant,)
        ).fetchall()
    )
    changed = [g for g in golden if before.get(g["anchor"]) != g]
    gone = sorted(before.keys() - {g["anchor"] for g in golden})
    _insert_many(
        conn,
        "INSERT INTO golden_record (tenant_id, anchor, data, last_name_key, first_name_keys, phone,"
        " birth_year, care_manager) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (tenant_id, anchor) DO UPDATE SET data = excluded.data,"
        " last_name_key = excluded.last_name_key, first_name_keys = excluded.first_name_keys,"
        " phone = excluded.phone, birth_year = excluded.birth_year,"
        " care_manager = excluded.care_manager, version = golden_record.version + 1,"
        " updated_at = now()",
        [
            (
                tenant,
                g["anchor"],
                Jsonb(g),
                (g["last_name"] or "").casefold() or None,
                sorted(formal_names(g["first_name"] or "")),
                g["phone"],
                g["birth_year"],
                g["care_manager"],
            )
            for g in changed
        ],
    )
    conn.execute(
        "DELETE FROM golden_record WHERE tenant_id = %s AND anchor = ANY(%s)", (tenant, gone)
    )
    _insert_many(
        conn,
        "INSERT INTO member_identity (tenant_id, mbr_id, anchor) VALUES (%s, %s, %s)"
        " ON CONFLICT (tenant_id, mbr_id) DO UPDATE SET anchor = excluded.anchor"
        " WHERE member_identity.anchor <> excluded.anchor",
        [(tenant, mbr_id, g["anchor"]) for g in changed for mbr_id in g["mbr_ids"]],
    )
    if changed or gone:
        # Without fresh statistics, reads right after a bulk load get a nested-loop plan that
        # took 110 s for one caseload in the 97,000-member load test.
        conn.execute("ANALYZE golden_record, member_identity")
    return len(changed) + len(gone)


def save_issues(conn, tenant, issues):
    wanted = set(issues)
    existing = {
        (feed, key, code): resolved
        for feed, key, code, resolved in conn.execute(
            "SELECT feed, record_key, code, resolved_at FROM issue WHERE tenant_id = %s", (tenant,)
        )
    }
    where = " WHERE tenant_id = %s AND feed = %s AND record_key = %s AND code = %s"
    _insert_many(
        conn,
        "INSERT INTO issue (tenant_id, feed, record_key, code) VALUES (%s, %s, %s, %s)",
        [(tenant, *i) for i in sorted(wanted - existing.keys())],
    )
    _insert_many(
        conn,
        "UPDATE issue SET resolved_at = NULL, first_seen = now()" + where,
        [(tenant, *i) for i in sorted(wanted) if existing.get(i)],
    )
    _insert_many(
        conn,
        "UPDATE issue SET resolved_at = now()" + where,
        [(tenant, *i) for i, resolved in existing.items() if i not in wanted and not resolved],
    )


def save_matches(conn, tenant, wanted):
    """wanted: {(left, right): (state, evidence)}. Every change of state is audited."""
    existing = {
        (a, b): (state, evidence)
        for a, b, state, evidence in conn.execute(
            "SELECT left_id, right_id, state, evidence FROM match_state WHERE tenant_id = %s",
            (tenant,),
        )
    }
    changed = [(p, *wanted[p]) for p in sorted(wanted) if existing.get(p) != wanted[p]]
    gone = [(p, *existing[p]) for p in sorted(existing.keys() - wanted.keys())]
    _insert_many(
        conn,
        "INSERT INTO match_state (tenant_id, left_id, right_id, state, evidence)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, left_id, right_id)"
        " DO UPDATE SET state = excluded.state, evidence = excluded.evidence",
        [(tenant, *pair, state, evidence) for pair, state, evidence in changed],
    )
    _insert_many(
        conn,
        "DELETE FROM match_state WHERE tenant_id = %s AND left_id = %s AND right_id = %s",
        [(tenant, *pair) for pair, _, _ in gone],
    )
    for pair, state, evidence in changed:
        audit(conn, tenant, pair, state, evidence, "system")
    for pair, state, evidence in gone:
        audit(conn, tenant, pair, f"{state}_removed", evidence, "system")


def audit(conn, tenant, pair, event, evidence, actor, reason=None):
    conn.execute(
        "INSERT INTO merge_audit (tenant_id, left_id, right_id, event, evidence, actor, reason)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (tenant, *pair, event, evidence, actor, reason),
    )


def save_decision(conn, tenant, pair, choice, actor, reason):
    conn.execute(
        "INSERT INTO match_decision (tenant_id, left_id, right_id, choice) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (tenant_id, left_id, right_id) DO UPDATE SET choice = excluded.choice",
        (tenant, *pair, choice),
    )
    audit(conn, tenant, pair, choice, [], actor, reason)


def resolve_pair(conn, tenant, public_ids):
    rows = conn.execute(
        "SELECT mbr_id FROM member_identity WHERE tenant_id = %s AND public_id = ANY(%s) ORDER BY 1",
        (tenant, list(public_ids)),
    ).fetchall()
    return tuple(r[0] for r in rows) if len(rows) == 2 else None


# --- reads ------------------------------------------------------------------

_GOLDEN = (
    "SELECT i.public_id::text AS golden_id, g.data, g.version, g.updated_at FROM golden_record g"
    " JOIN member_identity i ON i.tenant_id = g.tenant_id AND i.mbr_id = g.anchor"
)


def _view(row):
    data = {k: v for k, v in row["data"].items() if k != "anchor"}
    return {
        "golden_id": row["golden_id"],
        **data,
        "version": row["version"],
        "updated_at": row["updated_at"],
    }


def _rows(sql, params):
    with _pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(sql, params).fetchall()


def find_member(tenant, ref):
    """ref is a source mbr_id or the public ID of any record in the golden record."""
    rows = _rows(
        _GOLDEN + " JOIN member_identity r ON r.tenant_id = g.tenant_id AND r.anchor = g.anchor"
        " WHERE g.tenant_id = %s AND (r.mbr_id = %s OR r.public_id::text = lower(%s))",
        (tenant, ref, ref),
    )
    return _view(rows[0]) if rows else None


def search(tenant, criteria, limit, offset):
    tests = {
        "last_name": "g.last_name_key = %s",
        "first_name": "g.first_name_keys && %s",
        "birth_year": "g.birth_year = %s",
        "phone": "g.phone = %s",
        "mbr_id": "g.data->'mbr_ids' ? %s",
    }
    where = " WHERE g.tenant_id = %s" + "".join(f" AND {tests[name]}" for name in criteria)
    params = [tenant, *criteria.values()]
    total = _rows("SELECT count(*) AS n FROM golden_record g" + where, params)[0]["n"]
    page = _GOLDEN + where + " ORDER BY g.last_name_key, g.anchor LIMIT %s OFFSET %s"
    return total, [_view(r) for r in _rows(page, [*params, limit, offset])]


def caseload(tenant, care_manager):
    return _rows(
        _GOLDEN + " WHERE g.tenant_id = %s AND g.care_manager = %s", (tenant, care_manager)
    )


def everyone(tenant):
    """All golden records without provenance, which is most of their size."""
    sql = _GOLDEN.replace("g.data,", "g.data - 'provenance' AS data,")
    return _rows(sql + " WHERE g.tenant_id = %s", (tenant,))


def priority_history(tenant):
    """Newest first. Empty means the defaults apply."""
    return _rows(
        "SELECT enabled, boost, window_days, bilingual_managers, actor, at FROM priority_setting"
        " WHERE tenant_id = %s ORDER BY id DESC LIMIT 20",
        (tenant,),
    )


def save_priority(tenant, settings, actor):
    with _pool.connection() as conn:
        conn.execute(
            "INSERT INTO priority_setting"
            " (tenant_id, enabled, boost, window_days, bilingual_managers, actor)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (
                tenant,
                settings.enabled,
                settings.boost,
                settings.window_days,
                settings.bilingual_managers,
                actor,
            ),
        )


def status(tenant):
    counts = _rows(
        "SELECT (SELECT count(*) FROM member_identity WHERE tenant_id = %(t)s) AS source_members,"
        " count(*) AS golden_records,"
        " count(*) FILTER (WHERE (data->>'do_not_contact')::bool) AS do_not_contact,"
        " count(*) FILTER (WHERE (data->>'deceased')::bool) AS deceased,"
        " count(*) FILTER (WHERE (data->>'contactable')::bool) AS contactable,"
        " (SELECT count(*) FROM reject WHERE tenant_id = %(t)s) AS rejects,"
        " (SELECT count(*) FROM issue WHERE tenant_id = %(t)s AND resolved_at IS NULL) AS open_issues,"
        " (SELECT count(*) FROM match_state WHERE tenant_id = %(t)s AND state = 'review')"
        " AS pending_reviews FROM golden_record WHERE tenant_id = %(t)s",
        {"t": tenant},
    )[0]
    issues = _rows(
        "SELECT feed, code, count(*) AS open, min(first_seen) AS oldest FROM issue"
        " WHERE tenant_id = %s AND resolved_at IS NULL GROUP BY feed, code ORDER BY oldest, feed, code",
        (tenant,),
    )
    rejects = _rows(
        "SELECT feed, reason, count(*) AS count, min(first_seen) AS oldest FROM reject"
        " WHERE tenant_id = %s GROUP BY feed, reason ORDER BY oldest, feed, reason",
        (tenant,),
    )
    runs = _rows(
        "SELECT run_id::text, status, started_at, finished_at, summary FROM ingest_run"
        " WHERE tenant_id = %s ORDER BY started_at DESC LIMIT 20",
        (tenant,),
    )
    matches = _rows(
        "SELECT m.state, ARRAY[l.public_id::text, r.public_id::text] AS pair, m.evidence, m.first_seen"
        " FROM match_state m"
        " JOIN member_identity l ON l.tenant_id = m.tenant_id AND l.mbr_id = m.left_id"
        " JOIN member_identity r ON r.tenant_id = m.tenant_id AND r.mbr_id = m.right_id"
        " WHERE m.tenant_id = %s ORDER BY m.first_seen, m.left_id LIMIT 200",
        (tenant,),
    )
    return {
        "counts": counts,
        "issues": issues,
        "rejects": rejects,
        "reviews": [m for m in matches if m["state"] == "review"],
        "auto_merges": [m for m in matches if m["state"] == "auto_merge"],
        "runs": runs,
    }
