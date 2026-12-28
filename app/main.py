import json
import logging
import os
import time
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Histogram, generate_latest
from prometheus_client import Counter as Metric
from pydantic import BaseModel, Field

from app import admin_page, auth, logs, priority, store
from app.ingest import BadEnvelope, decide, ingest
from app.merge import formal_names
from app.validate import clean_phone

DATA = Path(__file__).parent.parent / "data"
RECORDS = Metric("ingest_records", "Records received, by outcome", ["outcome"])
RUNS = Metric("ingest_runs", "Ingest runs, by status", ["status"])
LATENCY = Histogram("http_request_seconds", "Request latency", ["method", "route", "status"])


def run_ingest(tenant, pages, claims):
    try:
        run = ingest(tenant, pages, claims)
    except BadEnvelope:
        raise
    except Exception:
        RUNS.labels("failed").inc()
        raise
    RUNS.labels(run["status"]).inc()
    for outcome in ("inserted", "unchanged", "rejected"):
        RECORDS.labels(outcome).inc(run[outcome])
    return run


def seed(tenant):
    """Load the bundled synthetic export. Safe on every start because ingest is idempotent."""
    pages = [json.loads(p.read_text()) for p in sorted(DATA.glob("members_page_*.json"))]
    run_ingest(tenant, pages, json.loads((DATA / "recent_claims.json").read_text())["data"])


@asynccontextmanager
async def lifespan(app):
    logs.setup()
    app.state.keys = auth.load_keys()
    store.open_pool()
    if os.environ.get("SEED_TENANT"):
        seed(os.environ["SEED_TENANT"])
    yield
    store.close_pool()


app = FastAPI(title="Member ingest and merge service", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def observe(request: Request, call_next):
    started, request_id = time.perf_counter(), uuid.uuid4().hex
    error_type = None
    try:
        response = await call_next(request)
    except Exception as error:  # Logged by type only: the message may quote member data.
        error_type = type(error).__name__
        response = JSONResponse({"detail": "internal error"}, 500)
    seconds = time.perf_counter() - started
    # The route template, not the URL, because the URL contains a member ID.
    route = getattr(request.scope.get("route"), "path", "unmatched")
    LATENCY.labels(request.method, route, response.status_code).observe(seconds)
    logs.event(
        "request",
        logging.ERROR if error_type else logging.INFO,
        request_id=request_id,
        method=request.method,
        route=route,
        status=response.status_code,
        ms=round(seconds * 1000, 1),
        error_type=error_type,
    )
    response.headers["X-Request-ID"] = request_id
    response.headers["Cache-Control"] = "no-store"
    return response


# --- operations -------------------------------------------------------------


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/admin")


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    try:
        with store.pool().connection(timeout=2) as conn:
            conn.execute("SELECT 1 FROM golden_record LIMIT 1")
    except Exception:
        return JSONResponse({"status": "database unavailable"}, 503)
    return {"status": "ready"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# --- ingest and admin -------------------------------------------------------


class ClaimsFeed(BaseModel):
    data: list


class IngestBody(BaseModel):
    members: list[dict] = []
    claims: ClaimsFeed | None = None


@app.post("/v1/ingest")
def post_ingest(body: IngestBody, caller: auth.Caller = Depends(auth.admin)):
    """Accept member API pages and the claims feed exactly as the source returns them."""
    if not body.members and body.claims is None:
        raise HTTPException(422, "send at least one member page or a claims feed")
    try:
        return run_ingest(caller.tenant, body.members, body.claims.data if body.claims else [])
    except BadEnvelope as error:
        raise HTTPException(422, str(error)) from None


class Decision(BaseModel):
    pair: tuple[uuid.UUID, uuid.UUID]
    choice: Literal["link", "split"]
    reason: str = Field(min_length=3, max_length=500)


@app.post("/v1/admin/match-decisions")
def post_decision(body: Decision, caller: auth.Caller = Depends(auth.admin)):
    """Approve a possible match, or undo a merge. Later ingests respect the decision."""
    if not decide(caller.tenant, body.pair, body.choice, caller.actor, body.reason):
        raise HTTPException(404, "pair not found")
    return {"status": "applied"}


@app.get("/v1/admin/status")
def get_status(caller: auth.Caller = Depends(auth.admin)):
    return store.status(caller.tenant)


@app.get("/admin", response_class=HTMLResponse)
def get_admin_page(caller: auth.Caller = Depends(auth.admin_page)):
    return admin_page.render(caller.tenant, store.status(caller.tenant))


# --- members ----------------------------------------------------------------


class Search(BaseModel):
    last_name: str | None = Field(None, min_length=1, max_length=100)
    first_name: str | None = Field(None, min_length=1, max_length=100)
    birth_year: int | None = Field(None, ge=1900, le=2100)
    phone: str | None = None
    mbr_id: str | None = None
    limit: int = Field(25, ge=1, le=100)
    offset: int = Field(0, ge=0)


@app.post("/v1/members/search")
def search_members(body: Search, caller: auth.Caller = Depends(auth.reader)):
    """POST so that names and phone numbers never appear in a URL."""
    criteria = body.model_dump(exclude={"limit", "offset"}, exclude_none=True)
    if not criteria:
        raise HTTPException(422, "send at least one search field")
    if "last_name" in criteria:
        criteria["last_name"] = criteria["last_name"].strip().casefold()
    if "first_name" in criteria:
        criteria["first_name"] = sorted(formal_names(criteria["first_name"].strip()))
    if "phone" in criteria:
        criteria["phone"] = clean_phone(criteria["phone"])
        if criteria["phone"] is None:
            raise HTTPException(422, "phone is not a valid number")
    total, items = store.search(caller.tenant, criteria, body.limit, body.offset)
    return {"total": total, "items": items}


@app.get("/v1/members/{member_ref}")
def get_member(member_ref: str, caller: auth.Caller = Depends(auth.reader)):
    """Look up by golden_id (preferred) or by any source mbr_id."""
    found = store.find_member(caller.tenant, member_ref)
    if found is None:
        raise HTTPException(404, "member not found")
    return found


WORKLIST_FIELDS = (
    "first_name", "last_name", "phone", "preferred_language", "risk_tier", "gaps", "channels",
    "last_contact_at", "last_contact_outcome",
)  # fmt: skip


@app.get("/v1/worklist")
def get_worklist(
    care_manager: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    caller: auth.Caller = Depends(auth.reader),
):
    rows = store.caseload(caller.tenant, care_manager)
    if not rows:
        raise HTTPException(404, "care manager not found")
    ranked = priority.rank([{**r["data"], "golden_id": r["golden_id"]} for r in rows])
    items = [
        {
            "rank": number,
            "golden_id": record["golden_id"],
            "next_action": priority.next_action(record),
            **{name: record[name] for name in WORKLIST_FIELDS},
        }
        for number, record in enumerate(ranked, 1)
    ]
    return {
        "care_manager": care_manager,
        "total": len(items),
        "suppressed": Counter(reason for r in rows for reason in r["data"]["suppressed_by"]),
        "items": items[offset : offset + limit],
    }
