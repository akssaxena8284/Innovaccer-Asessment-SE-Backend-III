"""JSON logs built from an allow-list.

Free-text messages from other libraries are replaced by the logger name, and exceptions are
reduced to their type, because database errors quote row values.
"""

import json
import logging
import sys
from datetime import UTC, datetime

FIELDS = (
    "event", "request_id", "method", "route", "status", "ms", "tenant", "run_id", "error_type",
    "received", "inserted", "unchanged", "rejected", "golden_changed",
)  # fmt: skip


class JsonFormatter(logging.Formatter):
    def format(self, record):
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
        }
        out |= {f: getattr(record, f) for f in FIELDS if getattr(record, f, None) is not None}
        if record.exc_info and record.exc_info[0]:
            out["error_type"] = record.exc_info[0].__name__
        return json.dumps(out)


def setup():
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    access = logging.getLogger("uvicorn.access")  # Access logs contain full URLs.
    access.handlers, access.propagate = [], False
    logging.getLogger("httpx").setLevel(logging.WARNING)


def event(name, level=logging.INFO, **fields):
    logging.getLogger("app").log(level, name, extra={"event": name, **fields})
