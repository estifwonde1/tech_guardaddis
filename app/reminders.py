import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .config import Settings, Slot
from .db import Repository
from .handlers import area_label
from .i18n import tr

logger = logging.getLogger(__name__)
ADDIS = ZoneInfo("Africa/Addis_Ababa")
_missing_team_warnings: set[int] = set()


def _format_slot(start: datetime, lang: str) -> str:
    from .handlers import format_slot

    local_start = start.astimezone(ADDIS)
    slot = Slot(id="reminder", date=local_start.date().isoformat(), time=local_start.strftime("%H:%M"))
    return format_slot(slot, lang)


async def _send_once(bot: Bot, repo: Repository, booking, reminder_type: str,
                     recipient_kind: str, recipient_id: int, text: str,
                     now: datetime, reply_markup=None) -> bool:
    reminder_id = await repo.claim_booking_reminder(
        booking["id"], reminder_type, recipient_kind, recipient_id,
        booking["slot_starts_at"], text, now,
    )
    if reminder_id is None:
        return False
    try:
        await bot.send_message(recipient_id, text, reply_markup=reply_markup)
    except Exception as exc:
        await repo.finish_booking_reminder(reminder_id, None, type(exc).__name__)
        logger.warning("Booking reminder send failed: booking_id=%s reminder=%s recipient_kind=%s error=%s",
                       booking["id"], reminder_type, recipient_kind, type(exc).__name__)
        return False
    await repo.finish_booking_reminder(reminder_id, now)
    return True


async def send_due_reminders(bot: Bot, repo: Repository, settings: Settings,
                             team_id: int | None, now: datetime | None = None) -> int:
    """Send reminders that are due at `now`; the database records each attempt first."""
    now = (now or datetime.now(ADDIS)).astimezone(ADDIS)
    timings = settings.reminders
    rows = await repo.due_booking_reminders(
        now, timings.min_days_ahead, timings.hours_before,
        settings.reschedule_min_hours, timings.day_of_time,
    )
    sent = 0
    for booking in rows:
        lang = booking["language"]
        slot = _format_slot(booking["slot_starts_at"], lang)
        booking_id = booking["id"]

        if booking["remind_48h"]:
            area=area_label(booking["area"],lang)
            text = tr(lang, "reminder_48h", slot=slot, area=area, balance=booking["balance_due"])
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=tr(lang, "reschedule_button"), callback_data=f"reschedule:{booking_id}")
            ]])
            sent += await _send_once(bot, repo, booking, "48h", "client", booking["user_id"], text, now, keyboard)

        if not booking["remind_day"]:
            continue

        area=area_label(booking["area"],lang)
        client_text = tr(lang, "reminder_today_client", slot=slot, area=area)
        sent += await _send_once(bot, repo, booking, "day_of", "client", booking["user_id"], client_text, now)

        if booking["assigned_user_id"] is not None:
            worker_text = tr(lang, "reminder_today_worker", id=booking_id,
                             client=booking["display_name"] or tr(lang, "reminder_client"), slot=slot,
                             area=area)
            sent += await _send_once(bot, repo, booking, "day_of", "worker",
                                     booking["assigned_user_id"], worker_text, now)
        elif team_id is not None:
            team_text = tr(lang, "reminder_today_team", id=booking_id,
                           client=booking["display_name"] or tr(lang, "reminder_client"), slot=slot,
                           area=area)
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=tr(lang, "take_it"), callback_data=f"claim:{booking_id}")
            ]])
            sent += await _send_once(bot, repo, booking, "day_of", "team", team_id, team_text, now, keyboard)
        elif booking_id not in _missing_team_warnings:
            _missing_team_warnings.add(booking_id)
            logger.warning("Cannot send unclaimed booking reminder: GROUP_ID is not configured (booking_id=%s)",
                           booking_id)
    return sent


async def reminder_loop(bot: Bot, repo: Repository, settings: Settings, team_id: int | None) -> None:
    while True:
        try:
            await send_due_reminders(bot, repo, settings, team_id)
        except Exception:
            logger.exception("Booking reminder scan failed")
        await asyncio.sleep(settings.reminders.poll_seconds)
