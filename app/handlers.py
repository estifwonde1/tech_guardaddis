from datetime import date
import re
import unicodedata
import uuid

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)
from aiogram.exceptions import TelegramAPIError
from .config import Settings
from .db import Repository
from .i18n import tr

router = Router()

class BookingFlow(StatesGroup):
    device = State(); area = State(); other_area = State(); weekday = State(); date = State(); slot = State(); phone = State(); summary = State()
class QuestionFlow(StatesGroup): question = State()
class RatingFlow(StatesGroup): stars = State(); comment = State()

DEVICES = ("phone", "laptop", "tablet")

def clean_single_line(value: str, max_length: int = 120) -> str:
    clean = "".join(" " if char.isspace() else char for char in value if char.isspace() or not unicodedata.category(char).startswith("C"))
    return " ".join(clean.split())[:max_length]

def normalize_phone(value: str) -> str | None:
    if not value or len(value) > 32 or not re.fullmatch(r"[+0-9() .-]+", value): return None
    compact = re.sub(r"[() .-]", "", value)
    if re.fullmatch(r"0[97]\d{8}", compact): return "+251" + compact[1:]
    if re.fullmatch(r"\+251[97]\d{8}", compact): return compact
    if compact.startswith("+251"): return None
    if re.fullmatch(r"\+[1-9]\d{7,14}", compact): return compact
    return None

def is_team_worker(chat_id: int, team_id: int | None, user_id: int, worker_ids: set[int]) -> bool:
    return team_id is not None and chat_id == team_id and user_id in worker_ids

async def lang_for(user_id: int, repo: Repository) -> str: return await repo.language(user_id)
def ordinal_day(day: int) -> str:
    suffix="th" if 10 <= day % 100 <= 20 else {1:"st",2:"nd",3:"rd"}.get(day % 10,"th")
    return f"{day}{suffix}"
def format_date(date_value: str, lang: str) -> str:
    day=date.fromisoformat(date_value)
    return tr(lang,"date_format",weekday=tr(lang,"weekday_"+day.strftime("%A").lower()),month=tr(lang,"month_"+day.strftime("%B").lower()),day=day.day,day_ordinal=ordinal_day(day.day),year=day.year)
def format_slot(slot, lang: str) -> str:
    return tr(lang,"slot_format",date=format_date(slot.date,lang),time=slot.time)
def menu_kb(lang: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text=tr(lang,"menu_check_device")), KeyboardButton(text=tr(lang,"menu_shop_with_me"))],
        [KeyboardButton(text=tr(lang,"ask_us")), KeyboardButton(text=tr(lang,"my_booking"))],
    ], resize_keyboard=True)
