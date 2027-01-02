import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from app.config import Settings
from app.db import Repository
from app.reminders import send_due_reminders

pytestmark = pytest.mark.asyncio
ADDIS = ZoneInfo("Africa/Addis_Ababa")


class FakeClock:
    def __init__(self, current: datetime):
        self.current = current

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


class FakeBot:
    def __init__(self, fail_for=()):
        self.sent = []
        self.fail_for = set(fail_for)

    async def send_message(self, chat_id, text, reply_markup=None):
        if chat_id in self.fail_for:
            raise RuntimeError("simulated Telegram failure")
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


@pytest.fixture
async def repo():
    dsn = os.getenv("DATABASE_TEST_URL")
    if not dsn:
        pytest.skip("Set DATABASE_TEST_URL to run PostgreSQL integration tests")
    schema = "reminders_" + uuid.uuid4().hex
    admin = await asyncpg.connect(dsn)
    await admin.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, server_settings={"search_path": schema})
    async with pool.acquire() as conn:
        await conn.execute(Path("app/schema.sql").read_text())
    instance = Repository(pool)
    try:
        yield instance
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()


async def make_booking(repo, user_id: int, start: datetime, slot_id: str,
                       deposit_amount: int = 0) -> int:
    result = await repo.create_booking({
        "user_id": user_id, "request_id": str(uuid.uuid4()), "service": "check_device",
        "device_type": "phone", "device_plan": "single", "area": "Bole",
        "slot_id": slot_id, "slot_label": "saved slot label", "slot_starts_at": start,
        "phone": "+251911111111", "price": 500,
    }, capacity=3, deposit_amount=deposit_amount)
    assert isinstance(result, tuple)
    booking_id = result[0]
    await repo.save_user(user_id, "en", "Client")
    return booking_id


async def set_created_at(repo, booking_id: int, created_at: datetime) -> None:
    await repo.pool.execute("UPDATE bookings SET created_at=$2 WHERE id=$1", booking_id, created_at)


@pytest.mark.parametrize("language", ["en", "am"])
async def test_48_hour_reminder_has_details_and_reschedule_button_and_survives_restart(repo, language):
    settings = Settings.load("config.json")
    clock = FakeClock(datetime.now(ADDIS).replace(microsecond=0))
    start = clock.now() + timedelta(hours=settings.reminders.hours_before)
    booking_id = await make_booking(repo, 1101, start, "reminder-48h")
    await repo.save_user(1101, language, "Client")
    await set_created_at(repo, booking_id, start - timedelta(days=8))
    bot = FakeBot()

    assert await send_due_reminders(bot, repo, settings, -1009, clock.now()) == 1
    assert len(bot.sent) == 1
    message = bot.sent[0]
    assert message["chat_id"] == 1101
    assert ("Bole" in message["text"] if language == "en" else "ቦሌ" in message["text"])
    assert ("Balance due: 500 ETB" in message["text"] if language == "en"
            else "ቀሪ ክፍያ፦ 500 ብር" in message["text"])
    assert ("(LT)" in message["text"] if language == "en" else " LT)" in message["text"])
    assert message["reply_markup"].inline_keyboard[0][0].callback_data == f"reschedule:{booking_id}"

    restarted_bot = FakeBot()
    assert await send_due_reminders(restarted_bot, repo, settings, -1009, clock.now()) == 0
    assert restarted_bot.sent == []
    record = await repo.pool.fetchrow("SELECT status,message_text FROM booking_reminders WHERE booking_id=$1", booking_id)
    assert record["status"] == "sent" and record["message_text"] == message["text"]


async def test_48_hour_reminder_is_not_sent_after_reschedule_cutoff(repo):
    settings = Settings.load("config.json")
    clock = FakeClock(datetime.now(ADDIS).replace(hour=10, minute=0, second=0, microsecond=0))
    start = clock.now() + timedelta(hours=settings.reschedule_min_hours - 1)
    booking_id = await make_booking(repo, 1102, start, "reminder-late-48h")
    await set_created_at(repo, booking_id, start - timedelta(days=8))
    bot = FakeBot()

    assert await send_due_reminders(bot, repo, settings, -1009, clock.now()) == 0
    assert bot.sent == []
    assert await repo.pool.fetchval("SELECT COUNT(*) FROM booking_reminders WHERE booking_id=$1", booking_id) == 0


