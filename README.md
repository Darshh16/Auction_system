# Boundary Auction Desk

A responsive, operator-led auction system for society cricket leagues. It brings player registration, team purses, live paddle entry, sold/unsold decisions, audit history, reports and a read-only projector display into one source of truth.

The project follows the attached PRD's Django-first direction: Django templates and vanilla JavaScript, Django ORM, SQLite locally, PostgreSQL + Redis for production, and Channels WebSockets for live screens.

## What is implemented

- **Admin workspace:** login-protected dashboard, multiple auctions, auction setup, flexible team and category management, player review, pool management and an append-only audit trail.
- **Player portal:** mobile-first registration with OTP verification, a verified-phone session, profile and optional photo submission, and a pending-review acknowledgement.
- **OTP modes:** local development OTP (hash-backed, rate-limited and shown only when `DEBUG=1` and `OTP_MODE=console`) or a Twilio Verify adapter for production.
- **Auction engine:** explicit Ready/Live/Paused/Completed transitions; manual player selection; fixed increments; purse and squad checks; one operator recording physical paddle raises; bid idempotency keys and stale-version checks. The player review list and console pool search are paginated/server-filtered.
- **Atomic sales:** sale record, team allocation, purse deduction, squad update and audit entry happen inside one database transaction. Bids do not spend purse.
- **Unsold rounds:** unsold players remain in a dedicated queue and can only be selected again in a later round. Sold players cannot re-enter the pool unless an eligible audited sale reversal is performed.
- **Correction controls:** reverse the latest eligible bid without deleting it; reverse only the latest safe sale, with a reason, purse restoration and audit record.
- **Projector:** unique token URL, read-only safe snapshot, high-contrast team purse board, live player/bid state, recent sales, squads, auction progress and connection status. It contains no player mobile numbers or admin notes.
- **Live sync:** Channels WebSockets broadcast version changes; console and projector re-fetch the persisted snapshot after updates, reconnect or tab return. A six-second fallback refresh is used when the socket is unavailable.
- **Reports:** CSV exports for squads, purses, sold/unsold players, registrations and bid history; printable HTML can be printed or saved as PDF.
- **Automated tests:** domain rules, purse atomicity, bid ordering, idempotency, round rules, pause/resume, corrections, public-data privacy, OTP and registration flow.

## Quick start (local development)

### Requirements

- Python 3.12+ (tested with Python 3.13)
- `pip`
- A modern browser

No Node.js, external CSS CDN or frontend build step is required.

### 1. Create a virtual environment and install dependencies

From the project root:

```bash
python -m venv .venv

# macOS / Linux
source .venv/bin/activate

# Windows PowerShell
# .venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Configure local settings

```bash
cp .env.example .env
```

The project reads `.env` automatically. The example is set up for local SQLite and development OTP. Keep `DEBUG=1` for local use. Do not use development OTP or the development secret in a public deployment.

### 3. Create the database

```bash
python manage.py migrate
```

### 4. Create an operator login

For an empty workspace:

```bash
python manage.py createsuperuser
```

The account must be marked **Staff status** to use the operator dashboard. `createsuperuser` does this automatically.

Or seed a local demo auction and a staff/superuser account (recommended for first evaluation):

```bash
python manage.py seed_demo --username operator --password 'Choose-A-Local-Password-2026'
```

The command creates six sample teams, 18 synthetic player profiles, categories, one example sale, one unsold player, a live player with an opening bid and an operator account. It refuses to run with `DEBUG=0`. `--reset` replaces only the seeded demo auction:

```bash
python manage.py seed_demo --username operator --password 'Choose-A-Local-Password-2026' --reset
```

**This workspace's live preview account:** username `operator`, password `CricketDemo!2026`. This is a local demo credential only. Change it or remove the seeded database before any deployment. The demo player phone numbers are synthetic and must not be used for SMS.

### 5. Start the application

```bash
python manage.py runserver 0.0.0.0:8000
```

Open `http://127.0.0.1:8000/`. Django's `runserver` uses Daphne/ASGI in this setup, so WebSockets work locally with the in-memory Channels layer.

### 6. Try the full workflow

1. Sign in to the admin workspace.
2. Create an auction from **Create auction**, enter its rules and optionally paste team names (one per line).
3. Open **Registration** from the auction setup page. Share `/register/<auction-id>/` with players.
4. On a local registration page, enter an Indian mobile number. In console OTP mode, the six-digit developer code is displayed on the page and printed to the server console. It is never stored in plain text.
5. In **Players & registrations**, approve a submitted profile. Choose a category and base price to add the approved player to the auction pool.
6. Add at least two active teams. Check the common purse, increment, squad limit and player categories.
7. Mark the auction **Ready**, then start it when the venue and projector are set.
8. In **Auction console**, select a player manually, start bidding, and press the relevant team button for each observed physical paddle raise.
9. Confirm **Sold** to deduct purse, or use **Unsold** when there is no active accepted bid. Start a later round before re-auctioning an unsold player.
10. Open the read-only projector URL from the console on the venue screen. Test pause/resume, timer, refresh/reconnect and the CSV/print reports before auction day.

## Main routes

| Route | Purpose |
| --- | --- |
| `/login/` | Staff operator login |
| `/` | Admin dashboard |
| `/auctions/new/` | Create an auction |
| `/auctions/<uuid>/` | Auction configuration and readiness checklist |
| `/auctions/<uuid>/teams/` | Team setup and team history links |
| `/auctions/<uuid>/players/` | Registration review and auction-pool management |
| `/auctions/<uuid>/categories/` | Manual category setup |
| `/auctions/<uuid>/console/` | Private Auction Master console |
| `/register/<uuid>/` | Public mobile registration portal |
| `/display/<uuid>/<token>/` | Tokenized, read-only projector display |
| `/auctions/<uuid>/reports/` | Reports, CSV downloads and print layout |
| `/auctions/<uuid>/audit/` | Append-only critical action history |
| `/django-admin/` | Django's staff-only data administration |

