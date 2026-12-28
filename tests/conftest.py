import os

import psycopg
import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://postgres@localhost:5432/cedar_test")
os.environ["API_KEYS"] = "alpha:admin:alpha-admin,alpha:reader:alpha-reader,beta:admin:beta-admin"
os.environ["SEED_TENANT"] = ""

from fastapi.testclient import TestClient

from app import store
from app.main import app

TABLES = "ingest_run, source_version, reject, issue, member_identity, golden_record, match_state, match_decision, merge_audit, priority_setting"


@pytest.fixture
def client():
    name = psycopg.conninfo.conninfo_to_dict(os.environ["DATABASE_URL"])["dbname"]
    assert name.endswith("_test"), "refusing to truncate a database not named *_test"
    with TestClient(app) as c:
        with store.pool().connection() as conn:
            conn.execute(f"TRUNCATE {TABLES}")
        yield c


@pytest.fixture
def admin():
    return {"X-API-Key": "alpha-admin"}


@pytest.fixture
def reader():
    return {"X-API-Key": "alpha-reader"}


@pytest.fixture
def beta():
    return {"X-API-Key": "beta-admin"}