def language_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="አማርኛ",callback_data="lang:am"),InlineKeyboardButton(text="English",callback_data="lang:en")]])
def nav_kb(lang: str, back: str = "back") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,back),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]])
def options_kb(lang: str, values: list[tuple[str,str]], back: str = "back") -> InlineKeyboardMarkup:
    rows=[[InlineKeyboardButton(text=tr(lang,label),callback_data=f"pick:{key}")] for key,label in values]
    rows.append([InlineKeyboardButton(text=tr(lang,back),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
async def say_step(message: Message, lang: str, text: str, keyboard: InlineKeyboardMarkup):
    await message.answer(text, reply_markup=keyboard)

def booking_summary(lang: str, data: dict, settings: Settings) -> str:
    service=tr(lang,data["service"]); device=tr(lang,data["device_type"]); price=settings.prices[data["service"]]
    text=tr(lang,"summary",service=service,device=device,area=data["area"],slot=data["slot_label"],phone=data["phone"],price=price)
    if data["service"]=="check_device":
        text += "\n" + tr(lang,"extra_device_note",price=settings.prices["extra_device"])
    return text

@router.message(CommandStart())
async def start(message: Message, state: FSMContext, repo: Repository):
    await state.clear()
    await repo.save_user(message.from_user.id, name=clean_single_line(message.from_user.full_name))
    await message.answer(tr(await lang_for(message.from_user.id,repo),"choose_language"), reply_markup=language_kb())


@router.message(Command("chatid"))
async def chat_id_command(message: Message, repo: Repository):
    lang=await lang_for(message.from_user.id,repo)
    await message.answer(tr(lang,"chat_id",chat_id=message.chat.id))

@router.message(Command("language"))
async def language_command(message: Message, repo: Repository):
    await message.answer(tr(await lang_for(message.from_user.id,repo),"choose_language"),reply_markup=language_kb())

@router.callback_query(F.data.startswith("lang:"))
async def set_language(call: CallbackQuery, repo: Repository):
    lang=call.data.split(":",1)[1]
    if lang not in {"en","am"}: return await call.answer()
    await repo.save_user(call.from_user.id,lang,name=clean_single_line(call.from_user.full_name))
    await call.answer()
    await call.message.answer(tr(lang,"language_saved"))
    await call.message.answer(tr(lang,"menu_title"),reply_markup=menu_kb(lang))

@router.message(Command("help"))
async def help_cmd(message: Message,repo: Repository):
    lang=await lang_for(message.from_user.id,repo); await message.answer(tr(lang,"help"),reply_markup=menu_kb(lang))

async def begin_device(message: Message, state: FSMContext, repo: Repository, service: str):
    lang=await lang_for(message.from_user.id,repo)
    if await repo.active_booking_count(message.from_user.id) >= 2:
        await message.answer(tr(lang,"active_booking_limit"),reply_markup=menu_kb(lang))
        return
    await state.clear(); await state.update_data(service=service,request_id=str(uuid.uuid4()))
    await state.set_state(BookingFlow.device)
    hint=tr(lang,"service_check_hint" if service=="check_device" else "service_shop_hint")
    await say_step(message,lang,hint+"\n"+tr(lang,"choose_device"),options_kb(lang,[(d,d) for d in DEVICES]))

@router.message(F.text.in_(["Check a device I found","Check a device","ያገኘሁትን መሣሪያ ያስመርምሩ","መሣሪያ ማስመርመር"]))
async def start_check(message: Message,state: FSMContext,repo: Repository): await begin_device(message,state,repo,"check_device")
@router.message(F.text.in_(["Help me shop","Shop with me","በግዢ እርዱኝ","አብረውኝ ይግዙ"]))
async def start_shop(message: Message,state: FSMContext,repo: Repository): await begin_device(message,state,repo,"shop_with_me")

@router.callback_query(F.data.startswith("pick:"),BookingFlow.device)
async def pick_device(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    device=call.data[5:]
    if device not in DEVICES: return await call.answer()
    await state.update_data(device_type=device); await state.set_state(BookingFlow.area)
    lang=await lang_for(call.from_user.id,repo)
    rows=[[InlineKeyboardButton(text=a,callback_data=f"area:{i}")] for i,a in enumerate(settings.areas)]
    rows.append([InlineKeyboardButton(text=tr(lang,"other"),callback_data="area:other")])
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    await call.message.edit_text(tr(lang,"choose_area"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)); await call.answer()

@router.callback_query(F.data.startswith("area:"),BookingFlow.area)
async def pick_area(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    value=call.data[5:]; lang=await lang_for(call.from_user.id,repo)
    if value=="other":
        await state.set_state(BookingFlow.other_area)
        await call.message.edit_text(tr(lang,"type_area"),reply_markup=nav_kb(lang)); await call.answer(); return
    try: area=settings.areas[int(value)]
    except (ValueError,IndexError): return await call.answer()
    await state.update_data(area=area); await show_weekdays(call.message,state,repo,settings,lang,edit=True); await call.answer()

async def free_slots(repo: Repository, settings: Settings):
    slots=settings.upcoming_slots()
    free=await repo.free_slots([s.id for s in slots],settings.capacity_per_slot)
    return [s for s in slots if s.id in free]

async def show_weekdays(message: Message,state: FSMContext,repo: Repository,settings: Settings,lang: str,edit: bool=False):
    choices=await free_slots(repo,settings)
    weekdays=sorted({date.fromisoformat(s.date).weekday() for s in choices})
    if not weekdays:
        await state.clear()
        if edit: await message.edit_text(tr(lang,"no_slots"))
        else: await message.answer(tr(lang,"no_slots"),reply_markup=menu_kb(lang))
        return
    await state.set_state(BookingFlow.weekday)
    rows=[[InlineKeyboardButton(text=tr(lang,"weekday_"+date(2024,1,1+day).strftime("%A").lower()),callback_data=f"weekday:{day}")] for day in weekdays]
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    method=message.edit_text if edit else message.answer
    await method(tr(lang,"choose_weekday"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

async def show_dates(message: Message,state: FSMContext,repo: Repository,settings: Settings,lang: str,weekday: int,edit: bool=False):
    choices=await free_slots(repo,settings)
    dates=sorted({s.date for s in choices if date.fromisoformat(s.date).weekday()==weekday})
    if not dates:
        await state.update_data(weekday=weekday)
        await state.set_state(BookingFlow.date)
        method=message.edit_text if edit else message.answer
        await method(tr(lang,"no_slots"),reply_markup=nav_kb(lang))
        return
    await state.update_data(weekday=weekday)
    await state.set_state(BookingFlow.date)
    rows=[[InlineKeyboardButton(text=format_date(day,lang),callback_data=f"date:{day}")] for day in dates]
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    method=message.edit_text if edit else message.answer
    await method(tr(lang,"choose_date"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

async def show_times(message: Message,state: FSMContext,repo: Repository,settings: Settings,lang: str,date_value: str,edit: bool=False):
    choices=await free_slots(repo,settings)
    choices=[s for s in choices if s.date==date_value]
    if not choices:
        await state.update_data(selected_date=date_value)
        await state.set_state(BookingFlow.slot)
        method=message.edit_text if edit else message.answer
        await method(tr(lang,"no_slots"),reply_markup=nav_kb(lang))
        return
    await state.update_data(selected_date=date_value)
    await state.set_state(BookingFlow.slot)
    rows=[[InlineKeyboardButton(text=s.time,callback_data=f"slot:{s.id}")] for s in choices]
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    method=message.edit_text if edit else message.answer
    await method(tr(lang,"choose_time",date=format_date(date_value,lang)),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data.startswith("weekday:"),BookingFlow.weekday)
async def pick_weekday(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    try: weekday=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    if weekday not in range(7): return await call.answer()
    lang=await lang_for(call.from_user.id,repo)
    await show_dates(call.message,state,repo,settings,lang,weekday,edit=True)
    await call.answer()

@router.callback_query(F.data.startswith("date:"),BookingFlow.date)
async def pick_date(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    date_value=call.data.split(":",1)[1]
    try: date.fromisoformat(date_value)
    except ValueError: return await call.answer()
    lang=await lang_for(call.from_user.id,repo)
    await show_times(call.message,state,repo,settings,lang,date_value,edit=True)
    await call.answer()

@router.message(BookingFlow.other_area)
async def typed_area(message: Message,state: FSMContext,repo: Repository,settings: Settings):
    area=clean_single_line(message.text or "")
    if not area or len(area)>120:
        return await message.answer(tr(await lang_for(message.from_user.id,repo),"invalid"))
    await state.update_data(area=area); lang=await lang_for(message.from_user.id,repo)
    await show_weekdays(message,state,repo,settings,lang)

@router.callback_query(F.data.startswith("slot:"),BookingFlow.slot)
async def pick_slot(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    slot_id=call.data[5:]; slot=next((s for s in settings.upcoming_slots() if s.id==slot_id),None)
    if not slot or slot_id not in await repo.free_slots([slot_id],settings.capacity_per_slot):
        await call.answer(tr(await lang_for(call.from_user.id,repo),"slot_taken"),show_alert=True); return
    lang=await lang_for(call.from_user.id,repo)
    await state.update_data(slot_id=slot.id,slot_label=format_slot(slot,lang)); await state.set_state(BookingFlow.phone)
    kb=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=tr(lang,"share_phone"),request_contact=True)],[KeyboardButton(text=tr(lang,"back")),KeyboardButton(text=tr(lang,"cancel"))]],resize_keyboard=True,one_time_keyboard=True)
    await call.message.answer(tr(lang,"ask_phone"),reply_markup=kb); await call.answer()

async def phone_step(message: Message,state: FSMContext,repo: Repository,settings: Settings,phone: str):
    lang=await lang_for(message.from_user.id,repo)
    normalized=normalize_phone(phone)
    if normalized is None:
        return await message.answer(tr(lang,"invalid"))
    data=await state.get_data(); await state.update_data(phone=normalized); await state.set_state(BookingFlow.summary)
    data["phone"]=normalized
    text=booking_summary(lang,data,settings)
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"confirm"),callback_data="booking:confirm")],[InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]])
    await message.answer(text,reply_markup=kb)

@router.message(BookingFlow.phone,F.contact)
async def contact_phone(message: Message,state: FSMContext,repo: Repository,settings: Settings):
    if message.contact.user_id and message.contact.user_id != message.from_user.id: return await message.answer(tr(await lang_for(message.from_user.id,repo),"invalid"))
    await phone_step(message,state,repo,settings,message.contact.phone_number)
@router.message(BookingFlow.phone,F.text)
async def typed_phone(message: Message,state: FSMContext,repo: Repository,settings: Settings):
    if message.text in ("Back","ተመለስ"): return await back_from_text(message,state,repo,settings)
    if message.text in ("Cancel","ሰርዝ"): return await cancel_flow(message,state,repo)
    await phone_step(message,state,repo,settings,message.text.strip())

@router.callback_query(F.data=="booking:confirm",BookingFlow.summary)
async def confirm_booking(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings,team_id: int | None):
    data=await state.get_data(); data.update(user_id=call.from_user.id,price=settings.prices[data["service"]])
    result=await repo.create_booking(data,settings.capacity_per_slot,active_limit=2)
    lang=await lang_for(call.from_user.id,repo); await state.clear()
    if result == "active_limit":
        await call.message.answer(tr(lang,"active_booking_limit"),reply_markup=menu_kb(lang)); await call.answer(); return
    if result == "same_client_slot":
        await call.message.answer(tr(lang,"same_slot_booking"),reply_markup=menu_kb(lang)); await call.answer(); return
    if result is None:
        await call.message.answer(tr(lang,"slot_taken"),reply_markup=menu_kb(lang)); await call.answer(); return
    booking_id,created=result
    if not created:
        await call.message.answer(tr(lang,"booking_already_confirmed"),reply_markup=menu_kb(lang)); await call.answer(); return
    if team_id is None:
        await call.message.answer(tr(lang,"team_not_configured"),reply_markup=menu_kb(lang))
        await call.answer()
        return
    team_lang="en"
    text=tr(team_lang,"team_new_booking",id=booking_id,name=clean_single_line(call.from_user.full_name),user_id=call.from_user.id,service=tr(team_lang,data["service"]),device=tr(team_lang,data["device_type"]),area=clean_single_line(data["area"]),slot=data["slot_label"],phone=data["phone"],price=data["price"])
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(team_lang,"take_it"),callback_data=f"claim:{booking_id}")]])
    try:
        await call.bot.send_message(team_id,text,reply_markup=kb)
    except TelegramAPIError:
        await call.message.answer(tr(lang,"booking_notify_failed"),reply_markup=menu_kb(lang))
        await call.answer()
        return
    await call.message.answer(tr(lang,"booking_created"),reply_markup=menu_kb(lang))
    await call.answer()

