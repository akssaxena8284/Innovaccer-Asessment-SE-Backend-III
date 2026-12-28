"""Printable Today's 20 for the morning huddle."""

from html import escape

from app.admin_page import STYLE

EXTRA = "body{max-width:76rem}td,th{vertical-align:top}@media print{body{margin:0}}"
REASONS = {
    "do_not_contact": "opted out",
    "deceased": "deceased",
    "needs_phone": "need a working phone number",
    "text_only": "allow texts only",
    "no_allowed_channel": "allow no channel",
    "no_gap": "have no open gap",
}


def _row(item):
    gaps = ", ".join(
        g["measure"] + (" (possibly closed)" if g["status"] != "open" else "") for g in item["gaps"]
    )
    phone = item["phone"]
    last = (
        f"{item['last_contact_at'][:10]}, {item['last_contact_outcome'] or 'no outcome'}"
        if item["last_contact_at"]
        else "Never"
    )
    cells = (
        item["rank"],
        f"{item['first_name'] or ''} {item['last_name'] or ''}",
        f"({phone[2:5]}) {phone[5:8]}-{phone[8:]}",
        item["preferred_language"],
        item["care_manager"],
        item["risk_tier"],
        gaps,
        last.replace("_", " "),
        f"{item['score']:g}",
    )
    return (
        "<tr>" + "".join(f"<td>{escape('' if c is None else str(c))}</td>" for c in cells) + "</tr>"
    )


def render(today):
    left = today["days_left"]
    timing = f"{left} day{'' if left == 1 else 's'} left in the measure year."
    boost = (
        f"Members with open gaps score {today['boost']:g}×."
        if today["boost_active"]
        else "The deadline boost is off."
    )
    who = f" for {today['care_manager']}" if today["care_manager"] else ""
    out = "; ".join(f"{n} {REASONS[r]}" for r, n in sorted(today["left_out"].items())) or "nobody"
    heads = (
        "",
        "Member",
        "Phone",
        "Language",
        "Care manager",
        "Risk",
        "Open gaps",
        "Last contact",
        "Score",
    )
    table = (
        "<table><tr>"
        + "".join(f"<th>{h}</th>" for h in heads)
        + "</tr>"
        + "".join(map(_row, today["items"]))
        + "</table>"
        if today["items"]
        else "<p>No members to call.</p>"
    )
    return (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width'>"
        f"<title>Today's 20</title><style>{STYLE}{EXTRA}</style>"
        f"<h1>Today's {len(today['items'])} calls{escape(who)}, {today['as_of']:%-d %B %Y}</h1>"
        f"<p>{timing} {boost} {today['callable']} members can be called in total.</p>{table}"
        f"<p>Left out: {escape(out)}.</p></html>"
    )
