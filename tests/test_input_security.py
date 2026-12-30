from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import clean_single_line, is_team_worker, normalize_phone, stale_callback, stale_message


@pytest.mark.parametrize("value,expected", [
    ("0912345678", "+251912345678"),
    ("07 1234 5678", "+251712345678"),
    ("+251 91 234 5678", "+251912345678"),
    ("+1 (202) 555-0100", "+12025550100"),
])
def test_phone_normalizes_ethiopian_and_international_numbers(value, expected):
    assert normalize_phone(value) == expected


@pytest.mark.parametrize("value", ["12345678", "+251812345678", "+1", "++251912345678", "091234567"])
def test_phone_rejects_invalid_numbers(value):
    assert normalize_phone(value) is None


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
