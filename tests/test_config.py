from datetime import date

from app.config import Settings


def test_weekday_schedule_covers_a_rolling_window():
    settings = Settings.load("config.json")
    slots = settings.upcoming_slots(today=date(2026, 12, 29))
    assert len(slots) == settings.booking_days_ahead * len(settings.time_slots)
    assert len({slot.id for slot in slots}) == len(slots)
    assert {date.fromisoformat(slot.date).weekday() for slot in slots} == set(range(7))
    assert slots[0].date == "2026-12-30"

def test_extra_device_price_is_loaded_from_config():
    settings = Settings.load("config.json")
    assert settings.prices["extra_device"] == 300
