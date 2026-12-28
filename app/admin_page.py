"""Status page for operators. Counts, codes and opaque IDs only, never member details."""

from datetime import UTC
from html import escape

STYLE = """
body{font:15px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:64rem;padding:0 1rem;color:#1c2733}
table{border-collapse:collapse;width:100%;margin:.5rem 0 2rem}
th,td{text-align:left;padding:.4rem .6rem;border-bottom:1px solid #d5dce3;overflow-wrap:anywhere}
th{color:#4a5a6a;font-weight:600}h2{font-size:1.1rem;margin-bottom:0}
"""


def _cell(value):
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    if hasattr(value, "strftime"):
        value = value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    return escape("" if value is None else str(value))


def _table(title, columns, rows):
    if not rows:
        return f"<h2>{escape(title)}</h2><p>None.</p>"
    head = "".join(f"<th>{escape(c.replace('_', ' '))}</th>" for c in columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{_cell(r.get(c))}</td>" for c in columns) + "</tr>" for r in rows
    )
    return f"<h2>{escape(title)}</h2><table><tr>{head}</tr>{body}</table>"


def render(tenant, status):
    runs = [{**r, **r["summary"]} for r in status["runs"]]
    counts = [{"count": k.replace("_", " "), "value": v} for k, v in status["counts"].items()]
    match = ("pair", "evidence", "first_seen")
    return (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width'>"
        f"<title>Ingest status</title><style>{STYLE}</style><h1>Ingest status: {escape(tenant)}</h1>"
        + _table("Counts", ("count", "value"), counts)
        + _table(
            "Latest runs",
            (
                "started_at",
                "status",
                "received",
                "inserted",
                "unchanged",
                "rejected",
                "golden_changed",
                "missing_pages",
                "error_type",
            ),
            runs,
        )
        + _table("Rejected records", ("feed", "reason", "count", "oldest"), status["rejects"])
        + _table(
            "Exceptions queue, oldest first", ("feed", "code", "open", "oldest"), status["issues"]
        )
        + _table("Matches waiting for review", match, status["reviews"])
        + _table("Automatic merges", match, status["auto_merges"])
        + "</html>"
    )
