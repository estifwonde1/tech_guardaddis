from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.handlers import (begin_device, booking_summary, clean_single_line, is_team_worker,
                          normalize_phone, stale_callback, stale_message)
from app.i18n import tr


@pytest.mark.parametrize("value,expected", [
    ("0912345678", "+251912345678"),
    ("0712345678", "+251712345678"),
    ("07 1234 5678", "+251712345678"),
    ("251912345678", "+251912345678"),
    ("251712345678", "+251712345678"),
    ("+251912345678", "+251912345678"),
    ("+251 91 234 5678", "+251912345678"),
    ("+251 90 018 7132", "+251900187132"),
])
def test_phone_normalizes_only_ethiopian_mobile_numbers(value, expected):
    assert normalize_phone(value) == expected


@pytest.mark.parametrize("value", [
    "12345678", "+251812345678", "251812345678", "+12025550100", "12025550100",
    "++251912345678", "091234567", "0812345678", "0111234567", "251123456789",
])
def test_phone_rejects_invalid_numbers(value):
    assert normalize_phone(value) is None


def test_phone_error_text_is_bilingual_and_asks_for_ethiopian_number():
    assert "Ethiopian mobile number starting with 09 or 07" in tr("en", "phone_invalid")
    assert "09" in tr("am", "phone_invalid") and "07" in tr("am", "phone_invalid")
    assert "ይጻፉ" in tr("am", "phone_invalid")


def test_single_line_text_removes_controls_and_collapses_newlines():
    assert clean_single_line("Estif\nWonde\x00\tTeam", 30) == "Estif Wonde Team"
    assert len(clean_single_line("x" * 200)) == 120


def test_team_action_requires_configured_group_and_worker_id():
    assert is_team_worker(-1001, -1001, 55, {55, 56})
    assert not is_team_worker(-1001, -1001, 57, {55, 56})
    assert not is_team_worker(-1002, -1001, 55, {55, 56})
    assert not is_team_worker(-1001, None, 55, {55, 56})


@pytest.mark.asyncio
async def test_stale_callback_is_answered_and_asks_user_to_restart():
    state = SimpleNamespace(clear=AsyncMock())
    message = SimpleNamespace(answer=AsyncMock())
    callback = SimpleNamespace(from_user=SimpleNamespace(id=88), message=message, answer=AsyncMock())
    repo = SimpleNamespace(language=AsyncMock(return_value="en"))
    await stale_callback(callback, state, repo)
    state.clear.assert_awaited_once()
    callback.answer.assert_awaited_once()
    assert "start" in message.answer.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_message_after_restart_asks_user_to_start_again():
    state = SimpleNamespace(clear=AsyncMock())
    message = SimpleNamespace(from_user=SimpleNamespace(id=89), answer=AsyncMock())
    repo = SimpleNamespace(language=AsyncMock(return_value="am"))
    await stale_message(message, state, repo)
    state.clear.assert_awaited_once()
    assert "/start" in message.answer.await_args.args[0]


@pytest.mark.parametrize("language", ["en", "am"])
@pytest.mark.asyncio
async def test_new_booking_start_checks_active_booking_limit(language):
    state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock(), set_state=AsyncMock())
    message = SimpleNamespace(from_user=SimpleNamespace(id=404, full_name="Buyer"), answer=AsyncMock())
    repo = SimpleNamespace(language=AsyncMock(return_value=language), active_booking_count=AsyncMock(return_value=2))
    await begin_device(message, state, repo, "check_device")
    repo.active_booking_count.assert_awaited_once_with(404)
    assert message.answer.await_args.args[0] == tr(language, "active_booking_limit")
    state.clear.assert_not_awaited()
    state.set_state.assert_not_awaited()


@pytest.mark.parametrize("language", ["en", "am"])
def test_extra_device_note_is_only_in_check_device_summary(language):
    settings = Settings.load("config.json")
    data = {"service": "check_device", "device_type": "phone", "area": "Bole",
            "slot_label": "Friday, Jan 2", "phone": "+251912345678"}
    check_text = booking_summary(language, data, settings)
    assert tr(language, "extra_device_note", price=300) in check_text
    shop_text = booking_summary(language, {**data, "service": "shop_with_me"}, settings)
    assert tr(language, "extra_device_note", price=300) not in shop_text