@pytest.mark.parametrize("language", ["en", "am"])
async def test_day_reminder_starts_at_addis_0800_and_targets_client_and_team_once(repo, language):
    settings = Settings.load("config.json")
    clock = FakeClock(datetime.now(ADDIS).replace(hour=7, minute=59, second=0, microsecond=0))
    # Use the same local calendar day for the visit.
    start = clock.now().replace(hour=13, minute=0)
    booking_id = await make_booking(repo, 1103, start, "reminder-day-team")
    await repo.save_user(1103, language, "Client")
    await set_created_at(repo, booking_id, start - timedelta(days=8))
    bot = FakeBot()

    assert await send_due_reminders(bot, repo, settings, -1009, clock.now()) == 0
    clock.advance(timedelta(minutes=1))
    assert await send_due_reminders(bot, repo, settings, -1009, clock.now()) == 2
    assert {item["chat_id"] for item in bot.sent} == {1103, -1009}
    team_message = next(item for item in bot.sent if item["chat_id"] == -1009)
    assert f"claim:{booking_id}" == team_message["reply_markup"].inline_keyboard[0][0].callback_data

    # A restarted process sees persisted recipient records and sends neither again.
    after_restart = FakeBot()
    assert await send_due_reminders(after_restart, repo, settings, -1009, clock.now()) == 0
    assert await repo.pool.fetchval("SELECT COUNT(*) FROM booking_reminders WHERE booking_id=$1 AND status='sent'", booking_id) == 2


async def test_day_reminder_goes_to_assigned_worker_instead_of_team(repo):
    settings = Settings.load("config.json")
    clock = FakeClock(datetime.now(ADDIS).replace(hour=8, minute=0, second=0, microsecond=0))
    start = clock.now().replace(hour=13, minute=0)
    booking_id = await make_booking(repo, 1104, start, "reminder-day-worker")
    await set_created_at(repo, booking_id, start - timedelta(days=8))
    assert await repo.claim(booking_id, 2204, "Worker") == "claimed"
    bot = FakeBot()

    assert await send_due_reminders(bot, repo, settings, -1009, clock.now()) == 2
    assert {item["chat_id"] for item in bot.sent} == {1104, 2204}
    assert await repo.pool.fetchval("SELECT COUNT(*) FROM booking_reminders WHERE booking_id=$1 AND recipient_kind='team'", booking_id) == 0


async def test_reminders_skip_short_notice_and_unverified_or_cancelled_bookings(repo):
    settings = Settings.load("config.json")
    clock = FakeClock(datetime.now(ADDIS).replace(microsecond=0))
    start = clock.now() + timedelta(hours=48)

    short_notice = await make_booking(repo, 1105, start, "reminder-under-7-days")
    await set_created_at(repo, short_notice, start - timedelta(days=6))

    awaiting_deposit = await make_booking(repo, 1106, start, "reminder-unverified", 100)
    await set_created_at(repo, awaiting_deposit, start - timedelta(days=8))
    assert isinstance(await repo.submit_deposit(awaiting_deposit, 1106, "telebirr", "REMINDER-PENDING"), int)

    cancelled = await make_booking(repo, 1107, start, "reminder-cancelled")
    await set_created_at(repo, cancelled, start - timedelta(days=8))
    assert await repo.cancel_booking(cancelled, 1107)
    bot = FakeBot()

    assert await send_due_reminders(bot, repo, settings, -1009, clock.now()) == 0
    assert bot.sent == []
    assert await repo.pool.fetchval("SELECT COUNT(*) FROM booking_reminders") == 0


async def test_reschedule_uses_new_slot_for_reminder_schedule(repo):
    settings = Settings.load("config.json")
    now = datetime.now(ADDIS).replace(microsecond=0)
    old_start = now + timedelta(days=10)
    booking_id = await make_booking(repo, 1108, old_start, "reminder-old-slot")
    bot = FakeBot()
    old_clock = FakeClock(old_start - timedelta(hours=48))
    assert await send_due_reminders(bot, repo, settings, -1009, old_clock.now()) == 1

    new_start = now + timedelta(days=12)
    result = await repo.reschedule_booking(booking_id, 1108, "reminder-old-slot", old_start,
        "reminder-new-slot", "new slot label", new_start, settings.capacity_per_slot,
        settings.reschedule_min_hours)
    assert result == "moved"

    new_clock = FakeClock(new_start - timedelta(hours=48))
    next_process = FakeBot()
    assert await send_due_reminders(next_process, repo, settings, -1009, new_clock.now()) == 1
    records = await repo.pool.fetch("SELECT slot_starts_at,status FROM booking_reminders WHERE booking_id=$1 AND reminder_type='48h' ORDER BY slot_starts_at", booking_id)
    assert len(records) == 2
    assert [row["status"] for row in records] == ["sent", "sent"]


async def test_failed_send_is_logged_and_not_repeated_after_restart(repo, caplog):
    settings = Settings.load("config.json")
    clock = FakeClock(datetime.now(ADDIS).replace(microsecond=0))
    start = clock.now() + timedelta(hours=48)
    booking_id = await make_booking(repo, 1109, start, "reminder-send-fails")
    await set_created_at(repo, booking_id, start - timedelta(days=8))
    failed_bot = FakeBot(fail_for={1109})

    assert await send_due_reminders(failed_bot, repo, settings, -1009, clock.now()) == 0
    assert "Booking reminder send failed" in caplog.text
    assert await repo.pool.fetchval("SELECT status FROM booking_reminders WHERE booking_id=$1", booking_id) == "failed"

    restarted_bot = FakeBot()
    assert await send_due_reminders(restarted_bot, repo, settings, -1009, clock.now()) == 0
    assert restarted_bot.sent == []
