# Addis device check booking bot

Telegram booking bot for an independent device checking service in Addis Ababa. It serves buyers only. The bot uses aiogram 3 long polling, PostgreSQL, and Docker Compose.

## Setup

1. Create the bot in BotFather and copy its token.
2. Add the bot to a private team group. Give it permission to post messages. For group replies to Ask Us questions, enable group message visibility for the bot in BotFather (disable privacy mode), or make it an administrator.
3. Copy `.env.example` to `.env`, then set `BOT_TOKEN` and `DATABASE_URL`. Set `GROUP_ID` to the private team group chat ID (usually a negative number); it can be left blank while you use `/chatid` in the team group. The older `TEAM_GROUP_ID` variable is also accepted. Compose starts the database service named `db`, so the example database URL works from the bot container.
4. Edit `config.json` to set prices in ETB, service areas, `capacity_per_slot`, and date/time slots. Each slot `id` must be unique. These are placeholders; replace them with your actual options.
5. Start the bot with `docker compose up --build`.

The database has no published host port and is reachable only on the Compose network. The sample password `booking` is for local development; before public hosting, set a long random `POSTGRES_PASSWORD` and use the same value in `DATABASE_URL`. If the database volume already exists, changing the environment variable alone does not rotate the stored PostgreSQL password.

The bot creates its tables on startup. Each slot has a configurable capacity of three active bookings. Pending and assigned bookings count toward that capacity; Done, Cancelled, and No-show bookings release capacity. The bot serializes concurrent reservations and allows each worker to claim at most one booking per slot. Date buttons show the weekday and month in the customer’s language.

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

The tests cover rolling weekday slots, capacity three, slot release, concurrent claims, booking history, and rating ownership. They never connect to the bot’s `booking` database.

## User flow

`/start` asks for Amharic or English. `/language` changes the saved language. `/chatid` replies with the current chat ID, including when no team group ID is configured. Booking has two service options, then device type, area, weekday, exact date, time, phone, summary, and confirmation. The schedule rolls forward 28 days using the configured time slots. The team claims new bookings and the assigned person can update the outcome. Ask Us messages go to the private group; replies sent as a group reply to the forwarded question return to the client.
