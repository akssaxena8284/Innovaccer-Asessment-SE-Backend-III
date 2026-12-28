"""Printable Today's 20 for the morning huddle, one section per care manager."""

from html import escape

from app.admin_page import STYLE

EXTRA = (
    "body{max-width:76rem}td,th{vertical-align:top}h2{font-size:1.3rem;margin-top:2.5rem}"
    "h3{font-size:1rem;margin:0}nav a{margin-right:1rem}"
    "@media print{nav{display:none}section{break-after:page}}"
)
LEFT_OUT = {
    "do_not_contact": "opted out",
    "deceased": "deceased",
    "no_allowed_channel": "with every channel turned off",
    "no_gap": "with no open gap",
}
REASONS = {
    "no_valid_phone": "No valid phone",
    "wrong_number": "Last call was a wrong number",
    "text_only": "Allows texts only",
}
LANGUAGE_FLAGS = {
    "confirm_bilingual": "confirm bilingual manager",
    "needs_bilingual_manager": "needs a bilingual manager",
}


def _table(heads, rows):
    head = "".join(f"<th>{h}</th>" for h in heads)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape('' if c is None else str(c))}</td>" for c in r) + "</tr>"
        for r in rows
    )
    return f"<table><tr>{head}</tr>{body}</table>"


def _name(item):
    return f"{item['first_name'] or ''} {item['last_name'] or ''}".strip()


def _phone(item):
    number = item["phone"]
    return f"({number[2:5]}) {number[5:8]}-{number[8:]}" if number else ""


def _language(item):
    flag = LANGUAGE_FLAGS.get(item["language_flag"])
    return (item["preferred_language"] or "") + (f" ({flag})" if flag else "")


def _gaps(item):
    return ", ".join(
        g["measure"] + ("" if g["status"] == "open" else " (possibly closed)") for g in item["gaps"]
    )


def _last(item):
    if not item["last_contact_at"]:
        return "Never"
    outcome = (item["last_contact_outcome"] or "no outcome").replace("_", " ")
    return f"{item['last_contact_at'][:10]}, {outcome}"


def _section(number, group):
    calls = _table(
        ("", "Member", "Phone", "Language", "Risk", "Gaps", "Last contact", "Score"),
        [
            (
                i["rank"],
                _name(i),
                _phone(i),
                _language(i),
                i["risk_tier"],
                _gaps(i),
                _last(i),
                f"{i['score']:g}",
            )
            for i in group["items"]
        ],
    )
    other = ""
    if group["alternate_channel"]:
        shown, total = len(group["alternate_channel"]), group["alternate_channel_total"]
        size = f"{total}" if shown == total else f"first {shown} of {total}"
        other = f"<h3>Reach another way ({size})</h3>" + _table(
            ("Member", "Why no call", "Language", "Risk", "Gaps"),
            [
                (_name(i), REASONS[i["reason"]], _language(i), i["risk_tier"], _gaps(i))
                for i in group["alternate_channel"]
            ],
        )
    out = "; ".join(f"{n} {LEFT_OUT[r]}" for r, n in sorted(group["left_out"].items()))
    return (
        f"<section id=m{number}><h2>{escape(group['care_manager'])}</h2>"
        f"<h3>Call today ({len(group['items'])} of {group['callable']})</h3>"
        + (
            "<p>Fewer than 20 because these are all the members who can be phoned today.</p>"
            if 0 < group["callable"] < 20
            else ""
        )
        + (calls if group["items"] else "<p>No members to call.</p>")
        + other
        + (f"<p>Left out: {escape(out)}.</p>" if out else "")
        + "</section>"
    )


def render(today):
    left = today["days_left"]
    boost = (
        f"Members with an open gap score {today['boost']:g}×."
        if today["boost_active"]
        else "The deadline boost is off."
    )
    links = "".join(
        f"<a href='#m{n}'>{escape(g['care_manager'])}</a>" for n, g in enumerate(today["lists"], 1)
    )
    return (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width'>"
        f"<title>Today's 20</title><style>{STYLE}{EXTRA}</style>"
        f"<h1>Today's 20, {today['as_of'].day} {today['as_of']:%B %Y}</h1>"
        f"<p>{left} day{'' if left == 1 else 's'} left in the measure year. {boost}</p>"
        f"<nav>{links}</nav>"
        + ("".join(_section(n, g) for n, g in enumerate(today["lists"], 1)) or "<p>No members.</p>")
        + "</html>"
    )
