from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.handlers import (begin_device, booking_summary, clean_single_line, date_button_label, date_page_slice,
                          area_label, area_selection_kb, assigned_client_notice, claim_booking,
                          ethiopian_calendar_date, format_booking_slot, format_date, format_local_time,
                          format_slot_id, is_team_worker,
                          language_command, language_kb, language_menu_button, menu_kb,
                          nav_kb, normalize_phone, set_language, stale_callback, stale_message, stats_command,
                          show_booking_dates,
                          deposit_submission_from_message, save_deposit_submission,
                          deposit_needs_screenshot, verify_or_reject_deposit, TeamDeposit)
from app.i18n import tr
from app.middleware import UserActivityMiddleware


@pytest.mark.parametrize("language", ["en", "am"])
def test_client_assignment_message_names_the_assigned_inspector(language):
    message = tr(language, "assigned_client", name="Estif Wonde")
    assert "Estif Wonde" in message
    if language == "en":
        assert message == "Your assigned inspector is Estif Wonde. They will contact you before your appointment."
    else:
        assert "መርማሪ" in message


def test_amharic_area_labels_are_localized_but_keep_canonical_callback_indexes():
    settings=Settings.load("config.json")
    assert [area_label(area,"am") for area in settings.areas] == ["ቦሌ","ፒያሳ","ካዛንቺስ","ሲኤምሲ","መገናኛ"]
    assert [area_label(area,"en") for area in settings.areas] == settings.areas
    rows=area_selection_kb(settings,"am").inline_keyboard
    assert [row[0].text for row in rows[:len(settings.areas)]] == ["ቦሌ","ፒያሳ","ካዛንቺስ","ሲኤምሲ","መገናኛ"]
    assert [row[0].callback_data for row in rows[:len(settings.areas)]] == [f"area:{i}" for i in range(len(settings.areas))]


@pytest.mark.parametrize("language,result,key", [
    ("en", "already_taken", "already_claimed"),
    ("en", "worker_conflict", "worker_slot_conflict"),
    ("am", "already_taken", "already_claimed"),
    ("am", "worker_conflict", "worker_slot_conflict"),
])
@pytest.mark.asyncio
async def test_claim_failure_message_names_only_its_actual_reason(language, result, key):
    repo = SimpleNamespace(language=AsyncMock(return_value=language), claim=AsyncMock(return_value=result))
    call = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(id=-10055)),
        from_user=SimpleNamespace(id=301, full_name="Worker"),
        data="claim:77",
        answer=AsyncMock(),
    )

    await claim_booking(call, repo, -10055, {301})

    assert call.answer.await_args.args[0] == tr(language, key)
    assert call.answer.await_args.kwargs == {"show_alert": True}


@pytest.mark.asyncio
async def test_claim_sends_badge_and_clickable_worker_contacts_to_client():
    repo = SimpleNamespace(
        language=AsyncMock(return_value="en"),
        claim=AsyncMock(return_value="claimed"),
        get_booking=AsyncMock(return_value={"user_id": 505}),
    )
    bot = SimpleNamespace(send_photo=AsyncMock(), send_message=AsyncMock())
    call = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(id=-10055), edit_reply_markup=AsyncMock()),
        from_user=SimpleNamespace(id=301, full_name="Sample Inspector", username="tg_inspector_demo"),
        data="claim:77",
        bot=bot,
        answer=AsyncMock(),
    )

    await claim_booking(call, repo, -10055, {301}, {301: "+251911000000"})

    bot.send_photo.assert_awaited_once()
    args = bot.send_photo.await_args.kwargs
    assert args["chat_id"] == 505
    assert args["caption"] == (
        "Your assigned inspector is Sample Inspector. They will contact you before your appointment.\n"
        "Telegram: @tg_inspector_demo\nPhone: +251911000000"
    )
    buttons = args["reply_markup"].inline_keyboard
    assert buttons[0][0].url == "https://t.me/tg_inspector_demo"
    assert buttons[1][0].url == "tg://resolve?phone=%2B251911000000"
    assert not bot.send_message.await_count


def test_worker_notice_uses_telegram_user_link_when_no_username_exists():
    text, keyboard = assigned_client_notice("en", "Sample Inspector", 301, None, None)
    assert "Sample Inspector" in text
    assert keyboard.inline_keyboard[0][0].url == "tg://user?id=301"
    assert len(keyboard.inline_keyboard) == 1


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


