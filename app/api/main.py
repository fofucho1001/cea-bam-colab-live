"""HTTPS API for loading data from local Python scripts (served at /api/ by the proxy).

Same checks as the write page: only administrators can write, every insert is validated,
all-or-nothing and recorded in audit.write_log (method "api").

Authentication follows AUTH_MODE, like the write page:
  password  HTTP Basic with a username/password from ADMIN_USERS
  oidc      "Authorization: Bearer <access token>" from the OpenID Connect provider;
            the token is verified at the provider and ADMIN_EMAILS / ADMIN_ENTITLEMENTS apply

Endpoints
  GET  /api/health                              no login
  POST /api/cv-files?data_file_id=3&filename=run1.csv
                                                body: the two-column (V, A) file of an
                                                existing measurement
  POST /api/tables/{table}?on_conflict=skip     body: CSV (text/csv) or a JSON list of rows;
                                                answers with the new IDs
"""
from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from typing import Literal

import pandas as pd
import sqlalchemy as sa
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from lib.authz import admin_users, oidc_allowed, password_ok
from lib.cv_upload import insert_cv_file, name_was_uploaded, parse_cv_file
from lib.db import list_relations, make_engine
from lib.ingest import ValidationError, insert_dataframe, read_csv_bytes

MAX_BYTES = int(float(os.environ.get("API_MAX_MB", 50)) * 1_000_000)
MAX_FAILURES, FAILURE_WINDOW = 5, 15 * 60   # failed logins per client address and period (s)

app = FastAPI(title="Data portal API", docs_url=None, redoc_url=None, openapi_url=None)
router = APIRouter(prefix="/api")


@functools.cache
def engine():
    return make_engine("writer")


# ---------------------------------------------------------------- authentication

_failures: dict[str, deque] = defaultdict(deque)


def _client_ip(request: Request) -> str:
    # the proxy (Caddy) sets X-Forwarded-For; the API is not reachable except through it
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "?")


def _recent_failures(ip: str) -> deque:
    attempts = _failures[ip]
    while attempts and attempts[0] < time.monotonic() - FAILURE_WINDOW:
        attempts.popleft()
    if not attempts:
        _failures.pop(ip, None)
    return attempts


