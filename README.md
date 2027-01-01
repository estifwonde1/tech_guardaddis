# Addis device check booking bot

Telegram booking bot for an independent device checking service in Addis Ababa. It serves buyers only. The bot uses aiogram 3 long polling, PostgreSQL, and Docker Compose.

## Setup

1. Create the bot in BotFather and copy its token.
2. Add the bot to a private team group. Give it permission to post messages. For group replies to Ask Us questions, enable group message visibility for the bot in BotFather (disable privacy mode), or make it an administrator.
3. Copy `.env.example` to `.env`, then set `BOT_TOKEN`, a long random `POSTGRES_PASSWORD`, and `DATABASE_URL` using that same password. Set `GROUP_ID` to the private team group chat ID (usually a negative number); it can be left blank while you use `/chatid` in the team group. Set `WORKER_IDS` to comma-separated positive Telegram user IDs for the three workers. Only these IDs can claim bookings, change booking status, or reply to Ask Us messages. The older `TEAM_GROUP_ID` variable is also accepted.
4. Edit `config.json` to set service prices, deposit amounts, service areas, `capacity_per_slot`, date/time slots, reminder timings, the maximum deposit submissions per booking, and the Telebirr and bank account details under `payment_accounts`. Reminder defaults are for bookings made at least 7 days ahead, 48 hours before the slot, and at 08:00 Africa/Addis_Ababa on the day; the bot checks for due reminders every 30 seconds. The deposit submission limit defaults to three attempts. Replace every bracketed payment account value before taking bookings. Each slot `id` must be unique. The current device check prices are 500 ETB for Single and 900 ETB for Package; Shop with me is 1200 ETB. Deposits are 100 ETB for Single and 150 ETB for Package or Shop with me.
5. Start the bot with `docker compose up --build`.

The database has no published host port and is reachable only on the Compose network. Compose requires `POSTGRES_PASSWORD`; it has no fallback. If the database volume already exists, changing `.env` alone does not rotate its stored password. To change the password on an existing volume, first start the database, then run `docker compose exec db psql -U booking -d booking -c "ALTER USER booking WITH PASSWORD 'NEW_LONG_RANDOM_PASSWORD';"`, and update both `POSTGRES_PASSWORD` and the password in `DATABASE_URL` in `.env` to match. Restart the bot with `docker compose up -d --force-recreate bot`.

In the configured team group, listed workers can use `/stats` to see user activity, new users, booking starts, and booking status totals. Activity uses Africa/Addis_Ababa dates. The bot stores user IDs, last-seen timestamps, and booking-start events for these counts; it does not store message text for analytics.

## Database backups

Create a compressed custom-format PostgreSQL dump in `backups/`. The script uses a UTC timestamp, removes completed backups older than seven days, and deletes its temporary file if `pg_dump` fails:

```sh
./scripts/backup.sh
```

Restore a backup for inspection into a newly created temporary database. The default name starts with `booking_restore_`; the script refuses any target name outside that prefix, including the live `booking` database:

```sh
./scripts/restore-to-temp.sh backups/booking-20261230T020000Z.dump
# Optional: choose a distinct temporary database name.
./scripts/restore-to-temp.sh backups/booking-20261230T020000Z.dump booking_restore_check
```

Check the restored database, then remove it with the `dropdb` command printed by the restore script. Never restore a test or inspection dump over the live database. The `backups/` directory is ignored by Git.

To run a daily backup at 02:00 server time, add a cron entry using the absolute path to this checkout:

```cron
0 2 * * * cd /path/to/techguard_bot && mkdir -p backups && ./scripts/backup.sh >> backups/backup.log 2>&1
```

Copy backups off the server regularly so they survive a disk or server failure. For example, use `rsync` over SSH to a separate host with restricted access:

```sh
rsync -av --protect-args /path/to/techguard_bot/backups/ backup-user@backup-host:/srv/techguard-backups/techguard_bot/
```

Keep the remote destination private and verify copied dumps periodically by restoring them into a temporary database.

