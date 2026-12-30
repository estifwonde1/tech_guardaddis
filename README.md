# Addis device check booking bot

Telegram booking bot for an independent device checking service in Addis Ababa. It serves buyers only. The bot uses aiogram 3 long polling, PostgreSQL, and Docker Compose.

## Setup

1. Create the bot in BotFather and copy its token.
2. Add the bot to a private team group. Give it permission to post messages. For group replies to Ask Us questions, enable group message visibility for the bot in BotFather (disable privacy mode), or make it an administrator.
3. Copy `.env.example` to `.env`, then set `BOT_TOKEN`, a long random `POSTGRES_PASSWORD`, and `DATABASE_URL` using that same password. Set `GROUP_ID` to the private team group chat ID (usually a negative number); it can be left blank while you use `/chatid` in the team group. Set `WORKER_IDS` to comma-separated positive Telegram user IDs for the three workers. Only these IDs can claim bookings, change booking status, or reply to Ask Us messages. The older `TEAM_GROUP_ID` variable is also accepted.
4. Edit `config.json` to set prices in ETB, service areas, `capacity_per_slot`, and date/time slots. `prices.extra_device` sets the per-device add-on price for Check a device (300 ETB initially). Each slot `id` must be unique. These are placeholders; replace them with your actual options.
5. Start the bot with `docker compose up --build`.

The database has no published host port and is reachable only on the Compose network. Compose requires `POSTGRES_PASSWORD`; it has no fallback. If the database volume already exists, changing `.env` alone does not rotate its stored password. To change the password on an existing volume, first start the database, then run `docker compose exec db psql -U booking -d booking -c "ALTER USER booking WITH PASSWORD 'NEW_LONG_RANDOM_PASSWORD';"`, and update both `POSTGRES_PASSWORD` and the password in `DATABASE_URL` in `.env` to match. Restart the bot with `docker compose up -d --force-recreate bot`.

The bot creates or migrates its tables on startup. Each slot has a configurable capacity of three active bookings. Each client can have at most two active bookings, and cannot hold two bookings for the same date and time across services. Pending and assigned bookings count toward these limits; Done, Cancelled, and No-show bookings release capacity. Confirm is database-idempotent, concurrent reservations are serialized, and each worker can claim at most one booking per slot. Each user can send three Ask Us messages per ten minutes. Date buttons show the weekday and month in the customer’s language. In-progress steps use memory; after a restart, stale buttons ask the user to start again.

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

The tests run in a separate Docker Compose test container. Compose starts an isolated `booking_test` PostgreSQL instance on tmpfs and installs pytest in the test image:

```sh
docker compose --profile test run --build --rm test
docker compose --profile test rm --stop --force test-db
```

The tests cover rolling weekday slots, capacity three, slot release, concurrent claims, confirmation idempotency, per-user active-booking and Ask Us limits, input normalization, team worker checks, stale callback handling, booking history, and rating ownership. They never connect to the bot’s `booking` database.

## User flow

`/start` asks for Amharic or English. `/language` changes the saved language. `/chatid` replies with the current chat ID, including when no team group ID is configured. Booking has two service options, then device type, area, weekday, exact date, time, phone, summary, and confirmation. The schedule rolls forward 28 days using the configured time slots. The team claims new bookings and the assigned person can update the outcome. Ask Us messages go to the private group; replies sent as a group reply to the forwarded question return to the client.
