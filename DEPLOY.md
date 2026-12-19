# Deployment notes — OMNICEE (single Python service)

The backend is one Python ASGI app (`api.app:asgi`): FastAPI REST +
python-socketio + the live engine, all in one uvicorn process. The Node
runtime was fully retired.

## Render (recommended)

Use the Blueprint in [`render.yaml`](render.yaml) — it builds the React app,
installs `requirements.txt`, and starts uvicorn with the right env vars.
Manual equivalent for a single Web Service:

- **Build:** `pip install --no-cache-dir -r requirements.txt && npm --prefix webapp-react install --include=dev && npm --prefix webapp-react run build`
- **Start:** `uvicorn api.app:asgi --host 0.0.0.0 --port $PORT` (working dir: repo root)
- **Health check:** `/health`

Required env vars (see [`.env.example`](.env.example) for the full list):
`EA_SECRET`, `MONGODB_URI` (both required in `NODE_ENV=production`).

## Email login (Brevo one-time codes)

Sign-in is a normal OTP flow: the user enters an email, receives a 6-digit
code that expires in 10 minutes, enters it, and gets a 30-day session on that
device. Codes are single-use, locked after 5 wrong guesses, and stored only as
peppered hashes. Delivery uses Brevo's transactional email API.

One-time setup:

1. **Brevo account** -> *SMTP & API* -> create an **API key** (v3) and set it as `BREVO_API_KEY`.
2. **Verify a sender** in Brevo (*Senders, Domains & Dedicated IPs*). `EMAIL_FROM`
   (default `OMNICEE <noreply@omnicee.app>`) **must be a verified sender or on an
   authenticated domain**, otherwise Brevo rejects every send and users see
   "Email delivery failed". Authenticate the domain (SPF + DKIM) so codes reach
   the inbox rather than spam.
3. Set **`OTP_PEPPER`** to a private random value, for example
   `python -c "import secrets; print(secrets.token_hex(32))"`. Production refuses to
   boot with the public default. Changing it later only invalidates codes that are
   currently pending.
4. Keep **`ALLOW_DEV_OTP=false`** in production (it prints codes on screen for local work).
5. Check your Brevo plan's daily sending limit; each sign-in sends one email, and
   the app allows at most 8 codes per email per day and 20 per IP per hour.

Failure behaviour is deliberate and visible, never silent: Brevo rejecting a send
returns HTTP 502 ("email delivery failed"); the database being unreachable returns
HTTP 503 and **no email is sent** (a code that cannot verify is never mailed).
Login needs MongoDB (`MONGODB_URI`) because codes and sessions live there.

Smoke test after deploying: open the app, request a code for your own address,
sign in, then `POST /api/auth/email/logout` (the Sign out button) and confirm
the session stops working.

## Bare metal / VPS (systemd)

Create `/etc/systemd/system/omnicee.service`:

```ini
[Unit]
Description=OMNICEE trading service (Python)
After=network.target

[Service]
Type=simple
User=your-user
WorkingDirectory=/path/to/omnicee
Environment=NODE_ENV=production
Environment=PYTHONPATH=/path/to/omnicee
ExecStart=/usr/bin/python3 -m uvicorn api.app:asgi --host 0.0.0.0 --port 8000
Restart=on-failure
RestartSec=10
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable omnicee
sudo systemctl start omnicee
sudo journalctl -u omnicee -f
```

## Notes

- `DISABLE_ENGINE=1` gives the old stateless-brain mode (REST API only, no
  live loop) — useful for debugging the API surface in isolation.
- For durable persistence enable MongoDB and set `MONGODB_URI`.
- A lightweight market/candles cache is persisted to `.cache/` at the working
  directory root (gitignored — never commit it).

*** End of file