## Business rules and interpretation notes

- Money is stored as **integer whole rupees**, never floating point.
- The first accepted bid equals the attempt's base price. Each later accepted bid equals the previous active bid plus the auction's fixed increment.
- The current leading team cannot bid again until another team takes the lead. The server rechecks status, purse and squad size for every bid.
- V1 uses one common squad limit per auction; changing it before Live propagates to every team. Per-team overrides are not enabled.
- A confirmed sale is the only event that deducts purse. Remaining purse is reconciled against confirmed sales in reports.
- A player is represented once in the global profile table and has a separate registration per auction. A verified mobile is unique across profiles; if one person needs multiple player profiles on the same number, the data model/registration policy must be extended deliberately.
- Unsold players can be selected only in a later numbered round. The console never auto-selects a player.
- Unsold requires no active accepted bid. If a paddle was entered incorrectly, reverse the latest eligible bid with a reason first. A player with bid history cannot be silently returned to the pool.
- Sale reversal is deliberately conservative: it is only available for the latest safe sale, while no current player or later player attempt depends on it.
- The timer is manual and visual. Expiry never sells or marks a player Unsold.
- `is_staff` controls the initial operator role. The data layout keeps auctions separate; separate admin/Auction Master accounts can be introduced later.

## Automated tests

Run:

```bash
python manage.py test auction -v 2
```

The tests cover first/subsequent bid math and sequence numbers, repeated leading-team bids, stale versions and idempotent retries, low purse and squad limit, sale deduction, unsold/re-auction visibility, bid undo, sale reversal, pause/resume timer behavior, public snapshot contact privacy, server-filtered console search/pagination, development OTP single-use and the registration API flow.

Run Django's development checks with:

```bash
python manage.py check
```

## Production deployment

Do not use SQLite, the in-memory Channels layer, console OTP, local demo credentials or ephemeral media storage for a live venue deployment. Use a persistent PostgreSQL database, Redis, ASGI/WebSockets, HTTPS and persistent media storage.

### Environment variables

Set these through the deployment platform's secret/environment UI (not in source control):

```dotenv
DEBUG=0
SECRET_KEY=<at-least-50-random-characters>
ALLOWED_HOSTS=auction.example.in
CSRF_TRUSTED_ORIGINS=https://auction.example.in
TIME_ZONE=Asia/Kolkata

DB_ENGINE=postgresql
DB_NAME=society_auction
DB_USER=<postgres-user>
DB_PASSWORD=<postgres-password>
DB_HOST=<postgres-host>
DB_PORT=5432

REDIS_URL=rediss://:<redis-password>@<redis-host>:<port>/0

OTP_MODE=twilio
OTP_EXPIRY_SECONDS=300
OTP_TWILIO_ACCOUNT_SID=<account-sid>
OTP_TWILIO_AUTH_TOKEN=<secret-token>
OTP_TWILIO_VERIFY_SERVICE_SID=<verify-service-sid>

SECURE_SSL_REDIRECT=1
SESSION_COOKIE_SECURE=1
CSRF_COOKIE_SECURE=1
```

Production settings intentionally fail fast if DEBUG is off but PostgreSQL, Redis, a strong secret or Twilio Verify credentials are missing. `channels-redis` is the production channel layer. Configure your reverse proxy/load balancer to support WebSocket upgrade headers and forward the HTTPS scheme correctly.

### Build and launch

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy
daphne -b 0.0.0.0 -p 8000 society_auction.asgi:application
```

Run migrations and static collection as a deploy/release step. Put the service behind HTTPS. Ensure the web process can write to temporary upload space, then configure durable object storage for player and team images (the starter app uses Django's local media storage). Schedule PostgreSQL backups, test a restore, and export reports before auction day. The in-memory Channels layer is explicitly unsuitable for multiple production workers.

### SMS / OTP provider setup

The included adapter uses **Twilio Verify**. Create a Verify Service, configure account SID/auth token/service SID, confirm the account and messaging setup are approved for the intended Indian recipients, then test delivery, expiry, retry and spend limits before inviting players. Indian SMS delivery may require provider, sender/template and DLT compliance steps. Never reveal provider secrets or OTPs in logs in production. If using another Indian provider, replace the provider calls in `auction/otp.py` while keeping its normalized-phone, expiry, hashing/provider-managed verification and rate-limit contract.

## Operational checklist for auction day

- Rehearse a full mock auction on the production-like database and network.
- Check every team has the common starting purse and correct squad limit.
- Approve players, assign categories, verify base prices and remove withdrawn players.
- Open the projector link in a separate browser/device; verify reconnect and full-screen at the actual venue resolution.
- Keep the Auction Master console on a stable machine/power supply. Captains continue to use physical paddles; only the operator records bids.
- Pause the auction before investigating a questionable action. Use the audited undo/reversal reason flow rather than editing live records in Django admin.
- Export the purse and squad reports before the event and after the last sale.
- Keep a tested manual fallback for venue internet or hosting outage.

## Known deployment boundary

This is a complete local-first implementation and a production-shaped starter, not a substitute for a venue rehearsal. The default media backend is local filesystem; configure durable object storage for production. Twilio Verify must be configured and tested before public registration. PDF is delivered through the browser's print/save-as-PDF flow; CSV exports are generated directly by the application. Redis is required for production WebSockets; local development intentionally uses one-process in-memory Channels.
