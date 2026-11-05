"""Regression: blocking I/O in handlers must not stall the shared event loop.

The service runs feeds, the engine and Socket.IO on ONE loop. A synchronous
Brevo/Mongo call inside an `async def` route freezes live prices for everyone.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from api.app import app
from config import reset_settings_cache
from services.auth import AuthService


@pytest.fixture
def slow_otp(monkeypatch):
    monkeypatch.setenv("NODE_ENV", "test")
    reset_settings_cache()

    def slow_request_otp(self, email, ip):
        time.sleep(1.0)  # stands in for a slow Brevo round trip
        return {"ok": True, "message": "code sent"}

    monkeypatch.setattr(AuthService, "request_otp", slow_request_otp)
    yield
    reset_settings_cache()


def test_slow_login_call_does_not_stall_the_event_loop(slow_otp):
    async def scenario() -> float:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                worst_gap = 0.0

                async def heartbeat() -> None:
                    nonlocal worst_gap
                    last = time.perf_counter()
                    while True:
                        await asyncio.sleep(0.02)
                        now = time.perf_counter()
                        worst_gap = max(worst_gap, now - last)
                        last = now

                beat = asyncio.create_task(heartbeat())
                r = await client.post("/api/auth/email/request", json={"email": "a@b.co"})
                beat.cancel()
                assert r.status_code == 200
                return worst_gap

    # If the handler blocked, one gap would be ~1.0s. Allow generous CI slack.
    assert asyncio.run(scenario()) < 0.5
