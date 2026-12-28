# Member ingest-and-merge service

Takes the plan's member export and claims feed, merges duplicate records into one golden
record per member, and serves lookup, search and a prioritised worklist per care manager.
All bundled data is synthetic.

On the supplied export: **115 source members become 112 golden records, and 103 of them can be
contacted.** Six are opted out and three are deceased.

## Live demo

- Status page: https://cedar-ridge-members.onrender.com/admin
- Today's 20: https://cedar-ridge-members.onrender.com/today. Any user name, password `demo-reader`.
- API docs: https://cedar-ridge-members.onrender.com/docs. Select **Authorize** and enter `demo-reader`
  under `APIKeyHeader`. This key can only read the synthetic data.

```sh
curl -G -H "X-API-Key: demo-reader" --data-urlencode "care_manager=Alvarez R." \
  https://cedar-ridge-members.onrender.com/v1/worklist
```

The care managers are Alvarez R., Brooks T., Farouk S., Gomez L., Huang J. and Jackson D. The host is on a
free plan, so the first request after a quiet period can take about a minute.

## Run it

```sh
docker compose up --build        # http://localhost:8000/admin, password: local-admin
```

Without Docker, using Python 3.13 and Postgres 16:

```sh
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql://postgres@localhost:5432/cedar
export API_KEYS=cedar-ridge:admin:local-admin,cedar-ridge:reader:local-reader
export SEED_TENANT=cedar-ridge   # loads data/ at start; safe to repeat
uvicorn app.main:app --no-access-log
```

Tests need a Postgres database whose name ends in `_test`, because they truncate it:

```sh
DATABASE_URL=postgresql://postgres@localhost:5432/cedar_test pytest
```

**Deploy:** `render.yaml` is a Render blueprint. Enter `API_KEYS` when asked, with a long random
admin key. `PUBLIC_STATUS_TENANT` opens `/admin` without a password for one tenant. It is meant
for this synthetic demo only.

## API

Send the key as `X-API-Key`. Interactive docs are at `/docs`.

| Endpoint | Key | Purpose |
|---|---|---|
| `POST /v1/ingest` | admin | `{"members": [page, ...], "claims": {...}}`, in the source API's own shapes |
| `GET /v1/members/{golden_id or mbr_id}` | reader | One golden record, with the source of each value |
| `POST /v1/members/search` | reader | By name, birth year, phone or member ID. POST keeps names out of URLs |
| `GET /v1/worklist?care_manager=Alvarez R.` | reader | Ranked members, plus counts of who was left out and why |
| `GET /v1/today`, `/today` | reader | Up to 20 calls per care manager. Optional `care_manager` and `as_of=YYYY-MM-DD` |
| `GET`, `PUT /v1/admin/priority-settings` | admin | Boost on or off, size, window, bilingual managers |
| `POST /v1/admin/match-decisions` | admin | Link a possible match, or split a wrong merge |
| `GET /v1/admin/status`, `/admin` | admin | Runs, counts, rejects, exceptions, matches |
| `/healthz`, `/readyz`, `/metrics` | none | Operations |

## Choices

- **Language:** Python with FastAPI. The merge and priority rules are plain functions with no
  database or clock.
- **Store:** Postgres. Primary keys make replays harmless, and one transaction covers each ingest.
- **Auth:** API keys. The key alone decides the tenant, and `tenant_id` leads every primary key.

## Rules

- **Match:** last name, birth year and sex must agree, and first names must be equal or known
  nicknames. If a phone and an exact last-contact time also agree, merge. Otherwise the pair
  waits for review, because a wrong merge is worse than a duplicate.
- **Survive:** contact fields follow the newest `last_contact_at`; everything else follows the newest
  snapshot. Arrival order never matters. Undated or future-dated values cannot beat dated ones.
- **Consent:** any opt-out or death report blocks all outreach until a person verifies otherwise.
  Unreadable consent counts as an opt-out.
- **Priority:** highest risk tier, then most open gaps, then longest since contact. Members with no
  usable phone or a `wrong_number` outcome stay listed with `next_action: find_phone`.
- **Claims:** a matching claim marks a gap `possibly_closed`, never closed. CBP is excluded because a
  claim does not prove blood pressure was controlled.

## Today's 20

Each care manager gets the 20 highest-scoring members they can phone.

- **Score:** 10 × risk tier + number of open gaps. This gives the same order as the full worklist.
- **Deadline boost:** with fewer than 30 days left in the year (2 to 31 December), members with at least one
  open gap score 1.5×. "Today" is the date in US Eastern time.
- **The boost moves nobody in the current data,** because every callable member has an open gap. It
  matters once claims mark all of a member's gaps `possibly_closed`.
- **No list reaches 20 with the current data.** Care managers have 8 to 16 callable members each. The page says why.
- **No working phone:** 29 members are listed under "Reach another way" with the reason, not given a call slot.
- **Language:** Spanish-preferring members who are not with a known bilingual manager are flagged, never moved.
  Until the roster is supplied, all of them read `confirm_bilingual`.