@pytest.mark.parametrize("gregorian,expected", [
    ("2024-09-11", (2017, 1, 1)),  # Ethiopian New Year
    ("2023-09-12", (2016, 1, 1)),
    ("2023-09-11", (2015, 13, 6)),  # leap-year Pagume
    ("2024-09-10", (2016, 13, 5)),  # non-leap Pagume
])
def test_ethiopian_calendar_new_year_pagume_and_leap_years(gregorian, expected):
    from datetime import date
    assert ethiopian_calendar_date(date.fromisoformat(gregorian)) == expected


def test_english_and_amharic_date_and_clock_formats():
    assert format_date("2024-09-11", "en") == "Wednesday, September 11th, 2024"
    am_date = format_date("2024-09-11", "am")
    assert "መስከረም 1" in am_date and "2017 ዓ/ም" in am_date and "(2024-09-11)" in am_date
    assert format_local_time("09:00", "en") == "09:00 (LT)"
    assert format_local_time("09:00", "am") == "3:00 ጠዋት (09:00 LT)"
    assert format_local_time("13:00", "am") == "7:00 ከሰዓት (13:00 LT)"


def test_date_picker_pages_seven_available_dates_and_marks_tomorrow():
    from datetime import date, timedelta
    from app.config import Slot
    today = date(2027, 1, 1)
    slots = [Slot(f"{(today + timedelta(days=day)).isoformat()}-am",
                  (today + timedelta(days=day)).isoformat(), "09:00") for day in range(1, 12)]
    # Fully booked days are absent from the available-slots input.
    slots = [slot for slot in slots if slot.date != "2027-01-02"]
    first, page, has_more = date_page_slice(slots, 0)
    second, next_page, has_next = date_page_slice(slots, 1)
    assert len(first) == 7 and page == 0 and has_more
    assert len(second) == 3 and next_page == 1 and not has_next
    assert "⭐ Tomorrow" in date_button_label("2027-01-02", "en", today)
    assert "⭐ ነገ" in date_button_label("2027-01-02", "am", today)


@pytest.mark.asyncio
async def test_booking_date_screen_shows_seven_available_days_and_more_button():
    from datetime import date, timedelta
    from app.config import Slot
    today = date(2027, 1, 1)
    slots = [Slot(f"{(today + timedelta(days=day)).isoformat()}-am",
                  (today + timedelta(days=day)).isoformat(), "09:00") for day in range(1, 12)]
    full_day = "2027-01-03"
    available_ids = {slot.id for slot in slots if slot.date != full_day}
    settings = SimpleNamespace(upcoming_slots=lambda: slots, capacity_per_slot=3)
    repo = SimpleNamespace(free_slots=AsyncMock(return_value=available_ids))
    state = SimpleNamespace(update_data=AsyncMock(), set_state=AsyncMock())
    message = SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock())

    await show_booking_dates(message, state, repo, settings, "en")

    assert message.answer.await_args.args[0] == tr("en", "choose_date")
    rows = message.answer.await_args.kwargs["reply_markup"].inline_keyboard
    date_callbacks = [row[0].callback_data for row in rows if row[0].callback_data.startswith("date:")]
    assert len(date_callbacks) == 7
    assert all(full_day not in callback for callback in date_callbacks)
    assert any(row[0].callback_data == "datepage:1" for row in rows)
    assert rows[-1][0].callback_data == "flow:back"
    assert rows[-1][1].callback_data == "flow:cancel"


def test_slot_format_is_shared_by_summaries_booking_history_and_team():
    settings = Settings.load("config.json")
    slot_id = "2024-09-11-am"
    english = format_slot_id(slot_id, "en", settings)
    amharic = format_slot_id(slot_id, "am", settings)
    row = {"slot_id": slot_id, "slot_label": "old saved format"}
    assert format_booking_slot(row, "en", settings) == english
    assert format_booking_slot(row, "am", settings) == amharic
    assert "09:00 (LT)" in english
    assert "(2024-09-11)" in amharic and "09:00 LT" in amharic


def test_single_line_text_removes_controls_and_collapses_newlines():
    assert clean_single_line("Estif\nWonde\x00\tTeam", 30) == "Estif Wonde Team"
    assert len(clean_single_line("x" * 200)) == 120