def _basic(header: str) -> str | None:
    if not header.lower().startswith("basic "):
        return None
    try:
        name, _, password = base64.b64decode(header[6:], validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return name if password_ok(admin_users(), name, password) else None


@functools.cache
def _userinfo_endpoint() -> str:
    url = os.environ.get("OIDC_METADATA_URL", "")
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return json.load(r)["userinfo_endpoint"]
    except (OSError, ValueError, KeyError) as e:
        raise HTTPException(503, "The login provider is not reachable.") from e


_token_cache: dict[str, tuple[float, str | None]] = {}


def _bearer(header: str) -> str | None:
    if not header.lower().startswith("bearer "):
        return None
    token = header[7:].strip()
    key = hashlib.sha256(token.encode()).hexdigest()
    cached = _token_cache.get(key)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    request = urllib.request.Request(_userinfo_endpoint(),
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=5) as r:
            claims = json.load(r)
    except urllib.error.HTTPError:
        return None            # the provider rejected the token
    except (OSError, ValueError) as e:
        raise HTTPException(503, "The login provider is not reachable.") from e
    email = claims.get("email")
    actor = None
    if oidc_allowed(email, claims.get("eduperson_entitlement"), claims.get("email_verified")):
        actor = (email or str(claims.get("sub"))).lower()
    if len(_token_cache) > 1000:
        _token_cache.clear()
    _token_cache[key] = (time.monotonic() + 60, actor)   # at most 1 minute of stale rights
    return actor


def current_admin(request: Request) -> str:
    """Dependency: the id of the authenticated administrator, or 401/429."""
    ip = _client_ip(request)
    if len(_recent_failures(ip)) >= MAX_FAILURES:
        raise HTTPException(429, "Too many failed logins. Try again later.",
                            headers={"Retry-After": str(FAILURE_WINDOW)})
    mode = os.environ.get("AUTH_MODE", "oidc")
    header = request.headers.get("authorization", "")
    if mode == "password":
        actor, challenge = _basic(header), 'Basic realm="data portal"'
    elif mode == "oidc":
        actor, challenge = _bearer(header), "Bearer"
    else:
        raise HTTPException(500, f"Unknown AUTH_MODE '{mode}'.")
    if actor is None:
        _failures[ip].append(time.monotonic())
        time.sleep(1.0)  # slow down guessing; this runs in a worker thread
        raise HTTPException(401, "Invalid or missing credentials.",
                            headers={"WWW-Authenticate": challenge})
    return actor


# ---------------------------------------------------------------- helpers

async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(413, f"Upload larger than {MAX_BYTES / 1e6:g} MB.")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise HTTPException(413, f"Upload larger than {MAX_BYTES / 1e6:g} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


@app.exception_handler(ValidationError)
async def _validation_error(_: Request, e: ValidationError):
    return JSONResponse({"detail": str(e)}, status_code=422)


@app.exception_handler(sa.exc.DBAPIError)
async def _database_error(_: Request, e: sa.exc.DBAPIError):
    diag = getattr(e.orig, "diag", None)
    message = (diag and diag.message_primary) or str(e.orig)
    return JSONResponse({"detail": f"The database rejected the data; nothing was inserted: "
                                   f"{message}"}, status_code=400)


# ---------------------------------------------------------------- endpoints

@router.get("/health")
def health():
    return {"ok": True}


@router.post("/cv-files")
async def upload_cv_file(request: Request, data_file_id: int, filename: str,
                         allow_repeat: bool = False, actor: str = Depends(current_admin)):
    """Store a two-column (V, A) file as the points of an existing measurement."""
    name = os.path.basename(filename.replace("\\", "/"))[:255]
    if not name:
        raise HTTPException(400, "filename is required.")
    data = await _body(request)

    def work():
        points = parse_cv_file(data)
        if not allow_repeat and name_was_uploaded(engine(), name):
            raise HTTPException(409, f"A file named {name!r} was uploaded before "
                                     "(send allow_repeat=true to upload it again).")
        insert_cv_file(engine(), points, data_file_id=data_file_id, actor=actor,
                       filename=name, method="api")
        return {"data_file_id": data_file_id, "n_points": len(points), "filename": name}

    return await run_in_threadpool(work)


@router.post("/tables/{table}")
async def insert_rows(table: str, request: Request, on_conflict: Literal["error", "skip"] = "error",
                      actor: str = Depends(current_admin)):
    """Insert rows (CSV or a JSON list of objects) into one table, all or nothing."""
    data = await _body(request)
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()

    def work():
        if table not in [r.name for r in list_relations(engine(), include_views=False)]:
            raise HTTPException(404, f"There is no table {table!r}.")
        try:
            if content_type == "application/json":
                rows = json.loads(data)
                if not (isinstance(rows, list) and all(isinstance(r, dict) for r in rows)):
                    raise ValueError("expected a JSON list of objects")
                df = pd.DataFrame(rows)
            elif content_type in ("text/csv", "text/plain"):
                df = read_csv_bytes(data)
            else:
                raise ValueError("Content-Type must be text/csv or application/json")
        except (ValueError, pd.errors.ParserError, pd.errors.EmptyDataError) as e:
            raise HTTPException(400, f"Cannot read the body: {e}") from e
        ids: list[dict] = []
        n = insert_dataframe(engine(), table, df, actor=actor, method="api",
                             on_conflict=on_conflict, new_ids=ids)
        return {"table": table, "inserted": n, "submitted": len(df.dropna(how='all')),
                "ids": ids}

    return await run_in_threadpool(work)


app.include_router(router)
