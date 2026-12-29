# Addis device check booking bot

Telegram booking bot for an independent device checking service in Addis Ababa. It serves buyers only. The bot uses aiogram 3 long polling, PostgreSQL, and Docker Compose.

## Setup

1. Create the bot in BotFather and copy its token.
2. Add the bot to a private team group. Give it permission to post messages. For group replies to Ask Us questions, enable group message visibility for the bot in BotFather (disable privacy mode), or make it an administrator.
3. Copy `.env.example` to `.env`, then set `BOT_TOKEN` and `DATABASE_URL`. Set `GROUP_ID` to the private team group chat ID (usually a negative number); it can be left blank while you use `/chatid` in the team group. The older `TEAM_GROUP_ID` variable is also accepted. Compose starts the database service named `db`, so the example database URL works from the bot container.
4. Edit `config.json` to set prices in ETB, service areas, and date/time slots. Each slot `id` must be unique. These are placeholders; replace them with your actual options.
5. Start the bot with `docker compose up --build`.

The bot creates its tables on startup. Booking slots have a PostgreSQL unique index, so two users cannot reserve one slot, and concurrent team claims can only assign one person. Cancelling a booking releases its slot.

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

The booking and claim tests use a real PostgreSQL database and create a temporary schema. Set `DATABASE_TEST_URL` to a disposable test database URL, then run:

```sh
pytest
```

Without `DATABASE_TEST_URL`, these integration tests are skipped. The tests cover slot exclusivity, slot release after cancellation, concurrent claims, and assigned-person-only status changes.

## User flow

`/start` asks for Amharic or English. `/language` changes the saved language. `/chatid` replies with the current chat ID, including when no team group ID is configured. Booking has two service options, then device type, area, date/time slot, phone, summary, and confirmation. The team claims new bookings and the assigned person can update the outcome. Ask Us messages go to the private group; replies sent as a group reply to the forwarded question return to the client.