- **Recent contact:** nobody is skipped for it. Longest since contact breaks ties.

**Why it cannot go stale.** Rankings are computed from the golden records on every request. There is no
stored rank or cache to refresh, so a new opt-out, date or setting shows in the next response. The cost is
speed at full size: with 97,000 members one manager's list takes 0.05 s, but all 200 lists together take 5 s.

**Change settings without a redeploy.** Each change is kept with who made it. Send every field, because a
change replaces the whole setting:

```sh
curl -X PUT -H "X-API-Key: $ADMIN_KEY" -H "Content-Type: application/json" \
  -d '{"enabled": true, "boost": 1.5, "window_days": 30, "bilingual_managers": ["Name One"]}' \
  https://cedar-ridge-members.onrender.com/v1/admin/priority-settings
```

**Roll back.** Send `"enabled": false` to stop the boost, or redeploy the previous commit. The only
database change is one new table, which the previous version ignores.

## Data issues found

| Issue | Handling |
|---|---|
| Three people appear twice under nicknames: Cliff/Clifford, Ray/Raymond, Peggy/Margaret | Merged, reversible |
| Ray and Raymond list different gaps | Kept every gap reported, raised an exception |
| Peggy and Margaret have different care managers, same timestamp | Lowest member ID wins, raised an exception |
| Five unusable phones, such as `N/A` and `000-000-0000` | Stored as null, raised exceptions |
| 28 phone numbers appear on more than one record, mostly for unrelated members | Phone alone is never a match |
| Three opted-out members still have a phone or SMS flag set to true | `do_not_contact` overrides channel flags |
| All three deceased members still allow phone contact and are not opted out | `deceased_date` suppresses on its own |
| 27 records have `wrong_number` as the last outcome | `find_phone` instead of a repeat call |
| No claim in the feed relates to an open gap (AWV, FLU, A1C-LAB) | Stored, no gap changed |
| Files are dated 2026-12-15, but the brief says 2026-12-21 | The date in the files is used |

## Assumptions to confirm

1. The export has no Medicare Beneficiary Identifier or full birth date, so the agreed MBI + birth date rule
   cannot run. Are the five matching fields above enough to merge automatically?
2. Risk tier 4 is the highest. Rachel believes so, but the field dictionary says only "risk stratification
   level", so this still needs a written definition.
3. `open_gaps`, care manager and risk tier are true as of `snapshot_date`.
4. A gap one duplicate reports and the other does not is still open.

## Tested at full size

`scripts/load_test.py` ingests 97,000 generated members. On a two-core machine the first ingest took 25 s
and a replay 24 s with no golden record changed; a caseload read took 0.05 s. The first run of this test
showed one caseload taking 110 s because of stale query statistics, which is now fixed.

## Cut list

- **Incremental merge.** Each ingest rebuilds the whole tenant: simple and correct, but it used 1.7 GB of memory
  at 97,000 members.
- **Fast path for consent and deaths.** They need to arrive within minutes; today they arrive with
  their ingest call.
- **Releasing an opt-out or death report.** There is no endpoint, so suppression is permanent for now.
- **Per-user login.** Keys are per role, so a reader can open any caseload in its tenant.
- **Source API client.** Files are posted in. Paging, the 3 requests/second limit and `Retry-After` are not
  implemented.
- **Weekly exceptions summary by email,** and read-access audit logs.

## Architecture note: 5 million records per tenant

**Queue.** Ingest would save each page to object storage, put a pointer on a queue and return 202.
Messages are partitioned by tenant and match block (last name, birth year, sex), so one worker owns
all possible duplicates of a person. Consent and death changes use a separate priority queue.

**Backpressure.** Pullers stop when queue age passes a limit and obey the source's rate limit. Each
tenant has a worker cap, so one backfill cannot starve others. Queue age is the main alert.

**Retries and dedup.** Delivery is at least once. The version key (feed, record, snapshot, content
hash) makes repeats harmless. Transient errors retry with backoff and jitter; after five attempts the message goes to
the dead-letter store. Bad records go there immediately, because retrying cannot fix them.

**Merge.** Workers rebuild only affected blocks, using the same functions as today. A changed last name
touches both its old and new blocks. A nightly full rebuild of a sample checks for drift.

**Store.** Postgres stays, partitioned by tenant, with bulk loads through `COPY` and older versions
moved to object storage. Reads use a replica, but outreach checks consent on the primary.

**What Postgres gives up.** Writes scale up, not out, so a very large tenant eventually needs its own
database. Fuzzy search and heavy analytics are weak and belong in a search index and a warehouse.
Keeping every version costs storage and vacuum time.

**Order of work.** Block-level rebuild first, since the full rebuild is the first thing to break; then
the queue; then partitioning.