The bot creates or migrates its tables on startup and preserves existing bookings and payment rows. Each slot has a configurable capacity of three active bookings. Each client can have at most two active bookings, and cannot hold two bookings for the same date and time across services. An unpaid deposit holds its slot for 60 minutes; a submitted reference waits for worker verification without expiring. A rejected reference opens a new 60-minute payment window. Confirm is database-idempotent and concurrent reservations are serialized. Only listed workers can verify deposits, claim bookings, record balance payments, or update status. Workers record the remaining balance before marking a booking Done. Telebirr and bank references must be unique across deposits and balance payments; cash needs no reference. `/payments` in the team group shows the last seven days by worker and method. Client cancellation and no-show keep paid deposits; a team cancellation records a refund due until a worker marks it refunded.

Under Check a device, Single covers one device and Package covers up to three devices at one shop. The balance is due before the check. A client can reschedule a confirmed booking once, at least 24 hours before it starts, if the new slot has room. For bookings made at least seven days before the visit, the bot sends a reminder 48 hours ahead with a reschedule button, then another at 08:00 Addis Ababa time on the visit day to the client and assigned worker, or to the team group if unclaimed. Reminder attempts and message text are stored in PostgreSQL so restarts do not repeat them; a reschedule starts a new reminder schedule for the new slot. Date buttons show the weekday and month in the customer’s language. In-progress steps use memory; after a restart, stale buttons ask the user to start again.

## Local development

Python 3.11 or newer is required.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
cp .env.example .env
# Set DATABASE_URL to a reachable PostgreSQL database and fill in the bot token/group ID.
python -m app
```

## Tests

The tests run in a separate Docker Compose test container. Compose starts an isolated `booking_test` PostgreSQL instance on tmpfs and installs pytest in the test image. They cover booking plans and pricing, deposit holds and verification, payment/refund rules, rescheduling, reminder timing and duplicate protection with a fake clock, migration preservation, and the existing booking and security rules:

```sh
docker compose --profile test run --build --rm test
docker compose --profile test rm --stop --force test-db
```

The tests cover rolling weekday slots, capacity three, slot release, concurrent claims, confirmation idempotency, per-user active-booking and Ask Us limits, input normalization, team worker checks, stale callback handling, booking history, and rating ownership. They never connect to the bot’s `booking` database.

## Render free Web Service (testing)

`render.yaml` defines a free Docker Web Service that starts the normal long-polling bot. The optional HTTP listener runs inside that same process for Render health checks; local Compose and future worker deployments leave it disabled. The database schema is created when the bot starts, so a new, empty PostgreSQL database is supported.

Create a PostgreSQL database in Render first, in Frankfurt, then create the Web Service from this repository using the blueprint. The blueprint pins the Web Service to Frankfurt too, so it can use the database's **internal** connection URL. Render may show the URL with a `postgres://` prefix; the bot accepts that and `postgresql://`. Keep all credentials in the Render dashboard, not in this repository. Do not point the testing service at a production database.

Set these service environment variables:

| Variable | Value |
| --- | --- |
| `BOT_TOKEN` | Token from BotFather |
| `DATABASE_URL` | Render PostgreSQL internal URL for a separate test database |
| `HEALTH_SERVER_ENABLED` | `true` (the blueprint sets this; Render supplies `PORT`) |
| `GROUP_ID` | Private team group ID, or leave empty until configured |
| `WORKER_IDS` | Comma-separated worker Telegram user IDs, or leave empty for initial testing |
| `WORKER_PHONES` | Optional comma-separated `worker_id:+251...` phone contacts, for example `123456789:+251911000000`; replace the sample ID and number before using |

The HTTP listener binds to `0.0.0.0:$PORT` and answers `GET /health` with `200 OK`. The Telegram bot continues using long polling. Do not set `HEALTH_SERVER_ENABLED` on local Compose or a future paid worker deployment unless that process needs an HTTP health endpoint.

## User flow

`/start` asks for Amharic or English. `/language` changes the saved language. `/chatid` replies with the current chat ID, including when no team group ID is configured. Booking has two service options, then device type and Single/Package for Check a device, area, date, time, phone, and a terms/price summary. The client pays the deposit and sends a payment screenshot or optionally types a reference. A listed worker enters the transaction reference from the account record before verifying the deposit. Screenshot file IDs, not image data, are stored; bookings awaiting verification do not expire. When a worker claims a booking, the bot sends the client the inspector badge, their name, and clickable Telegram and optional phone contact buttons. Telegram links use the worker's account; phone contacts come from `WORKER_PHONES`. The assigned worker records the balance payment and can update the outcome. Ask Us messages go to the private group; replies sent as a group reply to the forwarded question return to the client.