@router.callback_query(F.data=="flow:cancel")
async def cancel_cb(call: CallbackQuery,state: FSMContext,repo: Repository):
    await state.clear(); lang=await lang_for(call.from_user.id,repo)
    await call.message.answer(tr(lang,"cancelled"),reply_markup=menu_kb(lang)); await call.answer()
async def cancel_flow(message: Message,state: FSMContext,repo: Repository):
    await state.clear(); lang=await lang_for(message.from_user.id,repo); await message.answer(tr(lang,"cancelled"),reply_markup=menu_kb(lang))

@router.callback_query(F.data=="flow:back")
async def back_cb(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    current=await state.get_state(); data=await state.get_data(); lang=await lang_for(call.from_user.id,repo)
    if current==BookingFlow.device.state:
        await state.clear(); await call.message.answer(tr(lang,"menu_title"),reply_markup=menu_kb(lang))
    elif current in (BookingFlow.area.state,BookingFlow.other_area.state):
        await state.set_state(BookingFlow.device)
        hint=tr(lang,"service_check_hint" if data.get("service")=="check_device" else "service_shop_hint")
        await call.message.edit_text(hint+"\n"+tr(lang,"choose_device"),reply_markup=options_kb(lang,[(d,d) for d in DEVICES]))
    elif current==BookingFlow.weekday.state:
        await state.set_state(BookingFlow.area)
        rows=[[InlineKeyboardButton(text=a,callback_data=f"area:{i}")] for i,a in enumerate(settings.areas)]
        rows += [[InlineKeyboardButton(text=tr(lang,"other"),callback_data="area:other")],[InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]]
        await call.message.edit_text(tr(lang,"choose_area"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif current==BookingFlow.date.state:
        await show_weekdays(call.message,state,repo,settings,lang,edit=True)
    elif current==BookingFlow.slot.state:
        await show_dates(call.message,state,repo,settings,lang,int(data.get("weekday",0)),edit=True)
    elif current==BookingFlow.phone.state:
        await state.set_state(BookingFlow.slot); await show_times(call.message,state,repo,settings,lang,data["selected_date"])
    elif current==BookingFlow.summary.state:
        await state.set_state(BookingFlow.phone)
        kb=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=tr(lang,"share_phone"),request_contact=True)],[KeyboardButton(text=tr(lang,"back")),KeyboardButton(text=tr(lang,"cancel"))]],resize_keyboard=True,one_time_keyboard=True)
        await call.message.answer(tr(lang,"ask_phone"),reply_markup=kb)
    else:
        await state.clear()
        await call.message.answer(tr(lang,"menu_title"),reply_markup=menu_kb(lang))
    await call.answer()

