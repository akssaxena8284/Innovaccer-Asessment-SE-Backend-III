"""Pure merge logic: stored versions in, golden records out.

build() is a function of the *set* of versions, claims and human decisions. It does not
know arrival order or the current time, which is what makes replay and late data safe.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import NamedTuple

NICKNAMES = {
    "alexander": "alex al", "andrew": "andy drew", "anthony": "tony", "barbara": "barb babs",
    "catherine": "cathy kate katie", "charles": "charlie chuck", "christopher": "chris",
    "clifford": "cliff", "curtis": "curt", "daniel": "dan danny", "david": "dave davy",
    "deborah": "deb debbie", "donald": "don donnie", "dorothy": "dot dottie",
    "edward": "ed eddie ted", "elizabeth": "liz beth betty eliza libby", "francisco": "paco pancho",
    "guadalupe": "lupe", "harold": "hal harry", "henry": "hank harry", "james": "jim jimmy",
    "jonathan": "jon", "john": "jack johnny", "joseph": "joe joey", "katherine": "kathy kate katie",
    "kenneth": "ken kenny", "lawrence": "larry", "margaret": "peggy maggie meg marge",
    "matthew": "matt", "michael": "mike mickey", "nicholas": "nick", "patricia": "pat patty trish",
    "raymond": "ray", "rebecca": "becky", "richard": "rick dick rich", "robert": "bob bobby rob",
    "ronald": "ron ronnie", "samuel": "sam", "stanley": "stan", "stephen": "steve",
    "steven": "steve", "susan": "sue susie", "theodore": "ted teddy", "thomas": "tom tommy",
    "timothy": "tim", "vernon": "vern", "walter": "walt wally", "william": "bill billy will willie",
}  # fmt: skip
FORMAL = defaultdict(set)
for _formal, _nicks in NICKNAMES.items():
    for _nick in _nicks.split():
        FORMAL[_nick].add(_formal)

# Claim codes that are evidence for a gap. CBP is absent on purpose: a claim shows that a
# visit happened, not that blood pressure was controlled.
CLAIM_EVIDENCE = {"EED": "EED", "COL-E": "COL-E"}

SNAPSHOT_FIELDS = (
    "last_name",
    "sex",
    "birth_year",
    "preferred_language",
    "care_manager",
    "risk_tier",
)
CONTACT_FIELDS = ("phone", "last_contact_at", "last_contact_outcome")


class Version(NamedTuple):
    snapshot_date: str
    data: dict


class Review(NamedTuple):
    pair: tuple
    evidence: list


@dataclass
class Result:
    golden: list = field(default_factory=list)
    auto_links: list = field(default_factory=list)
    reviews: list = field(default_factory=list)
    issues: list = field(default_factory=list)  # (mbr_id, code)


def formal_names(name):
    name = name.casefold()
    return FORMAL.get(name, set()) | {name}


def _snapshot_time(version):
    return version.snapshot_date


def _contact_time(version):
    # An empty string sorts before every real timestamp, so undated never beats dated.
    return version.data["last_contact_at"] or ""


def _ordered(versions, primary, secondary):
    """Newest first. Ties: other clock, then lowest member ID, then content."""
    ordered = sorted(versions, key=lambda v: (v.data["mbr_id"], repr(sorted(v.data.items()))))
    return sorted(ordered, key=lambda v: (primary(v), secondary(v)), reverse=True)


def _compare(a, b):
    """Return (kind, evidence) for two members, where kind is 'auto', 'review' or None.

    a and b are all stored versions of each member. Evidence may come from any version, so a
    later call logged on one duplicate does not break up an existing merge.
    """
    x, y = (
        _ordered(a, _snapshot_time, _contact_time)[0].data,
        _ordered(b, _snapshot_time, _contact_time)[0].data,
    )
    if not all(x[f] and y[f] for f in ("first_name", "last_name", "sex", "birth_year")):
        return None, []
    if (x["last_name"].casefold(), x["sex"], x["birth_year"]) != (
        y["last_name"].casefold(), y["sex"], y["birth_year"],
    ):  # fmt: skip
        return None, []
    if not formal_names(x["first_name"]) & formal_names(y["first_name"]):
        return None, []
    evidence = ["name", "sex", "birth_year"]
    for name in ("phone", "last_contact_at"):
        if {v.data[name] for v in a} & {v.data[name] for v in b} - {None}:
            evidence.append(name)
    return ("auto" if len(evidence) == 5 else "review"), evidence


def _cluster(by_member, decisions, result):
    parent = {m: {m} for m in by_member}
    split = {pair for pair, choice in decisions.items() if choice == "split"}

    def join(a, b):
        left, right = parent[a], parent[b]
        if left is right:
            return True
        if any(tuple(sorted((x, y))) in split for x in left for y in right):
            return False
        left |= right
        for member in right:
            parent[member] = left
        return True

    for (a, b), choice in sorted(decisions.items()):
        if choice == "link" and a in parent and b in parent:
            join(a, b)

    blocks = defaultdict(set)
    for mbr_id, versions in by_member.items():
        data = _ordered(versions, _snapshot_time, _contact_time)[0].data
        if data["last_name"]:
            blocks[data["last_name"].casefold(), data["birth_year"], data["sex"]].add(mbr_id)
    maybe = []
    for block in blocks.values():
        for pair in combinations(sorted(block), 2):
            if pair in decisions:
                continue
            kind, evidence = _compare(by_member[pair[0]], by_member[pair[1]])
            if kind == "auto" and join(*pair):
                result.auto_links.append(Review(pair, evidence))
            elif kind:
                maybe.append(Review(pair, evidence))
    result.reviews = sorted(r for r in maybe if parent[r.pair[0]] is not parent[r.pair[1]])
    result.auto_links.sort()
    return sorted({tuple(sorted(group)) for group in parent.values()})


def _survive(ids, versions, claims, issues):
    anchor = ids[0]
    by_snapshot = _ordered(versions, _snapshot_time, _contact_time)
    by_contact = _ordered(versions, _contact_time, _snapshot_time)
    record = {"anchor": anchor, "mbr_ids": list(ids)}
    provenance = record["provenance"] = {}

    def take(name, ordered, rule):
        winner = next((v for v in ordered if v.data[name] is not None), None)
        record[name] = winner.data[name] if winner else None
        if winner:
            contact = rule == "newest_contact_time"
            provenance[name] = {
                "source_mbr_id": winner.data["mbr_id"],
                "event_time": winner.data["last_contact_at"] if contact else winner.snapshot_date,
                "rule": rule,
            }

    for name in SNAPSHOT_FIELDS:
        take(name, by_snapshot, "newest_snapshot")
    for name in CONTACT_FIELDS:
        take(name, by_contact, "newest_contact_time")
    formal = [v for v in by_snapshot if (v.data["first_name"] or "").casefold() not in FORMAL]
    take("first_name", formal + by_snapshot, "newest_snapshot_formal_name")

    # Each member's current view, limited to the newest snapshot in this cluster.
    current = {}
    for v in by_snapshot:
        if v.snapshot_date == by_snapshot[0].snapshot_date and v.data["mbr_id"] not in current:
            current[v.data["mbr_id"]] = v.data
    for name in ("care_manager", "risk_tier", "open_gaps"):
        if len({repr(d[name]) for d in current.values() if d[name] is not None}) > 1:
            issues.append((anchor, f"{name}_conflict"))

    readable = {m: d["open_gaps"] for m, d in current.items() if d["open_gaps"] is not None}
    if not readable:  # Nothing readable in the newest snapshot: keep the last known gaps.
        known = next((v.data for v in by_snapshot if v.data["open_gaps"] is not None), None)
        readable = {known["mbr_id"]: known["open_gaps"]} if known else {}
    record["gaps"] = []
    for measure in sorted({m for gaps in readable.values() for m in gaps}):
        evidence = sorted(
            {
                (c["code"], c["service_date"])
                for c in claims
                if CLAIM_EVIDENCE.get(c["code"]) == measure and c["service_date"]
            }
        )
        record["gaps"].append(
            {
                "measure": measure,
                "reported_by": sorted(m for m, gaps in readable.items() if measure in gaps),
                "status": "possibly_closed" if evidence else "open",
                "evidence": [{"code": c, "service_date": d} for c, d in evidence],
            }
        )

    # Consent and deceased ignore recency: any report stands until a person verifies it.
    opted_out = [v for v in by_contact if v.data["contact_prefs"]["do_not_contact"]]
    died = [v for v in by_snapshot if v.data["deceased"]]
    record["do_not_contact"], record["deceased"] = bool(opted_out), bool(died)
    record["deceased_date"] = next(
        (v.data["deceased_date"] for v in died if v.data["deceased_date"]), None
    )
    for name, found in (("do_not_contact", opted_out), ("deceased", died)):
        if found:
            provenance[name] = {
                "source_mbr_id": found[0].data["mbr_id"],
                "event_time": found[0].snapshot_date,
                "rule": "any_report_is_sticky",
            }
    allowed = [c for c in ("phone", "sms") if by_contact[0].data["contact_prefs"][c]]
    reasons = [name for name in ("deceased", "do_not_contact") if record[name]]
    if not allowed and not reasons:
        reasons = ["no_allowed_channel"]
    record["suppressed_by"] = reasons
    record["contactable"] = not reasons
    record["channels"] = [] if reasons else allowed
    return record


def build(versions, claims, decisions):
    """versions: [Version], claims: clean claims, decisions: {(id, id): 'link' | 'split'}."""
    result = Result()
    by_member, by_claimant = defaultdict(list), defaultdict(list)
    for version in versions:
        by_member[version.data["mbr_id"]].append(version)
    for claim in claims:
        by_claimant[claim["mbr_id"]].append(claim)
        if claim["mbr_id"] not in by_member:
            result.issues.append((claim["mbr_id"], "claim_member_unknown"))
    for ids in _cluster(by_member, decisions, result):
        result.golden.append(
            _survive(
                ids,
                [v for m in ids for v in by_member[m]],
                [c for m in ids for c in by_claimant[m]],
                result.issues,
            )
        )
    result.issues = sorted(set(result.issues))
    return result
