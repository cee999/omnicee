"""Socket.IO connect gate: the stream carries the same data as the REST reads, so
it must follow the same policy -- open only when PUBLIC_DASHBOARD_READ, otherwise
a valid app token or email session, supplied via the client's ``auth`` payload."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import socketio.exceptions

from api import server
from config import Settings
from services.auth import AuthService
from tests.test_auth import _StubDB

APP_TOKEN = "app-token-for-tests"
SESSION = "session-token-for-tests"


def _connect(monkeypatch, *, public: bool, auth, engine=object()):
    cfg = Settings(NODE_ENV="test", APP_ACCESS_TOKEN=APP_TOKEN, PUBLIC_DASHBOARD_READ=public)
    db = _StubDB()
    db.sessions[SESSION] = {"email": "ops@example.com",
                            "expiresAt": datetime.now() + timedelta(hours=1)}
    state = SimpleNamespace(auth=AuthService(cfg, db), settings=cfg, engine=engine)  # type: ignore[arg-type]
    emit = AsyncMock()
    monkeypatch.setattr(server.sio, "omnicee_state", state, raising=False)
    monkeypatch.setattr(server.sio, "emit", emit)
    asyncio.run(server.connect("sid-1", {}, auth))
    return emit


@pytest.mark.parametrize("auth", [None, {}, "junk", {"appToken": "wrong"},
                                  {"sessionToken": "expired-or-unknown"}, {"appToken": ""}])
def test_refused_without_valid_credentials_when_not_public(monkeypatch, auth):
    with pytest.raises(socketio.exceptions.ConnectionRefusedError):
        _connect(monkeypatch, public=False, auth=auth)


def test_valid_app_token_or_session_is_accepted(monkeypatch):
    for auth in ({"appToken": APP_TOKEN}, {"sessionToken": SESSION}):
        emit = _connect(monkeypatch, public=False, auth=auth)
        emit.assert_awaited_once_with("engine_ready", {"ok": True}, to="sid-1")


def test_public_dashboard_read_opens_the_stream(monkeypatch):
    emit = _connect(monkeypatch, public=True, auth=None)
    emit.assert_awaited_once()


def test_reports_engine_not_ready_instead_of_claiming_ready(monkeypatch):
    emit = _connect(monkeypatch, public=True, auth=None, engine=None)
    emit.assert_awaited_once_with("engine_ready", {"ok": False}, to="sid-1")


def test_refused_while_service_is_still_starting(monkeypatch):
    monkeypatch.setattr(server.sio, "omnicee_state", SimpleNamespace(), raising=False)
    with pytest.raises(socketio.exceptions.ConnectionRefusedError):
        asyncio.run(server.connect("sid-1", {}, None))


def test_socket_state_is_wired_even_without_the_engine(monkeypatch):
    """Regression: state was only set by start_backend(), so DISABLE_ENGINE=1 (and
    NODE_ENV=test) left every socket refused as 'service starting'."""
    from fastapi.testclient import TestClient

    from api.app import app
    from config import reset_settings_cache

    # Without NODE_ENV=test the lifespan would boot the real feeds and engine.
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("APP_ACCESS_TOKEN", APP_TOKEN)
    reset_settings_cache()
    monkeypatch.setattr(server.sio, "omnicee_state", None, raising=False)
    try:
        with TestClient(app):
            assert server.sio.omnicee_state is app.state
            assert getattr(app.state, "engine", None) is None  # genuinely engine-less
    finally:
        reset_settings_cache()