@pytest.mark.parametrize("message,expected", [
    (SimpleNamespace(photo=[SimpleNamespace(file_id="photo-file-id")], document=None, text=None), (None,"photo-file-id")),
    (SimpleNamespace(photo=None, document=SimpleNamespace(mime_type="image/png",file_id="image-file-id"), text=None), (None,"image-file-id")),
    (SimpleNamespace(photo=None, document=SimpleNamespace(mime_type="application/pdf",file_id="pdf-file-id"), text=None), (None,None)),
    (SimpleNamespace(photo=None, document=None, text="TX-CLIENT-REF"), ("TX-CLIENT-REF",None)),
    (SimpleNamespace(photo=None, document=None, text=None), (None,None)),
])
def test_deposit_input_accepts_image_file_or_optional_typed_reference(message, expected):
    assert deposit_submission_from_message(message) == expected


def test_deposit_screenshot_prompt_is_bilingual():
    assert tr("en","deposit_screenshot_prompt") == "Send a screenshot of your payment."
    assert "ስክሪንሾት" in tr("am","deposit_screenshot_prompt")


@pytest.mark.asyncio
async def test_deposit_screenshot_is_copied_to_team_and_file_id_is_saved():
    settings=Settings.load("config.json")
    repo=SimpleNamespace(
        language=AsyncMock(return_value="en"),
        submit_deposit=AsyncMock(return_value=91),
        get_booking=AsyncMock(return_value={"id":77,"display_name":"Buyer","user_id":505,"phone":"+251911111111",
            "deposit_required":100,"service":"check_device","slot_label":"Tuesday, Jan 5 · 1:00 PM (LT)"}),
    )
    state=SimpleNamespace(get_data=AsyncMock(return_value={"booking_id":77,"method":"telebirr"}),clear=AsyncMock())
    bot=SimpleNamespace(copy_message=AsyncMock())
    message=SimpleNamespace(chat=SimpleNamespace(type="private",id=505),from_user=SimpleNamespace(id=505),
        message_id=123,bot=bot,answer=AsyncMock())

    await save_deposit_submission(message,state,repo,settings,-10055,None,"telegram-file-id")

    repo.submit_deposit.assert_awaited_once_with(77,505,"telebirr",None,"telegram-file-id",settings.deposit_max_attempts)
    bot.copy_message.assert_awaited_once()
    kwargs=bot.copy_message.await_args.kwargs
    assert kwargs["from_chat_id"]==505 and kwargs["message_id"]==123 and kwargs["chat_id"]==-10055
    assert "booking #77" in kwargs["caption"].lower() and "100 ETB" in kwargs["caption"]
    assert "Phone: +251911111111" in kwargs["caption"]
    assert kwargs["reply_markup"].inline_keyboard[0][0].callback_data=="deposit:91:verify"
    state.clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_image_deposit_input_gets_clear_screenshot_request():
    repo=SimpleNamespace(language=AsyncMock(return_value="am"))
    message=SimpleNamespace(from_user=SimpleNamespace(id=606),answer=AsyncMock())
    await deposit_needs_screenshot(message,repo)
    assert message.answer.await_args.args[0]==tr("am","deposit_screenshot_prompt")


@pytest.mark.asyncio
async def test_verify_button_prompts_worker_for_account_reference():
    from app.config import Settings

    settings=Settings.load("config.json")
    state=SimpleNamespace(update_data=AsyncMock(),set_state=AsyncMock())
    message=SimpleNamespace(chat=SimpleNamespace(id=-1001),message_id=818,answer=AsyncMock())
    call=SimpleNamespace(message=message,data="deposit:77:verify",from_user=SimpleNamespace(id=55),answer=AsyncMock())
    repo=SimpleNamespace(pending_deposit=AsyncMock(return_value={"booking_id":9,"amount":100}),
                         language=AsyncMock(return_value="am"))

    await verify_or_reject_deposit(call,state,repo,settings,-1001,{55})

    state.update_data.assert_awaited_once_with(deposit_payment_id=77,deposit_team_chat_id=-1001,deposit_team_message_id=818)
    state.set_state.assert_awaited_once_with(TeamDeposit.reference)
    assert "በሂሳባችን መዝገብ" in message.answer.await_args.args[0]