async def back_from_text(message: Message,state: FSMContext,repo: Repository,settings: Settings):
    data=await state.get_data(); lang=await lang_for(message.from_user.id,repo)
    await state.set_state(BookingFlow.slot); await show_times(message,state,repo,settings,lang,data["selected_date"])

@router.callback_query(F.data.startswith("claim:"))
async def claim_booking(call: CallbackQuery,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids): return await call.answer()
    booking_id=int(call.data.split(":")[1]); name=clean_single_line(call.from_user.full_name)
    if not await repo.claim(booking_id,call.from_user.id,name):
        await call.answer(tr("en","already_claimed"),show_alert=True); return
    row=await repo.get_booking(booking_id); lang=await lang_for(row["user_id"],repo)
    await call.bot.send_message(row["user_id"],tr(lang,"assigned_client",name=name))
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr("en","mark_done"),callback_data=f"status:{booking_id}:done"),InlineKeyboardButton(text=tr("en","mark_cancelled"),callback_data=f"status:{booking_id}:cancelled"),InlineKeyboardButton(text=tr("en","mark_no_show"),callback_data=f"status:{booking_id}:no_show")]])
    await call.message.edit_reply_markup(reply_markup=kb); await call.answer(tr("en","claimed",id=booking_id,name=name))

@router.callback_query(F.data.startswith("status:"))
async def set_status(call: CallbackQuery,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids):return await call.answer()
    _,bid_s,status=call.data.split(":"); bid=int(bid_s)
    if not await repo.update_status(bid,call.from_user.id,status): return await call.answer(tr("en","only_assigned"),show_alert=True)
    row=await repo.get_booking(bid); lang=await lang_for(row["user_id"],repo)
    await call.bot.send_message(row["user_id"],tr(lang,"status_updated",id=bid,status=tr(lang,"status_"+status)))
    if status=="done":
        kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"⭐ {n}",callback_data=f"rating:{bid}:{n}") for n in range(1,6)]])
        await call.bot.send_message(row["user_id"],tr(lang,"rating_prompt"),reply_markup=kb)
    await call.message.edit_reply_markup(reply_markup=None); await call.answer()

