# Wedding RSVP app — setup

The app runs on Render's **free** web service. Guest data is a small SQLite database that is backed up to
**Cloudflare R2** after every change and restored from R2 whenever the app starts (Render's free disk is wiped on restart).
A dated backup copy is kept in R2 once a day under `wedding/backups/`.
Until Twilio and email are connected it runs in *test mode*: codes and emails are written to the Render log instead of sent.

## Environment variables (Render → service → Environment)

| Variable | What it is |
|---|---|
| `SECRET_KEY` | Any long random string (Render can generate one) |
| `R2_ACCOUNT_ID` | Cloudflare account ID (R2 overview page) |
| `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` | From an R2 API token with Object Read & Write on the bucket |
| `R2_BUCKET` | e.g. `wedding-rsvp` |
| `PUBLIC_URL` | e.g. `https://christopher-and-victoria.onrender.com` (used in email links) |
| `ADMIN_1_NAME` / `ADMIN_1_EMAIL` / `ADMIN_1_PASSWORD` | Chris's admin login and notification email |
| `ADMIN_2_NAME` / `ADMIN_2_EMAIL` / `ADMIN_2_PASSWORD` | Tori's admin login and notification email |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_VERIFY_SERVICE_SID` | Text verification (Twilio → Verify → Services) |
| `RESEND_API_KEY` | Email via Resend (resend.com → API Keys) |
| `MAIL_FROM` | e.g. `Christopher & Victoria <rsvp@yourdomain.com>` (the domain must be verified in Resend) |
| `MAIL_REPLY_TO` | Optional: where guest replies go, e.g. your own email |
| `DRAFT_BADGE` | Set to `0` to hide the "Draft" badge |

## Render settings
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app --workers 1 --threads 8 --timeout 60` (keep **one** worker: it owns the database file)
- Health check path: `/healthz`

## Pages
- `/` landing + name search · `/verify/<id>` text code · `/rsvp` reply · `/rsvp/done` thank-you
- `/details` the full wedding-details page
- `/admin` dashboard (guests, upload list, register guests, export, settings)
