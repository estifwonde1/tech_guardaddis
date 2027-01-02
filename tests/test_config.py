from datetime import date

import pytest

from app.config import Settings, parse_worker_phones


def test_weekday_schedule_covers_a_rolling_window():
    settings = Settings.load("config.json")
    slots = settings.upcoming_slots(today=date(2026, 12, 29))
    assert len(slots) == settings.booking_days_ahead * len(settings.time_slots)
    assert len({slot.id for slot in slots}) == len(slots)
    assert {date.fromisoformat(slot.date).weekday() for slot in slots} == set(range(7))
    assert slots[0].date == "2026-12-30"

def test_single_package_and_deposit_prices_are_loaded_from_config():
    settings = Settings.load("config.json")
    assert settings.prices["check_device_single"] == 500
    assert settings.prices["check_device_package"] == 900
    assert settings.deposit_amounts == {"single": 100, "package": 150, "shop_with_me": 150}
    assert settings.deposit_hold_minutes == 60
    assert settings.deposit_max_attempts == 3
    assert settings.reschedule_min_hours == 24
    assert settings.reminders.min_days_ahead == 7
    assert settings.reminders.hours_before == 48
    assert settings.reminders.day_of_time.isoformat(timespec="minutes") == "08:00"
    assert settings.reminders.poll_seconds == 30
    assert settings.payment_accounts["telebirr_number"].strip()
    assert settings.payment_accounts["bank_account"].strip()

def test_hourly_schedule_and_durations_are_configurable():
    settings=Settings.load("config.json")
    assert [slot.time for slot in settings.time_slots]==[f"{hour:02d}:00" for hour in range(9,19)]
    assert settings.worker_count==3
    assert settings.travel_buffer_minutes==30
    assert settings.service_durations=={"check_device_single":60,"check_device_package":120,"shop_with_me":180}
    assert {slot.id for slot in settings.legacy_time_slots}=={"am","pm"}

def test_worker_phone_contacts_normalize_ethiopian_mobile_numbers():
    assert parse_worker_phones("123456789:0911000000,987654321:+251922000000") == {
        123456789: "+251911000000",
        987654321: "+251922000000",
    }

@pytest.mark.parametrize("value", [
    "123456789:not-a-number",
    "123456789:+12025550123",
    "123456789:+251911000000,123456789:+251922000000",
    "bad-id:+251911000000",
])
def test_worker_phone_contacts_reject_bad_entries(value):
    with pytest.raises(ValueError):
        parse_worker_phones(value)