def test_team_action_requires_configured_group_and_worker_id():
    assert is_team_worker(-1001, -1001, 55, {55, 56})
    assert not is_team_worker(-1001, -1001, 57, {55, 56})
    assert not is_team_worker(-1002, -1001, 55, {55, 56})
    assert not is_team_worker(-1001, None, 55, {55, 56})


def keyboard_labels(keyboard):
    return [button.text for row in keyboard.keyboard for button in row]


def test_main_menu_has_same_language_button_and_cancel_is_bilingual():
    language_label="🌐 Language / ቋንቋ"
    assert tr("en","language_button")==tr("am","language_button")==language_label
    for language in ("en","am"):
        assert language_label in keyboard_labels(menu_kb(language))
        assert tr(language,"cancel")=="✖️ Cancel / ሰርዝ"
        assert language_label not in [button.text for row in nav_kb(language).inline_keyboard for button in row]


@pytest.mark.asyncio
async def test_language_menu_button_shows_language_choices():
    message=SimpleNamespace(from_user=SimpleNamespace(id=707),answer=AsyncMock())
    repo=SimpleNamespace(language=AsyncMock(return_value="am"))
    await language_menu_button(message,repo)
    message.answer.assert_awaited_once_with(tr("am","choose_language"),reply_markup=language_kb())


@pytest.mark.asyncio
async def test_language_choice_saves_and_redraws_menu():
    message=SimpleNamespace(answer=AsyncMock())
    call=SimpleNamespace(data="lang:am",from_user=SimpleNamespace(id=708,full_name="Test User"),
                         message=message,answer=AsyncMock())
    repo=SimpleNamespace(save_user=AsyncMock())
    await set_language(call,repo)
    repo.save_user.assert_awaited_once_with(708,"am",name="Test User")
    call.answer.assert_awaited_once()
    message.answer.assert_awaited_once_with(tr("am","menu_title"),reply_markup=menu_kb("am"))


@pytest.mark.asyncio
async def test_language_command_still_shows_language_choices():
    message=SimpleNamespace(from_user=SimpleNamespace(id=709),answer=AsyncMock())
    repo=SimpleNamespace(language=AsyncMock(return_value="en"))
    await language_command(message,repo)
    message.answer.assert_awaited_once_with(tr("en","choose_language"),reply_markup=language_kb())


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
    state = SimpleNamespace(clear=AsyncMock(), get_state=AsyncMock(return_value=None))
    message = SimpleNamespace(from_user=SimpleNamespace(id=89), answer=AsyncMock())
    repo = SimpleNamespace(language=AsyncMock(return_value="am"))
    await stale_message(message, state, repo)
    state.clear.assert_awaited_once()
    assert "/start" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_unrecognized_message_keeps_active_session():
    state = SimpleNamespace(clear=AsyncMock(), get_state=AsyncMock(return_value="BookingFlow:date"))
    message = SimpleNamespace(from_user=SimpleNamespace(id=90), answer=AsyncMock())
    repo = SimpleNamespace(language=AsyncMock(return_value="en"))
    await stale_message(message, state, repo)
    state.clear.assert_not_awaited()
    message.answer.assert_awaited_once_with(tr("en", "invalid"))


@pytest.mark.asyncio
async def test_payment_report_button_alerts_team_and_checks_client_ownership():
    from app.handlers import report_payment_or_booking
    call = SimpleNamespace(data="report:payment:13", from_user=SimpleNamespace(id=404),
                           bot=SimpleNamespace(send_message=AsyncMock()), answer=AsyncMock())
    repo = SimpleNamespace(payment_for_client=AsyncMock(return_value={"booking_id": 72}),
                           language=AsyncMock(return_value="am"))
    await report_payment_or_booking(call, repo, -1001)
    repo.payment_for_client.assert_awaited_once_with(13, 404)
    call.bot.send_message.assert_awaited_once()
    assert call.bot.send_message.await_args.args[0] == -1001

    call2 = SimpleNamespace(data="report:payment:13", from_user=SimpleNamespace(id=405),
                            bot=SimpleNamespace(send_message=AsyncMock()), answer=AsyncMock())
    repo.payment_for_client.return_value = None
    await report_payment_or_booking(call2, repo, -1001)
    call2.bot.send_message.assert_not_awaited()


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


