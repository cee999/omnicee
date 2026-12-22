# Security

## Reporting a problem

Email the maintainer (James Yelbert) privately with the steps to reproduce it. Please do not open a public issue for a vulnerability. You will get an acknowledgement, and a fix or a plan.

## What is protected, and how

| Area | Protection |
|------|------------|
| **Sign-in** | Email one-time codes: 6 digits from a cryptographic random source, valid 10 minutes, 5 attempts, resend cooldown, per-email and per-IP daily and hourly limits. Codes are stored only as a keyed hash (HMAC-SHA-256 with a private pepper). |
| **Sessions** | 256-bit random tokens, valid 30 days, stored only as a SHA-256 hash, so a leaked database cannot be replayed as logins. Logout revokes immediately. |
| **Who can sign in** | Open by default. Set `ALLOWED_EMAILS` and/or `ALLOWED_EMAIL_DOMAINS` to restrict it. A refused address gets the same reply as an allowed one, so the list is not revealed. |
| **API access** | Every `/api` route needs a credential unless it is on a short, explicit public list. Unknown routes fail closed. Doubled slashes cannot dodge the check. |
| **Owner functions** | API-key management needs the owner token (`APP_ACCESS_TOKEN`), which a normal login session never satisfies. Secrets are compared in constant time. |
| **Broker bridge** | The MT5 routes need `EA_SECRET`; without it they refuse every request. |
| **Rate limits** | Per-IP flood guard before authentication, then per-user limits for reads, writes, login and the bridge. |
| **Browser policy** | Scripts only from this app and TradingView's embed. Connections only to this app, its own websocket and the economic-calendar feed. No inline scripts, no `eval`, no framing, no wildcard hosts. HSTS in production. |
| **Input** | Request bodies are validated and bounded. Validation errors never echo what was sent. News feed XML is parsed with entity expansion disabled, and article links open only if they are `http(s)`. |
| **Data** | API keys and secrets live in environment variables, never in the repo. `.env` is untracked. |

## Checkpoints

Run all of them with one command:

```bash
pip install -r requirements-dev.txt bandit pip-audit
bash scripts/security_check.sh
```

It runs static analysis (bandit), Python and JavaScript dependency audits, a secrets scan of the files and the full git history, the security regression tests, and the complete test suites. It exits non-zero if anything fails, so it can gate a release or a CI job.

## Operating checklist

- Production requires `EA_SECRET`, `MONGODB_URI` and a private `OTP_PEPPER`; the server refuses to start without them.
- Set `ALLOWED_EMAIL_DOMAINS` to your organisation's domain for a private deployment.
- Rotate any key or token that has ever been pasted into a chat, ticket or log.
- Keep the service on HTTPS only (Render does this by default).
