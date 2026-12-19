"""Load test for the real OMNICEE ASGI app (REST + Socket.IO + engine + EA bridge).

Two processes, so the load generator does not steal the server's event loop:

    python scripts/loadtest.py server            # terminal 1: app on :8765
    python scripts/loadtest.py run [options]     # terminal 2: generate load

The server mode needs NO internet and NO MongoDB: it uses an in-memory Mongo
(mongomock), captures the login e-mail instead of calling Brevo, switches the
outbound market-data feeds off and seeds synthetic candle history so the
analysis engine actually runs. Prices then arrive the way they do in
production from the MT5 bridge: POST /api/ea/prices.

What it measures: latency percentiles per traffic class, HTTP status mix,
tick ingest throughput, Socket.IO delivery, event-loop lag (a /health probe
every 100 ms) and server memory. Numbers are only as good as the host; a
mongomock database is far faster than a network round trip to Atlas, so treat
the figures as a floor for the Python service, not a promise about Atlas.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
MAIL = Path(os.environ.get("LOADTEST_MAIL", "/tmp/loadtest_mail.txt"))
EA_SECRET = "loadtest-ea-secret"
EMAIL = "loadtest@example.com"
START_PRICES = {"BTCUSDT": 60000.0, "ETHUSDT": 3000.0, "XAUUSD": 2000.0, "USOIL": 75.0,
                "UUP": 28.0, "EURUSD": 1.08, "GBPUSD": 1.27, "USDJPY": 150.0}
TF_MS = {"M15": 900_000, "H1": 3_600_000, "H4": 14_400_000, "D1": 86_400_000}
READ_ENDPOINTS = [
    "/api/market", "/api/signals", "/api/health", "/api/heatmap", "/api/levels", "/api/stats",
    "/api/engine", "/api/outlook", "/api/desk-brief", "/api/sentiment", "/api/news",
    "/api/calendar", "/api/watchlist", "/api/learning", "/api/equity-curve", "/api/hurst",
    "/api/audit-trail", "/api/feed-health", "/api/system-status", "/api/cache/status",
    "/api/candles?symbol=EURUSD&timeframe=M15", "/api/candles?symbol=XAUUSD&timeframe=H1",
]


# ----------------------------------------------------------------- server mode
def run_server() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    env = {
        "NODE_ENV": "development", "MONGODB_URI": "mongodb://loadtest", "BREVO_API_KEY": "x",
        "OTP_PEPPER": "loadtest-pepper", "EA_SECRET": EA_SECRET, "PUBLIC_DASHBOARD_READ": "false",
        "ANALYSIS_INTERVAL_MS": os.environ.get("ANALYSIS_INTERVAL_MS", "5000"),
        "DISABLE_DERIV": "1", "DISABLE_EXCHANGERATE": "1", "DISABLE_TREASURY": "1",
        "DISABLE_YAHOO_QUOTES": "1", "DISABLE_TRADINGVIEW": "1", "DISABLE_BIQUOTE": "1",
        "DISABLE_FRANKFURTER": "1",
    }
    for k, v in env.items():
        os.environ.setdefault(k, v)
    if os.environ.get("LOADTEST_LIMITER", "on") == "off":
        os.environ["RATE_LIMIT_ENABLED"] = "false"

    import mongomock
    import uvicorn

    import services.auth as auth_mod
    import services.db as dbmod

    dbmod.MongoClient = mongomock.MongoClient

    class _Ok:
        status_code, text = 201, ""

    def _fake_brevo(url, **kw):  # capture the mail; never touch the network
        MAIL.write_text(kw["json"]["textContent"])
        return _Ok()

    auth_mod.httpx.post = _fake_brevo

    from api.app import app

    async def seed_history() -> None:
        while not hasattr(app.state, "feed_manager"):
            await asyncio.sleep(0.2)
        fm, rnd, now = app.state.feed_manager, random.Random(7), int(time.time() * 1000)
        for sym, px in START_PRICES.items():
            for tf, ms in TF_MS.items():
                candles, p = [], px
                for i in range(300, 0, -1):
                    o = p
                    p = max(o * (1 + rnd.gauss(0, 0.0015)), 1e-6)
                    candles.append({"time": (now // ms - i) * ms, "open": o,
                                    "high": max(o, p) * 1.0004, "low": min(o, p) * 0.9996,
                                    "close": p, "volume": rnd.uniform(500, 1500)})
                await fm.on_candles(sym, tf, candles, "seed")

    async def main() -> None:
        server = uvicorn.Server(uvicorn.Config("api.app:asgi", host="127.0.0.1", port=PORT,
                                               log_level="warning"))
        await asyncio.gather(server.serve(), seed_history())

    asyncio.run(main())


# -------------------------------------------------------------- generator mode
def pct(vals: list[float], q: float) -> float:
    if not vals:
        return float("nan")
    s = sorted(vals)
    return s[min(len(s) - 1, int(q * len(s)))]


def line(name: str, lat: list[float], codes: Counter, secs: float) -> str:
    ok = sum(n for c, n in codes.items() if isinstance(c, int) and c < 400)
    total = sum(codes.values())
    bad = {c: n for c, n in codes.items() if not (isinstance(c, int) and c < 400)}
    return (f"{name:<14} n={total:<7} rps={total / secs:7.1f}  p50={pct(lat, .5):7.1f}ms "
            f"p95={pct(lat, .95):7.1f}ms p99={pct(lat, .99):7.1f}ms max={max(lat or [0]):8.1f}ms  "
            f"ok={ok / max(total, 1) * 100:5.1f}%  non-2xx/3xx={bad or '-'}")


async def login(client) -> str:
    MAIL.unlink(missing_ok=True)
    r = await client.post(f"{BASE}/api/auth/email/request", json={"email": EMAIL})
    if r.status_code != 200:
        raise SystemExit(f"login request failed: {r.status_code} {r.text}")
    code = MAIL.read_text().split("code is ")[1][:6]
    r = await client.post(f"{BASE}/api/auth/email/verify", json={"email": EMAIL, "code": code})
    return r.json()["token"]


async def run_load(a: argparse.Namespace) -> int:
    import httpx
    import psutil
    import socketio

    skip = tuple(x for x in a.exclude.split(",") if x)
    endpoints = [e for e in READ_ENDPOINTS if not (skip and e.startswith(skip))]
    limits = httpx.Limits(max_connections=a.clients + a.producers + 20)
    async with httpx.AsyncClient(limits=limits, timeout=30) as client:
        token = await login(client)
        hdr = {"x-session-token": token}
        ea = {"x-ea-secret": EA_SECRET}
        server_ps = None
        for p in psutil.process_iter(["cmdline"]):
            if "loadtest.py" in " ".join(p.info["cmdline"] or []) and "server" in (p.info["cmdline"] or []):
                server_ps = p
        rss0 = server_ps.memory_info().rss / 1e6 if server_ps else float("nan")

        lat: dict[str, list[float]] = defaultdict(list)
        codes: dict[str, Counter] = defaultdict(Counter)
        ticks_ok = 0
        sock_msgs = 0
        sock_fail = 0
        stop = asyncio.Event()
        prices = dict(START_PRICES)
        rnd = random.Random(1)

        async def timed(kind: str, coro):
            t = time.perf_counter()
            try:
                r = await coro
                codes[kind][r.status_code] += 1
                lat[kind].append((time.perf_counter() - t) * 1000)
                return r
            except Exception as e:
                codes[kind][type(e).__name__] += 1
                lat[kind].append((time.perf_counter() - t) * 1000)

        async def producer(rate_per_s: float) -> None:
            nonlocal ticks_ok
            gap = 1.0 / rate_per_s if rate_per_s > 0 else 0.0
            while not stop.is_set():
                rows = []
                for sym in prices:
                    prices[sym] *= 1 + rnd.gauss(0, 0.00005)
                    spread = prices[sym] * 0.00004
                    rows.append({"symbol": sym, "bid": prices[sym] - spread, "ask": prices[sym] + spread})
                r = await timed("ea_ticks", client.post(f"{BASE}/api/ea/prices", json={"prices": rows}, headers=ea))
                if r is not None and r.status_code == 200:
                    ticks_ok += r.json().get("accepted", 0)
                await asyncio.sleep(gap)

        async def dashboard_user() -> None:
            await asyncio.sleep(rnd.uniform(0, 1.0))
            while not stop.is_set():
                await timed("dashboard", client.get(BASE + rnd.choice(endpoints), headers=hdr))
                await asyncio.sleep(rnd.uniform(0.4, 1.6))  # people poll, they do not spin

        async def lag_probe() -> None:
            while not stop.is_set():
                await timed("health_probe", client.get(f"{BASE}/health"))
                await asyncio.sleep(0.1)

        async def socket_user() -> None:
            nonlocal sock_msgs, sock_fail
            sio = socketio.AsyncClient(reconnection=False)

            @sio.on("*")
            async def _any(event, *args):
                nonlocal sock_msgs
                sock_msgs += 1

            try:
                await sio.connect(BASE, auth={"sessionToken": token}, socketio_path="socket.io",
                                  transports=["websocket"], wait_timeout=20)
            except Exception:
                sock_fail += 1
                return
            await stop.wait()
            await sio.disconnect()

        per_producer = a.tick_batches_per_s / max(a.producers, 1) if a.tick_batches_per_s else 0
        tasks = [asyncio.create_task(producer(per_producer)) for _ in range(a.producers)]
        tasks += [asyncio.create_task(dashboard_user()) for _ in range(a.clients)]
        tasks += [asyncio.create_task(socket_user()) for _ in range(a.sockets)]
        tasks.append(asyncio.create_task(lag_probe()))

        t0 = time.perf_counter()
        me = psutil.Process()
        srv_cpu0 = sum(server_ps.cpu_times()[:2]) if server_ps else 0.0
        me_cpu0 = sum(me.cpu_times()[:2])
        cpu = psutil.cpu_percent(interval=None)
        peak_rss = rss0
        while time.perf_counter() - t0 < a.duration:
            await asyncio.sleep(1)
            if server_ps:
                peak_rss = max(peak_rss, server_ps.memory_info().rss / 1e6)
        cpu = psutil.cpu_percent(interval=None)
        srv_cpu = (sum(server_ps.cpu_times()[:2]) - srv_cpu0) if server_ps else float("nan")
        me_cpu = sum(me.cpu_times()[:2]) - me_cpu0
        stop.set()
        secs = time.perf_counter() - t0
        await asyncio.gather(*tasks, return_exceptions=True)
        rss1 = server_ps.memory_info().rss / 1e6 if server_ps else float("nan")

        # engine / feed state after the run, from the server's own view
        sysstat = (await client.get(f"{BASE}/api/system-status", headers=hdr)).json()
        health = (await client.get(f"{BASE}/api/health", headers=hdr)).json()

    print(f"\n=== {a.name}: {a.duration}s, {a.producers} EA producers "
          f"({a.tick_batches_per_s or 'unpaced'} batches/s), {a.clients} dashboard users, "
          f"{a.sockets} sockets ===")
    for kind in ("ea_ticks", "dashboard", "health_probe"):
        if lat[kind]:
            print(line(kind, lat[kind], codes[kind], secs))
    print(f"tick ingest    accepted={ticks_ok} ({ticks_ok / secs:.0f} ticks/s)")
    print(f"sockets        connected={a.sockets - sock_fail}/{a.sockets} messages_received={sock_msgs}")
    print(f"server memory  start={rss0:.0f}MB peak={peak_rss:.0f}MB end={rss1:.0f}MB "
          f"(delta {rss1 - rss0:+.0f}MB); host cpu {cpu:.0f}%")
    served = sum(sum(c.values()) for c in codes.values())
    print(f"cpu split      server={srv_cpu:.1f}s ({srv_cpu / secs * 100:.0f}% of a core) vs "
          f"load-generator={me_cpu:.1f}s ({me_cpu / secs * 100:.0f}%) over {secs:.0f}s")
    if srv_cpu == srv_cpu and srv_cpu > 0:
        print(f"capacity       {served} requests used {srv_cpu:.1f}s of server CPU -> "
              f"~{served / srv_cpu:.0f} requests per CPU-second "
              f"(~{srv_cpu / served * 1000:.2f} ms CPU each); one dedicated core ~= "
              f"{served / srv_cpu:.0f} rps, plus websocket fan-out")
    print(f"engine         verdict keys: {sorted(sysstat)[:8]}")
    print(f"quoteGuard     {health.get('quoteGuard')}")
    hard_fail = sum(n for kind in codes.values() for c, n in kind.items()
                    if not isinstance(c, int) or c >= 500)
    print(f"HARD FAILURES (5xx / exceptions / timeouts): {hard_fail}")
    return 1 if hard_fail else 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["server", "run"])
    ap.add_argument("--name", default="load")
    ap.add_argument("--duration", type=int, default=40)
    ap.add_argument("--producers", type=int, default=4)
    ap.add_argument("--tick-batches-per-s", type=float, default=20.0,
                    help="total EA batches/s (each batch = 8 symbols); 0 = unpaced saturation")
    ap.add_argument("--clients", type=int, default=300, help="concurrent dashboard users")
    ap.add_argument("--sockets", type=int, default=100, help="concurrent Socket.IO clients")
    ap.add_argument("--exclude", default="", help="comma list of endpoint prefixes to leave out")
    a = ap.parse_args()
    if a.mode == "server":
        run_server()
    else:
        sys.exit(asyncio.run(run_load(a)))


if __name__ == "__main__":
    main()
