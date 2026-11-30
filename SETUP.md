# Wedding RSVP app — setup

The app runs on Render as a **Web Service** with a **Postgres** database.
Until Twilio and email are connected it runs in *test mode*: codes and emails are written to the Render log instead of sent.

## Environment variables (Render → service → Environment)

| Variable | What it is |
|---|---|
| `SECRET_KEY` | Any long random string (Render can generate one) |
| `DATABASE_URL` | Internal URL of your Render Postgres database |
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
- Start command: `gunicorn app:app --workers 2 --threads 4 --timeout 60`

## Pages
- `/` landing + name search · `/verify/<id>` text code · `/rsvp` reply · `/rsvp/done` thank-you
- `/details` the full wedding-details page
- `/admin` dashboard (guests, upload list, register guests, export, settings)