@router.callback_query(F.data.regexp(r"^rating:\d+:\d+$"))
async def rating_pick(call: CallbackQuery,state: FSMContext,repo: Repository):
    parts=call.data.split(":"); lang=await lang_for(call.from_user.id,repo)
    bid,rating=int(parts[1]),int(parts[2])
    if rating not in range(1,6) or not await repo.rating_allowed(bid,call.from_user.id):
        return await call.answer(tr(await lang_for(call.from_user.id,repo),"rating_not_allowed"),show_alert=True)
    await state.update_data(booking_id=bid,rating=rating); await state.set_state(RatingFlow.comment)
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"skip"),callback_data="rating:skipcomment")]])
    await call.message.answer(tr(lang,"rating_comment_prompt"),reply_markup=kb); await call.answer()
@router.callback_query(F.data=="rating:skipcomment",RatingFlow.comment)
async def rating_skip(call: CallbackQuery,state: FSMContext,repo: Repository):
    data=await state.get_data(); saved=await repo.add_rating(data["booking_id"],call.from_user.id,data["rating"],None); await state.clear()
    key="rating_thanks" if saved else "rating_not_allowed"
    await call.message.answer(tr(await lang_for(call.from_user.id,repo),key)); await call.answer()
@router.message(RatingFlow.comment,F.text)
async def rating_comment(message: Message,state: FSMContext,repo: Repository):
    data=await state.get_data(); saved=await repo.add_rating(data["booking_id"],message.from_user.id,data["rating"],message.text[:2000]); await state.clear()
    key="rating_thanks" if saved else "rating_not_allowed"
    await message.answer(tr(await lang_for(message.from_user.id,repo),key))

