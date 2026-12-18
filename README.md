# KrishiSetu

KrishiSetu is a FastAPI + SQLAlchemy + Jinja2 web platform helping Karnataka farmers discover agricultural support schemes, evaluate deterministic eligibility criteria, track document readiness, prepare application action plans, and maintain self-reported application tracking records—alongside a role-restricted department oversight dashboard.

> **Disclaimer:** Eligibility assessments, document readiness, and application tracking statuses are preliminary and self-reported. KrishiSetu is not connected to live government portals and does not issue official government approvals.

## Setup & Installation

```powershell
# 1. Activate the virtual environment
.\venv\Scripts\Activate.ps1

# 2. (If creating a fresh environment) install dependencies
pip install -r requirements.txt

# 3. Initialize and idempotently seed the database (synthetic demo + verified schemes)
python scripts\seed_db.py

# 4. Run the application
uvicorn app.main:app --reload
```

## Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite:///data/krishisetu.db` | SQLAlchemy database connection URL |
| `KRISHISETU_SECRET_KEY` | Ephemeral per-process random | HMAC-SHA256 signing key for session tokens (set a persistent secret in production) |
| `KRISHISETU_TOKEN_TTL_SECONDS` | `28800` (8 hours) | Token and session cookie lifetime |
| `KRISHISETU_COOKIE_SECURE` | `false` | Set `true` under HTTPS in production |
| `KRISHISETU_CORS_ORIGINS` | `http://localhost:8000,http://127.0.0.1:8000` | Comma-separated allowed CORS origins |
| `KRISHISETU_LOGIN_MAX_ATTEMPTS` | `5` | Max login attempts per window |
| `KRISHISETU_LOGIN_WINDOW_SECONDS` | `60` | Login rate-limit sliding window (seconds) |
| `KRISHISETU_REGISTER_MAX_ATTEMPTS` | `5` | Max registration attempts per IP per window |
| `KRISHISETU_REGISTER_WINDOW_SECONDS` | `300` | Registration rate-limit sliding window (seconds) |

## Demo Accounts (Creating Locally)

No hardcoded production credentials are committed. Create demo accounts locally:
- **Farmer:** Register via `/register` or `POST /api/auth/register`.
- **Department Officer / Admin:** Bootstrap via `app.services.auth_service.create_staff_or_admin_user(...)` in a local Python shell or via an `admin` calling `POST /api/admin/users`.

## Running Tests

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Known Limitations
- No live integration with government portals (FRUITS, Bhoomi RTC, JanSamarth, PMFME).
- `PMFME` operational continuation beyond FY 2025–26 is marked `unconfirmed`.
- Rate limiting uses an in-process sliding window (suitable for single-instance deployments).
- Browser E2E DOM interactions were not executed in a headless browser; backend and template rendering are covered by automated `unittest` suites.

## Twilio WhatsApp Sandbox Setup
- Set `KRISHISETU_TWILIO_ACCOUNT_SID`, `KRISHISETU_TWILIO_AUTH_TOKEN`, and `KRISHISETU_TWILIO_WHATSAPP_FROM` (must match your Twilio Sandbox WhatsApp number, e.g., `whatsapp:+14155238886`) in `.env`.
- In the Twilio Console Sandbox settings ("When a message comes in"), configure the webhook URL as:
  `https://YOUR-NGROK-DOMAIN/api/whatsapp/twilio/webhook` (HTTP `POST`).
