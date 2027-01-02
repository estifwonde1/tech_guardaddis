import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

def parse_worker_phones(raw: str) -> dict[int, str]:
    """Parse WORKER_PHONES entries in the form telegram_id:ethiopian_mobile."""
    result: dict[int, str] = {}
    if not raw.strip():
        return result
    for item in raw.split(","):
        user_text, separator, phone_text = item.strip().partition(":")
        if not separator or not user_text.isdigit() or int(user_text) <= 0:
            raise ValueError("WORKER_PHONES entries must be Telegram user ID:phone pairs")
        phone = re.sub(r"[\s().-]", "", phone_text)
        if re.fullmatch(r"0[97]\d{8}", phone):
            phone = "+251" + phone[1:]
        elif re.fullmatch(r"251[97]\d{8}", phone):
            phone = "+" + phone
        if not re.fullmatch(r"\+251[97]\d{8}", phone):
            raise ValueError("WORKER_PHONES must contain Ethiopian mobile numbers")
        user_id = int(user_text)
        if user_id in result:
            raise ValueError("WORKER_PHONES cannot repeat a Telegram user ID")
        result[user_id] = phone
    return result

@dataclass(frozen=True)
class SlotTemplate:
    id: str
    time: str

@dataclass(frozen=True)
class Slot:
    id: str
    date: str
    time: str

@dataclass(frozen=True)
class ReminderTiming:
    min_days_ahead: int
    hours_before: int
    day_of_time: time
    poll_seconds: int

@dataclass(frozen=True)
class Settings:
    prices: dict[str, int]
    deposit_amounts: dict[str, int]
    deposit_hold_minutes: int
    deposit_max_attempts: int
    reschedule_min_hours: int
    payment_accounts: dict[str, str]
    areas: list[str]
    time_slots: list[SlotTemplate]
    capacity_per_slot: int
    booking_days_ahead: int
    reminders: ReminderTiming
    worker_count: int
    travel_buffer_minutes: int
    service_durations: dict[str, int]
    legacy_time_slots: list[SlotTemplate]

    @classmethod
    def load(cls, path: str | Path = "config.json") -> "Settings":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        capacity = int(raw.get("capacity_per_slot", 1))
        days_ahead = int(raw.get("booking_days_ahead", 28))
        if capacity < 1:
            raise ValueError("capacity_per_slot must be at least 1")
        if days_ahead < 7:
            raise ValueError("booking_days_ahead must be at least 7")
        prices={str(k): int(v) for k, v in raw["prices"].items()}
        deposit_amounts={str(k): int(v) for k, v in raw.get("deposit_amounts", {}).items()}
        deposit_hold_minutes=int(raw.get("deposit_hold_minutes",60))
        deposit_max_attempts=int(raw.get("deposit_max_attempts",3))
        reschedule_min_hours=int(raw.get("reschedule_min_hours",24))
        reminder_raw=raw.get("reminders",{})
        reminders=ReminderTiming(
            min_days_ahead=int(reminder_raw.get("min_days_ahead",7)),
            hours_before=int(reminder_raw.get("hours_before",48)),
            day_of_time=time.fromisoformat(str(reminder_raw.get("day_of_time","08:00"))),
            poll_seconds=int(reminder_raw.get("poll_seconds",30)),
        )
        payment_accounts={str(k): str(v) for k,v in raw.get("payment_accounts",{}).items()}
        areas=[str(a).strip() for a in raw["areas"]]
        schedule=raw.get("schedule", {})
        start_time=time.fromisoformat(str(schedule.get("first_start", "09:00")))
        end_time=time.fromisoformat(str(schedule.get("last_start", "18:00")))
        interval_minutes=int(schedule.get("interval_minutes", 60))
        worker_count=int(schedule.get("worker_count", capacity))
        travel_buffer_minutes=int(schedule.get("travel_buffer_minutes", 30))
        durations={str(k): int(v) for k,v in schedule.get("durations_minutes", {
            "check_device_single": 60, "check_device_package": 120, "shop_with_me": 180
        }).items()}
        legacy_time_slots=[SlotTemplate(**slot) for slot in raw.get("time_slots", [])]
        time_slots=[]
        if interval_minutes > 0 and end_time >= start_time:
            cursor=datetime.combine(date.min,start_time)
            last=datetime.combine(date.min,end_time)
            while cursor <= last:
                time_text=cursor.time().isoformat(timespec="minutes")
                time_slots.append(SlotTemplate(id="h"+cursor.strftime("%H%M"),time=time_text))
                cursor += timedelta(minutes=interval_minutes)
        if not {"check_device_single","check_device_package","shop_with_me"}.issubset(prices) or any(price < 0 for price in prices.values()):
            raise ValueError("prices must include non-negative check_device_single, check_device_package, and shop_with_me values")
        if not {"single","package","shop_with_me"}.issubset(deposit_amounts) or any(amount < 0 for amount in deposit_amounts.values()):
            raise ValueError("deposit_amounts must include non-negative single, package, and shop_with_me values")
        if deposit_hold_minutes<1 or deposit_max_attempts<1 or reschedule_min_hours<1:
            raise ValueError("deposit and reschedule settings must be positive")
        if reminders.min_days_ahead<1 or reminders.hours_before<=reschedule_min_hours or reminders.poll_seconds<1:
            raise ValueError("reminder timings must be positive and the advance reminder must precede the reschedule cutoff")
        if not {"telebirr_name","telebirr_number","bank_name","bank_account","bank_account_name"}.issubset(payment_accounts):
            raise ValueError("payment_accounts must include Telebirr and bank account details")
        if not areas or any(not area for area in areas):
            raise ValueError("areas must contain at least one non-empty area")
        if not time_slots or len({slot.id for slot in time_slots}) != len(time_slots):
            raise ValueError("time_slots must contain unique IDs")
        if any(not slot.id or not slot.time for slot in time_slots):
            raise ValueError("each time slot needs a non-empty id and time")
        if worker_count < 1 or travel_buffer_minutes < 0 or interval_minutes < 1:
            raise ValueError("schedule worker count and interval must be positive; travel buffer cannot be negative")
        if set(durations) != {"check_device_single","check_device_package","shop_with_me"} or any(v < 1 for v in durations.values()):
            raise ValueError("schedule durations must include positive values for all services")
        return cls(prices,deposit_amounts,deposit_hold_minutes,deposit_max_attempts,reschedule_min_hours,payment_accounts,areas,time_slots,capacity,days_ahead,reminders,worker_count,travel_buffer_minutes,durations,legacy_time_slots)

    def upcoming_slots(self, today: date | None = None) -> list[Slot]:
        start = today or datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()
        result=[]
        for offset in range(1, self.booking_days_ahead + 1):
            day=start + timedelta(days=offset)
            for slot in self.time_slots:
                result.append(Slot(id=f"{day.isoformat()}-{slot.id}",date=day.isoformat(),time=slot.time))
        return result

    def slot_starts_at(self, slot: Slot) -> datetime:
        template_id=slot.id[11:]
        template=next(item for item in [*self.time_slots,*self.legacy_time_slots] if item.id==template_id)
        start_text=template.time.split("–",1)[0].split("-",1)[0].strip()
        return datetime.combine(date.fromisoformat(slot.date),time.fromisoformat(start_text),ZoneInfo("Africa/Addis_Ababa"))