@router.message(F.text.in_(["Ask us","ይጠይቁን"]))
async def ask_start(message: Message,state: FSMContext,repo: Repository):
    await repo.save_user(message.from_user.id,name=clean_single_line(message.from_user.full_name))
    lang=await lang_for(message.from_user.id,repo); await state.set_state(QuestionFlow.question)
    await message.answer(tr(lang,"question_prompt"),reply_markup=nav_kb(lang))
@router.message(QuestionFlow.question,F.text)
async def forward_question(message: Message,state: FSMContext,repo: Repository,team_id: int | None):
    lang=await lang_for(message.from_user.id,repo)
    if message.text in ("Cancel","ሰርዝ"): return await cancel_flow(message,state,repo)
    if not await repo.consume_ask_quota(message.from_user.id):
        await state.clear()
        return await message.answer(tr(lang,"ask_limit"),reply_markup=menu_kb(lang))
    if team_id is None:
        await state.clear()
        return await message.answer(tr(lang,"question_not_forwarded"),reply_markup=menu_kb(lang))
    header=tr("en","team_question",name=clean_single_line(message.from_user.full_name),username=clean_single_line(message.from_user.username or "-",64),user_id=message.from_user.id)
    question=message.text or ""
    body=header+"\n\n"+question
    if len(body)>4000: body=body[:3999]+"…"
    try:
        copied=await message.bot.send_message(team_id,body)
    except TelegramAPIError:
        await state.clear()
        return await message.answer(tr(lang,"question_not_forwarded"),reply_markup=menu_kb(lang))
    await repo.add_support_message(copied.message_id,message.from_user.id,message.message_id); await state.clear()
    await message.answer(tr(lang,"question_sent"),reply_markup=menu_kb(lang))

@router.message(F.chat.type.in_({"group","supergroup"}),F.reply_to_message)
async def team_reply(message: Message,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(message.chat.id,team_id,message.from_user.id,worker_ids) or not message.text:return
    user_id=await repo.support_user(message.reply_to_message.message_id)
    if user_id:
        lang=await lang_for(user_id,repo); await message.bot.send_message(user_id,tr(lang,"team_reply",reply=message.text))

@router.message(F.text.in_(["My booking","ቦታ ማስያዣዬ"]))
async def my_booking(message: Message,repo: Repository):
    lang=await lang_for(message.from_user.id,repo); rows=await repo.user_bookings(message.from_user.id)
    if not rows:return await message.answer(tr(lang,"booking_none"))
    parts=[]; buttons=[]
    for row in rows:
        parts.append(tr(lang,"booking_status",id=row["id"],status=tr(lang,"status_"+row["status"]),service=tr(lang,row["service"]),device=tr(lang,row["device_type"]),area=row["area"],slot=row["slot_label"],price=row["price"]))
        if row["status"] in ("pending","assigned"):
            buttons.append([InlineKeyboardButton(text=tr(lang,"cancel_booking")+f" #{row['id']}",callback_data=f"mycancel:{row['id']}")])
    text=tr(lang,"booking_list_heading")+"\n\n"+"\n\n".join(parts)
    keyboard=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    await message.answer(text,reply_markup=keyboard)
@router.callback_query(F.data.startswith("mycancel:"))
async def my_cancel(call: CallbackQuery,repo: Repository):
    bid=int(call.data.split(":")[1]); ok=await repo.cancel_booking(bid,call.from_user.id); lang=await lang_for(call.from_user.id,repo)
    await call.message.answer(tr(lang,"booking_cancelled" if ok else "booking_none")); await call.answer()

@router.callback_query()
async def stale_callback(call: CallbackQuery,state: FSMContext,repo: Repository):
    await state.clear()
    lang=await lang_for(call.from_user.id,repo)
    await call.answer()
    if call.message:
        await call.message.answer(tr(lang,"flow_expired"),reply_markup=menu_kb(lang))

@router.message(F.chat.type == "private")
async def stale_message(message: Message,state: FSMContext,repo: Repository):
    if message.from_user is None: return
    await state.clear()
    lang=await lang_for(message.from_user.id,repo)
    await message.answer(tr(lang,"flow_expired"),reply_markup=menu_kb(lang))