@pytest.mark.asyncio
async def test_booking_start_records_only_a_booking_started_event():
    state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock(), set_state=AsyncMock())
    message = SimpleNamespace(from_user=SimpleNamespace(id=405, full_name="Buyer"), answer=AsyncMock())
    repo = SimpleNamespace(language=AsyncMock(return_value="en"), active_booking_count=AsyncMock(return_value=0),
                           record_booking_started=AsyncMock())
    await begin_device(message, state, repo, "check_device")
    repo.record_booking_started.assert_awaited_once_with(405)


@pytest.mark.asyncio
async def test_activity_middleware_records_private_user_id_but_not_group_messages():
    middleware = UserActivityMiddleware()
    handler = AsyncMock(return_value="handled")
    repo = SimpleNamespace(record_user_seen=AsyncMock())
    private_event = SimpleNamespace(message=SimpleNamespace(
        chat=SimpleNamespace(type="private"), from_user=SimpleNamespace(id=406)), edited_message=None, callback_query=None)
    assert await middleware(handler, private_event, {"repo": repo}) == "handled"
    repo.record_user_seen.assert_awaited_once_with(406)
    group_event = SimpleNamespace(message=SimpleNamespace(
        chat=SimpleNamespace(type="supergroup"), from_user=SimpleNamespace(id=407)), edited_message=None, callback_query=None)
    await middleware(handler, group_event, {"repo": repo})
    repo.record_user_seen.assert_awaited_once_with(406)


@pytest.mark.asyncio
async def test_stats_command_is_restricted_to_listed_worker_in_team_group():
    message = SimpleNamespace(chat=SimpleNamespace(id=-1001), from_user=SimpleNamespace(id=55), answer=AsyncMock())
    stats = {"total_users": 12, "active_today": 3, "active_7d": 7, "new_users_7d": 2,
             "booking_started_7d": 4, "confirmed": 5, "completed": 2, "cancelled": 1}
    repo = SimpleNamespace(stats=AsyncMock(return_value=stats))
    await stats_command(message, repo, -1001, {55, 56})
    repo.stats.assert_awaited_once_with()
    message.answer.assert_awaited_once_with(tr("en", "team_stats", **stats))

    outsider = SimpleNamespace(chat=SimpleNamespace(id=-1001), from_user=SimpleNamespace(id=57), answer=AsyncMock())
    await stats_command(outsider, repo, -1001, {55, 56})
    wrong_group = SimpleNamespace(chat=SimpleNamespace(id=-1002), from_user=SimpleNamespace(id=55), answer=AsyncMock())
    await stats_command(wrong_group, repo, -1001, {55, 56})
    repo.stats.assert_awaited_once_with()
    outsider.answer.assert_not_awaited()
    wrong_group.answer.assert_not_awaited()


@pytest.mark.parametrize("language", ["en", "am"])
@pytest.mark.parametrize("plan,price", [("single", 500), ("package", 900)])
def test_check_device_summary_shows_plan_shop_and_balance(language, plan, price):
    settings = Settings.load("config.json")
    data = {"service": "check_device", "device_type": "phone", "area": "Bole",
            "device_plan": plan, "slot_id": "2024-09-11-am", "slot_label": "old saved format",
            "phone": "+251912345678"}
    check_text = booking_summary(language, data, settings)
    assert tr(language, f"plan_{plan}") in check_text
    assert tr(language, "check_terms", plan=tr(language, f"plan_{plan}")) in check_text
    assert "time limit" not in check_text.lower()
    assert f"{price} ETB" in check_text if language == "en" else f"{price} ብር" in check_text
    assert "one shop only" in check_text.lower() if language == "en" else "አንድ ሱቅ ብቻ" in check_text
    if language == "en":
        assert "Area: Bole" in check_text
    else:
        assert "አካባቢ፦ ቦሌ" in check_text and "Area: Bole" not in check_text
    payment_heading = "\n\nPAYMENT\n" if language == "en" else "\n\nክፍያ\n"
    assert payment_heading in check_text
    assert check_text.index("SLOT HOLD" if language == "en" else "የሰዓት ይዞታ") < check_text.index("CANCELLATION" if language == "en" else "ስረዛ")
    assert check_text.index("CANCELLATION" if language == "en" else "ስረዛ") < check_text.index("RESCHEDULING" if language == "en" else "የቀጠሮ ለውጥ")
    shop_text = booking_summary(language, {**data, "service": "shop_with_me"}, settings)
    assert tr(language, "check_terms", plan=tr(language, f"plan_{plan}")) not in shop_text
