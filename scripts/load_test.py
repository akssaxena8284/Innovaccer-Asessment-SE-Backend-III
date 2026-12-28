"""Time a full-size plan. Usage: DATABASE_URL=...a scratch database... python -m scripts.load_test"""

import copy
import json
import random
import resource
import time
from pathlib import Path

from app import store
from app.ingest import ingest
from app.main import build_today

MEMBERS, PAGE, MANAGERS = 97_000, 100, 200
TENANT = "load-test"


def make_pages():
    random.seed(1)
    files = sorted((Path(__file__).parent.parent / "data").glob("members_page_*.json"))
    base = [r for f in files for r in json.loads(f.read_text())["data"]]
    records = []
    for i in range(MEMBERS):
        record = copy.deepcopy(random.choice(base))
        record["mbr_id"] = f"SYN-M-{i:06d}"
        record["last_name"] += str(random.randrange(400))
        record["birth_year"] = random.randint(1930, 1980)
        record["phone"] = f"(909) {random.randint(200, 999)}-{random.randrange(10_000):04d}"
        record["care_manager"] = f"Manager {i % MANAGERS}"
        records.append(record)
    total = MEMBERS // PAGE
    return [
        {
            "snapshot_date": "2026-12-15",
            "page": n + 1,
            "total_pages": total,
            "data": records[n * PAGE : (n + 1) * PAGE],
        }
        for n in range(total)
    ]


def timed(label, call):
    started = time.perf_counter()
    result = call()
    print(f"{label}: {time.perf_counter() - started:.3f} s")
    return result


if __name__ == "__main__":
    pages = make_pages()
    store.open_pool()
    first = timed("first ingest", lambda: ingest(TENANT, pages, []))
    replay = timed("replay", lambda: ingest(TENANT, pages, []))
    print("golden records changed:", first["golden_changed"], "then", replay["golden_changed"])
    timed("one caseload", lambda: store.caseload(TENANT, "Manager 7"))
    timed("lookup", lambda: store.find_member(TENANT, "SYN-M-012345"))
    timed("search", lambda: store.search(TENANT, {"last_name": "nwosu12"}, 25, 0))
    timed("status", lambda: store.status(TENANT))
    timed("today's 20, whole plan", lambda: build_today(TENANT, None, None))
    timed("today's 20, one manager", lambda: build_today(TENANT, None, "Manager 7"))
    print("peak memory MB:", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
    store.close_pool()
