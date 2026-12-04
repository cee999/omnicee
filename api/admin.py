"""Owner-only API key management.

Guarded by the *owner* credential (APP_ACCESS_TOKEN) specifically, not by any
login session: email sign-in is open to anyone, so a session proves nothing
about being the owner.
"""

from __future__ import annotations

import asyncio
import re
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from contracts.api_v1 import ApiKeyCreated, ApiKeyInfo, ApiKeyList
from services.apikeys import NAME_MAX, ApiKeyService, clean_name
from services.auth import AuthService

KEY_ID_RE = re.compile(r"^[0-9a-f]{8}$")


def require_owner(request: Request) -> None:
    auth: AuthService | None = getattr(request.app.state, "auth", None)
    if auth is None:
        raise HTTPException(503, "service starting")
    bearer_raw = request.headers.get("authorization") or ""
    bearer = bearer_raw[7:].strip() if bearer_raw.lower().startswith("bearer ") else None
    if not (auth.check_app_token(request.headers.get("x-app-token")) or auth.check_app_token(bearer)):
        raise HTTPException(403, "owner credential required")


router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_owner)])


class CreateKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=NAME_MAX)


def _svc(request: Request) -> ApiKeyService:
    svc = getattr(request.app.state, "apikeys", None)
    if svc is None:
        raise HTTPException(503, "service starting")
    return svc


@router.post("/api-keys", response_model=ApiKeyCreated, response_model_by_alias=True, status_code=201)
async def create_key(body: CreateKeyRequest, request: Request) -> ApiKeyCreated:
    """Mint a key for a client. The plaintext is in this response only."""
    if clean_name(body.name) is None:
        raise HTTPException(422, "name must be printable text")
    rec = await asyncio.to_thread(_svc(request).create, body.name)
    if rec is None:
        raise HTTPException(503, "key store unavailable; no key was created")
    return ApiKeyCreated(**rec)


@router.get("/api-keys", response_model=ApiKeyList, response_model_by_alias=True)
async def list_keys(request: Request) -> ApiKeyList:
    rows = await asyncio.to_thread(_svc(request).list_keys)
    if rows is None:
        raise HTTPException(503, "key store unavailable")
    return ApiKeyList(keys=[ApiKeyInfo(key_id=r["keyId"], name=r.get("name", ""),
                                       created_at=int(r.get("createdAt", 0)),
                                       revoked_at=r.get("revokedAt")) for r in rows])


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_key(key_id: str, request: Request) -> None:
    if not KEY_ID_RE.match(key_id):
        raise HTTPException(422, "invalid key id")
    if not await asyncio.to_thread(_svc(request).revoke, key_id, int(time.time() * 1000)):
        raise HTTPException(404, "no active key with that id")
