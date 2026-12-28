"""API keys. The key alone decides the tenant, so a caller can never name another one."""

import hashlib
import hmac
import os
from typing import NamedTuple

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyHeader, HTTPBasic, HTTPBasicCredentials


class Caller(NamedTuple):
    tenant: str
    role: str
    actor: str  # Role plus a short key fingerprint, safe to store in the audit trail.


def _digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def load_keys():
    """API_KEYS=tenant:role:key,tenant:role:key"""
    keys = {}
    for entry in filter(None, os.environ.get("API_KEYS", "").split(",")):
        tenant, role, key = entry.strip().split(":", 2)
        if role not in ("admin", "reader") or not tenant or not key:
            raise RuntimeError("API_KEYS entries must look like tenant:admin|reader:key")
        keys[_digest(key)] = Caller(tenant, role, f"{role}-{_digest(key)[:8]}")
    if not keys:
        raise RuntimeError("API_KEYS is required")
    return keys


header = APIKeyHeader(name="X-API-Key", auto_error=False)
basic = HTTPBasic(auto_error=False)


def _lookup(request, key):
    digest = _digest(key or "")
    for known, caller in request.app.state.keys.items():
        if hmac.compare_digest(known, digest):
            return caller
    return None


def reader(request: Request, key: str | None = Depends(header)):
    caller = _lookup(request, key)
    if caller is None:
        raise HTTPException(401, "missing or unknown API key")
    return caller


def admin(caller: Caller = Depends(reader)):
    if caller.role != "admin":
        raise HTTPException(403, "admin key required")
    return caller


def admin_page(request: Request, login: HTTPBasicCredentials | None = Depends(basic)):
    """Browsers cannot send a custom header, so the page takes an admin key as the password."""
    demo = os.environ.get("PUBLIC_STATUS_TENANT")
    if login is None and demo:  # For a demo on synthetic data. The page has no member details.
        return Caller(demo, "public", "public")
    caller = _lookup(request, login.password if login else None)
    if caller is None or caller.role != "admin":
        raise HTTPException(401, "admin key required", {"WWW-Authenticate": "Basic"})
    return caller


def reader_page(request: Request, login: HTTPBasicCredentials | None = Depends(basic)):
    """Any key as the password. Never public, because the page shows member names."""
    caller = _lookup(request, login.password if login else None)
    if caller is None:
        raise HTTPException(401, "API key required", {"WWW-Authenticate": "Basic"})
    return caller
