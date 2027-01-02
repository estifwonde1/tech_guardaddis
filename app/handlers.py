from datetime import date, timedelta
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
import re
import unicodedata
import uuid
from urllib.parse import quote

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)
from aiogram.exceptions import TelegramAPIError
from .config import Settings, Slot
from .db import Repository
from .i18n import tr

router = Router()

def localized_labels(*keys: str, aliases: tuple[str, ...] = ()) -> list[str]:
    labels=[tr(language,key) for language in ("en","am") for key in keys]
    return list(dict.fromkeys([*labels,*aliases]))

class BookingFlow(StatesGroup):
    device = State(); package = State(); area = State(); other_area = State(); date = State(); slot = State(); phone = State(); summary = State()
class QuestionFlow(StatesGroup): question = State()
class RatingFlow(StatesGroup): stars = State(); comment = State()
class TeamPayment(StatesGroup): reference = State()
class TeamDeposit(StatesGroup): reference = State()
class DepositFlow(StatesGroup): submission = State()
class RescheduleFlow(StatesGroup): date = State(); slot = State()

DEVICES = ("phone", "laptop", "tablet")
WORKER_BADGE_PATH = Path(__file__).parent / "assets" / "worker_badge_template.png"
AREA_LABELS = {
    "bole": "area_bole",
    "piazza": "area_piazza",
    "kazanchis": "area_kazanchis",
    "cmc": "area_cmc",
    "megenagna": "area_megenagna",
}

def area_label(area: str, lang: str) -> str:
    key=AREA_LABELS.get(area.strip().casefold())
    return tr(lang,key) if lang=="am" and key else area

def area_selection_kb(settings: Settings, lang: str) -> InlineKeyboardMarkup:
    rows=[[InlineKeyboardButton(text=area_label(area,lang),callback_data=f"area:{i}")]
          for i,area in enumerate(settings.areas)]
    rows.append([InlineKeyboardButton(text=tr(lang,"other"),callback_data="area:other")])
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),
                 InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def clean_single_line(value: str, max_length: int = 120) -> str:
    clean = "".join(" " if char.isspace() else char for char in value if char.isspace() or not unicodedata.category(char).startswith("C"))
    return " ".join(clean.split())[:max_length]

def normalize_phone(value: str) -> str | None:
    if not value or len(value) > 32 or not re.fullmatch(r"[+0-9() .-]+", value): return None
    compact = re.sub(r"[() .-]", "", value)
    if re.fullmatch(r"0[97]\d{8}", compact): return "+251" + compact[1:]
    if re.fullmatch(r"\+251[97]\d{8}", compact): return compact
    if re.fullmatch(r"251[97]\d{8}", compact): return "+" + compact
    return None

def is_team_worker(chat_id: int, team_id: int | None, user_id: int, worker_ids: set[int]) -> bool:
    return team_id is not None and chat_id == team_id and user_id in worker_ids

async def lang_for(user_id: int, repo: Repository) -> str: return await repo.language(user_id)
def ordinal_day(day: int) -> str:
    suffix="th" if 10 <= day % 100 <= 20 else {1:"st",2:"nd",3:"rd"}.get(day % 10,"th")
    return f"{day}{suffix}"

def ethiopian_calendar_date(gregorian_day: date) -> tuple[int, int, int]:
    """Return the Ethiopian year, month, and day for a Gregorian date."""
    a=(14-gregorian_day.month)//12
    year=gregorian_day.year+4800-a
    month=gregorian_day.month+12*a-3
    jdn=gregorian_day.day+(153*month+2)//5+365*year+year//4-year//100+year//400-32045

    days=jdn-1723856
    cycle_day=days%1461
    day_of_year=cycle_day%365+365*(cycle_day//1460)
    ethiopian_year=4*(days//1461)+cycle_day//365-cycle_day//1460
    ethiopian_month, month_day=divmod(day_of_year,30)
    return ethiopian_year, ethiopian_month+1, month_day+1

def format_date(date_value: str, lang: str) -> str:
    day=date.fromisoformat(date_value)
    weekday=tr(lang,"weekday_"+day.strftime("%A").lower())
    if lang=="am":
        year,month,month_day=ethiopian_calendar_date(day)
        return tr(lang,"date_format",weekday=weekday,month=tr(lang,f"ethiopian_month_{month}"),day=month_day,day_ordinal=ordinal_day(month_day),year=year,gregorian_date=day.isoformat())
    return tr(lang,"date_format",weekday=weekday,month=tr(lang,"month_"+day.strftime("%B").lower()),day=day.day,day_ordinal=ordinal_day(day.day),year=day.year)

def format_local_time(time_value: str, lang: str) -> str:
    international=datetime.strptime(time_value,"%H:%M")
    if lang!="am":
        return tr("en","local_time",time=international.strftime("%H:%M"))
    ethiopian_hour=(international.hour-6)%12 or 12
    if 6<=international.hour<12: period="ethiopian_morning"
    elif 12<=international.hour<18: period="ethiopian_afternoon"
    elif international.hour>=18: period="ethiopian_evening"
    else: period="ethiopian_night"
    ethiopian_time=f"{ethiopian_hour}:{international.minute:02d}"
    return tr("am","ethiopian_time_format",time=ethiopian_time,period=tr("am",period),international=international.strftime("%H:%M"))

def format_slot(slot, lang: str) -> str:
    return tr(lang,"slot_format",date=format_date(slot.date,lang),time=format_local_time(slot.time,lang))

def format_slot_id(slot_id: str, lang: str, settings: Settings) -> str:
    try:
        day_text,template_id=slot_id[:10],slot_id[11:]
        template=next(item for item in [*settings.time_slots,*settings.legacy_time_slots] if item.id==template_id)
        return format_slot(Slot(id=slot_id,date=day_text,time=template.time),lang)
    except (ValueError,StopIteration):
        return ""

def format_booking_slot(row, lang: str, settings: Settings) -> str:
    try: slot_id=row["slot_id"]
    except (KeyError,TypeError): slot_id=None
    if slot_id:
        formatted=format_slot_id(slot_id,lang,settings)
        if formatted: return formatted
    try: return row["slot_label"]
    except (KeyError,TypeError): return ""

def date_page_slice(slots, page: int, page_size: int = 7) -> tuple[list[str], int, bool]:
    days=sorted({slot.date for slot in slots})
    last_page=max(0,(len(days)-1)//page_size)
    page=min(max(page,0),last_page)
    start=page*page_size
    return days[start:start+page_size],page,start+page_size<len(days)

def date_button_label(day_text: str, lang: str, today: date | None = None) -> str:
    label=format_date(day_text,lang)
    local_today=today or datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()
    if date.fromisoformat(day_text)==local_today+timedelta(days=1):
        return tr(lang,"tomorrow_marker",date=label)
    return label
def menu_kb(lang: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text=tr(lang,"menu_check_device")), KeyboardButton(text=tr(lang,"menu_shop_with_me"))],
        [KeyboardButton(text=tr(lang,"ask_us")), KeyboardButton(text=tr(lang,"my_booking"))],
        [KeyboardButton(text=tr(lang,"language_button"))],
    ], resize_keyboard=True)
def assigned_actions_kb(booking_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=tr("en","mark_done"),callback_data=f"status:{booking_id}:done"),InlineKeyboardButton(text=tr("en","mark_cancelled"),callback_data=f"status:{booking_id}:cancelled"),InlineKeyboardButton(text=tr("en","mark_no_show"),callback_data=f"status:{booking_id}:no_show")],
        [InlineKeyboardButton(text=tr("en","payment_received"),callback_data=f"paybal:{booking_id}")],
    ])

def assigned_client_notice(lang: str, name: str, worker_id: int, username: str | None,
                           phone: str | None) -> tuple[str, InlineKeyboardMarkup]:
    safe_username=username.lstrip("@") if username and re.fullmatch(r"@?[A-Za-z0-9_]{5,32}",username) else None
    message_url=f"https://t.me/{safe_username}" if safe_username else f"tg://user?id={worker_id}"
    text=tr(lang,"assigned_client",name=clean_single_line(name,80))
    rows=[[InlineKeyboardButton(text=tr(lang,"message_inspector"),url=message_url)]]
    if safe_username:
        text += "\n" + tr(lang,"assigned_contact_telegram",username=safe_username)
    if phone:
        text += "\n" + tr(lang,"assigned_contact_phone",phone=phone)
        rows.append([InlineKeyboardButton(text=tr(lang,"open_phone_contact"),url=f"tg://resolve?phone={quote(phone,safe='')}")])
    return text,InlineKeyboardMarkup(inline_keyboard=rows)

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
    service=tr(lang,data["service"]); device=tr(lang,data["device_type"])
    plan=data.get("device_plan","single")
    price=settings.prices[f"check_device_{plan}"] if data["service"]=="check_device" else settings.prices["shop_with_me"]
    slot=format_slot_id(data["slot_id"],lang,settings) if data.get("slot_id") else ""
    if not slot: slot=data["slot_label"]
    text=tr(lang,"summary",service=service,device=device,area=area_label(data["area"],lang),slot=slot,phone=data["phone"],price=price)
    if data["service"]=="check_device":
        text += "\n" + tr(lang,"check_terms",plan=tr(lang,f"plan_{plan}"))
    deposit_key=plan if data["service"]=="check_device" else "shop_with_me"
    deposit=settings.deposit_amounts[deposit_key]
    text += "\n\n" + tr(lang,"deposit_terms",deposit=deposit,balance=max(0,price-deposit),hold_minutes=settings.deposit_hold_minutes,reschedule_hours=settings.reschedule_min_hours)
    return text

def deposit_methods_kb(lang: str, booking_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"payment_method_telebirr"),callback_data=f"depositmethod:{booking_id}:telebirr"),InlineKeyboardButton(text=tr(lang,"payment_method_bank"),callback_data=f"depositmethod:{booking_id}:bank")]])

def payment_account_text(lang: str, method: str, settings: Settings) -> str:
    account=settings.payment_accounts
    if method=="telebirr":
        return tr(lang,"deposit_account_telebirr",name=account["telebirr_name"],number=account["telebirr_number"])
    return tr(lang,"deposit_account_bank",bank=account["bank_name"],account=account["bank_account"],name=account["bank_account_name"])

def slot_start_from_id(slot_id: str, settings: Settings) -> datetime | None:
    try:
        date_text,template_id=slot_id[:10],slot_id[11:]
        template=next(item for item in settings.time_slots if item.id==template_id)
        start_text=template.time.split("–",1)[0].split("-",1)[0].strip()
        return datetime.combine(date.fromisoformat(date_text),datetime.strptime(start_text,"%H:%M").time(),ZoneInfo("Africa/Addis_Ababa"))
    except (ValueError,StopIteration): return None

def team_booking_text(row, settings: Settings) -> str:
    lang="en"
    option_line=tr(lang,"team_option_line",option=tr(lang,f"plan_{row['device_plan']}")) if row["service"]=="check_device" else ""
    return tr(lang,"team_new_booking",id=row["id"],name=clean_single_line(row["display_name"] or "Client"),user_id=row["user_id"],service=tr(lang,row["service"]),device=tr(lang,row["device_type"]),option_line=option_line,area=clean_single_line(row["area"]),slot=format_booking_slot(row,lang,settings),phone=row["phone"],price=row["price"])

async def send_team_claim(bot,team_id: int,booking,settings: Settings) -> None:
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr("en","take_it"),callback_data=f"claim:{booking['id']}")]])
    await bot.send_message(team_id,team_booking_text(booking,settings),reply_markup=kb)

def deposit_verification_kb(payment_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr("en","verify_deposit"),callback_data=f"deposit:{payment_id}:verify"),InlineKeyboardButton(text=tr("en","reject_deposit"),callback_data=f"deposit:{payment_id}:reject")]])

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

@router.message(F.text==tr("en","language_button"))
async def language_menu_button(message: Message, repo: Repository):
    await message.answer(tr(await lang_for(message.from_user.id,repo),"choose_language"),reply_markup=language_kb())

@router.callback_query(F.data.startswith("lang:"))
async def set_language(call: CallbackQuery, repo: Repository):
    lang=call.data.split(":",1)[1]
    if lang not in {"en","am"}: return await call.answer()
    await repo.save_user(call.from_user.id,lang,name=clean_single_line(call.from_user.full_name))
    await call.answer()
    await call.message.answer(tr(lang,"menu_title"),reply_markup=menu_kb(lang))

@router.message(Command("help"))
async def help_cmd(message: Message,repo: Repository):
    lang=await lang_for(message.from_user.id,repo); await message.answer(tr(lang,"help"),reply_markup=menu_kb(lang))

async def begin_device(message: Message, state: FSMContext, repo: Repository, service: str):
    lang=await lang_for(message.from_user.id,repo)
    if await repo.active_booking_count(message.from_user.id) >= 2:
        await message.answer(tr(lang,"active_booking_limit"),reply_markup=menu_kb(lang))
        return
    await repo.record_booking_started(message.from_user.id)
    await state.clear(); await state.update_data(service=service,request_id=str(uuid.uuid4()))
    await state.set_state(BookingFlow.device)
    hint=tr(lang,"service_check_hint" if service=="check_device" else "service_shop_hint")
    await say_step(message,lang,hint+"\n"+tr(lang,"choose_device"),options_kb(lang,[(d,d) for d in DEVICES]))

@router.message(F.text.in_(localized_labels("menu_check_device","check_device",aliases=("Check a device I found","ያገኘሁትን መሣሪያ ያስመርምሩ","መሣሪያ ማስመርመር"))))
async def start_check(message: Message,state: FSMContext,repo: Repository): await begin_device(message,state,repo,"check_device")
@router.message(F.text.in_(localized_labels("menu_shop_with_me","shop_with_me",aliases=("Help me shop","Shop with me","በግዢ እርዱኝ","አብረውኝ ይግዙ"))))
async def start_shop(message: Message,state: FSMContext,repo: Repository): await begin_device(message,state,repo,"shop_with_me")

@router.callback_query(F.data.startswith("pick:"),BookingFlow.device)
async def pick_device(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    device=call.data[5:]
    if device not in DEVICES: return await call.answer()
    await state.update_data(device_type=device); await state.set_state(BookingFlow.area)
    lang=await lang_for(call.from_user.id,repo)
    data=await state.get_data()
    if data.get("service")=="check_device":
        await state.set_state(BookingFlow.package)
        rows=[[InlineKeyboardButton(text=tr(lang,"plan_single"),callback_data="plan:single")],
              [InlineKeyboardButton(text=tr(lang,"plan_package"),callback_data="plan:package")],
              [InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]]
        await call.message.edit_text(tr(lang,"choose_plan"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)); await call.answer(); return
    await state.update_data(device_plan="single")
    await call.message.edit_text(tr(lang,"choose_area"),reply_markup=area_selection_kb(settings,lang)); await call.answer()

@router.callback_query(F.data.startswith("plan:"),BookingFlow.package)
async def pick_plan(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    plan=call.data[5:]
    if plan not in {"single","package"}: return await call.answer()
    await state.update_data(device_plan=plan); await state.set_state(BookingFlow.area)
    lang=await lang_for(call.from_user.id,repo)
    await call.message.edit_text(tr(lang,"choose_area"),reply_markup=area_selection_kb(settings,lang)); await call.answer()

@router.callback_query(F.data.startswith("area:"),BookingFlow.area)
async def pick_area(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    value=call.data[5:]; lang=await lang_for(call.from_user.id,repo)
    if value=="other":
        await state.set_state(BookingFlow.other_area)
        await call.message.edit_text(tr(lang,"type_area"),reply_markup=nav_kb(lang)); await call.answer(); return
    try: area=settings.areas[int(value)]
    except (ValueError,IndexError): return await call.answer()
    await state.update_data(area=area); await show_booking_dates(call.message,state,repo,settings,lang); await call.answer()

def schedule_args(settings: Settings):
    legacy={item.id:item.time.split("–",1)[0].split("-",1)[0].strip() for item in settings.legacy_time_slots}
    return dict(worker_count=settings.worker_count,durations=settings.service_durations,
                buffer_minutes=settings.travel_buffer_minutes,legacy_times=legacy)

def plan_for_data(data: dict) -> str:
    return data.get("device_plan","single") if data.get("service")=="check_device" else "single"

async def free_slots(repo: Repository, settings: Settings, user_id: int | None=None, service: str="check_device", device_plan: str="single", exclude_id: int | None=None):
    slots=settings.upcoming_slots()
    if not hasattr(settings,"worker_count"):
        free=await repo.free_slots([slot.id for slot in slots],settings.capacity_per_slot)
        return [slot for slot in slots if slot.id in free]
    now=datetime.now(ZoneInfo("Africa/Addis_Ababa"))+timedelta(hours=settings.reschedule_min_hours)
    slots=[slot for slot in slots if settings.slot_starts_at(slot)>=now]
    starts={slot.id:settings.slot_starts_at(slot) for slot in slots}
    free=await repo.free_slots([s.id for s in slots],settings.capacity_per_slot,slot_starts=starts,service=service,
        device_plan=device_plan,user_id=user_id,exclude_id=exclude_id,**schedule_args(settings))
    return [s for s in slots if s.id in free]

async def show_booking_dates(message: Message,state: FSMContext,repo: Repository,settings: Settings,lang: str,
                             page: int=0,edit: bool=False):
    data=await state.get_data() if hasattr(state,"get_data") else {}
    choices=await free_slots(repo,settings,getattr(getattr(state,"key",None),"user_id",None),data.get("service","check_device"),plan_for_data(data),data.get("reschedule_booking_id"))
    dates,page,has_more=date_page_slice(choices,page)
    if not dates:
        await state.clear()
        method=message.edit_text if edit else message.answer
        await method(tr(lang,"no_slots"),reply_markup=menu_kb(lang))
        return
    await state.update_data(date_page=page)
    await state.set_state(BookingFlow.date)
    rows=[[InlineKeyboardButton(text=date_button_label(day,lang),callback_data=f"date:{day}")] for day in dates]
    if has_more:
        rows.append([InlineKeyboardButton(text=tr(lang,"more_days"),callback_data=f"datepage:{page+1}")])
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    method=message.edit_text if edit else message.answer
    await method(tr(lang,"choose_date"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

async def show_times(message: Message,state: FSMContext,repo: Repository,settings: Settings,lang: str,date_value: str,edit: bool=False):
    data=await state.get_data()
    choices=await free_slots(repo,settings,getattr(getattr(state,"key",None),"user_id",None),data.get("service","check_device"),plan_for_data(data),data.get("reschedule_booking_id"))
    choices=[s for s in choices if s.date==date_value]
    if not choices:
        await state.update_data(selected_date=date_value)
        page=int((await state.get_data()).get("date_page",0))
        await show_booking_dates(message,state,repo,settings,lang,page,edit)
        return
    await state.update_data(selected_date=date_value)
    await state.set_state(BookingFlow.slot)
    rows=[]
    for index in range(0,len(choices),3):
        rows.append([InlineKeyboardButton(text=format_local_time(s.time,lang),callback_data=f"slot:{s.id}") for s in choices[index:index+3]])
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    method=message.edit_text if edit else message.answer
    await method(tr(lang,"choose_time",date=format_date(date_value,lang)),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data.startswith("datepage:"),BookingFlow.date)
async def booking_date_page(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    try: page=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    if page<0: return await call.answer()
    lang=await lang_for(call.from_user.id,repo)
    await show_booking_dates(call.message,state,repo,settings,lang,page,edit=True)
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
    await show_booking_dates(message,state,repo,settings,lang)

@router.callback_query(F.data.startswith("slot:"),BookingFlow.slot)
async def pick_slot(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    slot_id=call.data[5:]; slot=next((s for s in settings.upcoming_slots() if s.id==slot_id),None)
    data=await state.get_data()
    start=settings.slot_starts_at(slot) if slot else None
    free=await repo.free_slots([slot_id] if slot else [],settings.capacity_per_slot,slot_starts={slot_id:start} if slot else {},
        service=data.get("service","check_device"),device_plan=plan_for_data(data),user_id=call.from_user.id,**schedule_args(settings))
    if not slot or slot_id not in free:
        await call.answer(tr(await lang_for(call.from_user.id,repo),"slot_taken"),show_alert=True); return
    lang=await lang_for(call.from_user.id,repo)
    await state.update_data(slot_id=slot.id,slot_label=format_slot(slot,lang),slot_starts_at=settings.slot_starts_at(slot))
    saved_phone=await repo.latest_booking_phone(call.from_user.id)
    if saved_phone and normalize_phone(saved_phone):
        await state.update_data(phone=normalize_phone(saved_phone))
        await state.set_state(BookingFlow.summary)
        data=await state.get_data()
        kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"confirm"),callback_data="booking:confirm")],[InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]])
        await call.message.answer(booking_summary(lang,data,settings),reply_markup=kb)
        await call.answer()
        return
    await state.set_state(BookingFlow.phone)
    kb=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=tr(lang,"share_phone"),request_contact=True)],[KeyboardButton(text=tr(lang,"back")),KeyboardButton(text=tr(lang,"cancel"))]],resize_keyboard=True,one_time_keyboard=True)
    await call.message.answer(tr(lang,"ask_phone"),reply_markup=kb); await call.answer()

async def phone_step(message: Message,state: FSMContext,repo: Repository,settings: Settings,phone: str):
    lang=await lang_for(message.from_user.id,repo)
    normalized=normalize_phone(phone)
    if normalized is None:
        return await message.answer(tr(lang,"phone_invalid"))
    data=await state.get_data(); await state.update_data(phone=normalized); await state.set_state(BookingFlow.summary)
    data["phone"]=normalized
    text=booking_summary(lang,data,settings)
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"confirm"),callback_data="booking:confirm")],[InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]])
    await message.answer(text,reply_markup=kb)

@router.message(BookingFlow.phone,F.contact)
async def contact_phone(message: Message,state: FSMContext,repo: Repository,settings: Settings):
    if message.contact.user_id and message.contact.user_id != message.from_user.id:
        return await message.answer(tr(await lang_for(message.from_user.id,repo),"phone_invalid"))
    await phone_step(message,state,repo,settings,message.contact.phone_number)
@router.message(BookingFlow.phone,F.text)
async def typed_phone(message: Message,state: FSMContext,repo: Repository,settings: Settings):
    lang=await lang_for(message.from_user.id,repo)
    if message.text in {tr("en","back"),tr("am","back"),"Back","ተመለስ"}: return await back_from_text(message,state,repo,settings)
    if message.text in {tr("en","cancel"),tr("am","cancel"),"Cancel","ሰርዝ"}: return await cancel_flow(message,state,repo)
    await phone_step(message,state,repo,settings,message.text.strip())

@router.callback_query(F.data=="booking:confirm",BookingFlow.summary)
async def confirm_booking(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings,team_id: int | None):
    data=await state.get_data()
    plan=data.get("device_plan","single")
    price=settings.prices[f"check_device_{plan}"] if data["service"]=="check_device" else settings.prices["shop_with_me"]
    deposit_key=plan if data["service"]=="check_device" else "shop_with_me"
    data.update(user_id=call.from_user.id,price=price,deposit_amount=settings.deposit_amounts[deposit_key])
    result=await repo.create_booking(data,settings.capacity_per_slot,active_limit=2,deposit_amount=data["deposit_amount"],deposit_hold_minutes=settings.deposit_hold_minutes,
        **schedule_args(settings),minimum_notice_hours=settings.reschedule_min_hours)
    lang=await lang_for(call.from_user.id,repo); await state.clear()
    if result == "active_limit":
        await call.message.answer(tr(lang,"active_booking_limit"),reply_markup=menu_kb(lang)); await call.answer(); return
    if result == "same_client_slot":
        await call.message.answer(tr(lang,"same_slot_booking"),reply_markup=menu_kb(lang)); await call.answer(); return
    if result is None or result == "slot_taken":
        await call.message.answer(tr(lang,"slot_taken"),reply_markup=menu_kb(lang)); await call.answer(); return
    booking_id,created=result
    if not created:
        existing=await repo.get_booking(booking_id)
        if existing and existing["status"]=="awaiting_deposit":
            await call.message.answer(tr(lang,"deposit_choose_method",amount=existing["deposit_required"]),reply_markup=deposit_methods_kb(lang,booking_id))
        else: await call.message.answer(tr(lang,"booking_already_confirmed"),reply_markup=menu_kb(lang))
        await call.answer(); return
    await state.clear()
    await call.message.answer(tr(lang,"deposit_choose_method",amount=data["deposit_amount"]),reply_markup=deposit_methods_kb(lang,booking_id))
    await call.answer()

@router.callback_query(F.data.startswith("depositmethod:"))
async def choose_deposit_method(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    try: _prefix,bid_s,method=call.data.split(":"); bid=int(bid_s)
    except ValueError: return await call.answer()
    if method not in {"telebirr","bank"}: return await call.answer()
    amount=await repo.deposit_waiting(bid,call.from_user.id)
    lang=await lang_for(call.from_user.id,repo)
    if amount is None: return await call.answer(tr(lang,"deposit_no_longer_open"),show_alert=True)
    account=payment_account_text(lang,method,settings)
    await state.update_data(booking_id=bid,method=method)
    await state.set_state(DepositFlow.submission)
    await call.message.answer(tr(lang,"deposit_instructions",amount=amount,method=tr(lang,"payment_method_"+method),account=account))
    await call.message.answer(tr(lang,"deposit_screenshot_prompt"))
    await call.answer()

def deposit_submission_from_message(message: Message) -> tuple[str | None,str | None]:
    if message.photo:
        return None,message.photo[-1].file_id
    if message.document and (message.document.mime_type or "").lower().startswith("image/"):
        return None,message.document.file_id
    if message.text:
        reference=clean_single_line(message.text,129).strip()
        return (reference,None) if reference else (None,None)
    return None,None

async def save_deposit_submission(message: Message,state: FSMContext,repo: Repository,settings: Settings,
                                  team_id: int | None,reference: str | None,proof_file_id: str | None):
    if message.chat.type!="private": return
    data=await state.get_data()
    lang=await lang_for(message.from_user.id,repo)
    if reference and len(reference)>128:
        return await message.answer(tr(lang,"invalid_payment_reference"))
    result=await repo.submit_deposit(data["booking_id"],message.from_user.id,data["method"],reference,
                                     proof_file_id,settings.deposit_max_attempts)
    if isinstance(result,str):
        if result=="reference_used": return await message.answer(tr(lang,"deposit_reference_used"))
        if result=="attempt_limit": return await message.answer(tr(lang,"deposit_attempt_limit"))
        if result=="reference_invalid": return await message.answer(tr(lang,"invalid_payment_reference"))
        await state.clear()
        return await message.answer(tr(lang,"deposit_no_longer_open"),reply_markup=menu_kb(lang))
    await state.clear()
    if team_id is None:
        return await message.answer(tr(lang,"deposit_sent_no_team"),reply_markup=menu_kb(lang))
    booking=await repo.get_booking(data["booking_id"])
    reference_line=tr("en","deposit_client_reference_line",reference=reference)+"\n" if reference else ""
    team_text=tr("en","deposit_verification_prompt",booking_id=booking["id"],name=clean_single_line(booking["display_name"] or "Client"),user_id=booking["user_id"],phone=clean_single_line(booking.get("phone") or "-",32),amount=booking["deposit_required"],method=tr("en","payment_method_"+data["method"]),reference_line=reference_line,service=tr("en",booking["service"]),slot=format_booking_slot(booking,"en",settings))
    try:
        if proof_file_id:
            await message.bot.copy_message(chat_id=team_id,from_chat_id=message.chat.id,message_id=message.message_id,
                                           caption=team_text,reply_markup=deposit_verification_kb(result))
        else:
            await message.bot.send_message(team_id,team_text,reply_markup=deposit_verification_kb(result))
    except TelegramAPIError:
        return await message.answer(tr(lang,"deposit_sent_no_team"),reply_markup=menu_kb(lang))
    await message.answer(tr(lang,"deposit_proof_sent"),reply_markup=menu_kb(lang))

@router.message(DepositFlow.submission,F.text)
async def submit_deposit_text(message: Message,state: FSMContext,repo: Repository,settings: Settings,team_id: int | None):
    reference,proof_file_id=deposit_submission_from_message(message)
    await save_deposit_submission(message,state,repo,settings,team_id,reference,proof_file_id)

@router.message(DepositFlow.submission,F.photo)
async def submit_deposit_photo(message: Message,state: FSMContext,repo: Repository,settings: Settings,team_id: int | None):
    reference,proof_file_id=deposit_submission_from_message(message)
    await save_deposit_submission(message,state,repo,settings,team_id,reference,proof_file_id)

@router.message(DepositFlow.submission,F.document)
async def submit_deposit_image_file(message: Message,state: FSMContext,repo: Repository,settings: Settings,team_id: int | None):
    reference,proof_file_id=deposit_submission_from_message(message)
    if proof_file_id is None:
        return await message.answer(tr(await lang_for(message.from_user.id,repo),"deposit_screenshot_prompt"))
    await save_deposit_submission(message,state,repo,settings,team_id,reference,proof_file_id)

@router.message(DepositFlow.submission)
async def deposit_needs_screenshot(message: Message,repo: Repository):
    await message.answer(tr(await lang_for(message.from_user.id,repo),"deposit_screenshot_prompt"))

@router.callback_query(F.data.startswith("depositresume:"))
async def resume_deposit(call: CallbackQuery,repo: Repository):
    try: bid=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    amount=await repo.deposit_waiting(bid,call.from_user.id)
    lang=await lang_for(call.from_user.id,repo)
    if amount is None: return await call.answer(tr(lang,"deposit_no_longer_open"),show_alert=True)
    await call.message.answer(tr(lang,"deposit_choose_method",amount=amount),reply_markup=deposit_methods_kb(lang,bid)); await call.answer()

@router.callback_query(F.data.startswith("deposit:"))
async def verify_or_reject_deposit(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings,team_id: int | None,worker_ids: set[int]):
    if not call.message or not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids): return await call.answer()
    try: _prefix,payment_s,decision=call.data.split(":"); payment_id=int(payment_s)
    except ValueError: return await call.answer()
    if decision not in {"verify","reject"}: return await call.answer()
    if decision=="verify":
        payment=await repo.pending_deposit(payment_id)
        if not payment: return await call.answer(tr("en","deposit_already_decided"),show_alert=True)
        lang=await lang_for(call.from_user.id,repo)
        await state.update_data(deposit_payment_id=payment_id,deposit_team_chat_id=call.message.chat.id,
                                deposit_team_message_id=call.message.message_id)
        await state.set_state(TeamDeposit.reference)
        await call.message.answer(tr(lang,"deposit_enter_account_reference",booking_id=payment["booking_id"],amount=payment["amount"]))
        await call.answer()
        return
    result=await repo.decide_deposit(payment_id,call.from_user.id,False,settings.deposit_hold_minutes)
    if isinstance(result,str): return await call.answer(tr("en","deposit_already_decided"),show_alert=True)
    user_id,booking_id=result
    lang=await lang_for(user_id,repo)
    await call.message.edit_reply_markup(reply_markup=None)
    await call.bot.send_message(user_id,tr(lang,"deposit_rejected",hold_minutes=settings.deposit_hold_minutes),reply_markup=deposit_methods_kb(lang,booking_id))
    await call.answer(tr("en","deposit_rejected_team"))

@router.message(TeamDeposit.reference,F.text)
async def verify_deposit_with_reference(message: Message,state: FSMContext,repo: Repository,settings: Settings,
                                        team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(message.chat.id,team_id,message.from_user.id,worker_ids): return
    data=await state.get_data()
    if message.chat.id!=data.get("deposit_team_chat_id"): return
    reference=clean_single_line(message.text or "",129).strip()
    lang=await lang_for(message.from_user.id,repo)
    if not reference or len(reference)>128:
        return await message.answer(tr(lang,"invalid_payment_reference"))
    result=await repo.decide_deposit(data["deposit_payment_id"],message.from_user.id,True,
                                     settings.deposit_hold_minutes,reference)
    if result=="reference_used":
        return await message.answer(tr(lang,"payment_reference_used"))
    if isinstance(result,str):
        await state.clear()
        return await message.answer(tr(lang,"deposit_already_decided"))
    user_id,booking_id=result
    await state.clear()
    try:
        await message.bot.edit_message_reply_markup(chat_id=data["deposit_team_chat_id"],
            message_id=data["deposit_team_message_id"],
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr("en","take_it"),callback_data=f"claim:{booking_id}")]]))
    except TelegramAPIError:
        pass
    client_lang=await lang_for(user_id,repo)
    await message.bot.send_message(user_id,tr(client_lang,"deposit_verified",booking_id=booking_id))
    await message.answer(tr(lang,"deposit_verified_team"))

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
    elif current==BookingFlow.package.state:
        await state.set_state(BookingFlow.device)
        await call.message.edit_text(tr(lang,"choose_device"),reply_markup=options_kb(lang,[(d,d) for d in DEVICES]))
    elif current==BookingFlow.area.state and data.get("service")=="check_device":
        await state.set_state(BookingFlow.package)
        rows=[[InlineKeyboardButton(text=tr(lang,"plan_single"),callback_data="plan:single")],
              [InlineKeyboardButton(text=tr(lang,"plan_package"),callback_data="plan:package")],
              [InlineKeyboardButton(text=tr(lang,"back"),callback_data="flow:back"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]]
        await call.message.edit_text(tr(lang,"choose_plan"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif current==BookingFlow.area.state:
        await state.set_state(BookingFlow.device)
        hint=tr(lang,"service_check_hint" if data.get("service")=="check_device" else "service_shop_hint")
        await call.message.edit_text(hint+"\n"+tr(lang,"choose_device"),reply_markup=options_kb(lang,[(d,d) for d in DEVICES]))
    elif current==BookingFlow.other_area.state:
        await state.set_state(BookingFlow.area)
        await call.message.edit_text(tr(lang,"choose_area"),reply_markup=area_selection_kb(settings,lang))
    elif current==BookingFlow.date.state:
        page=int(data.get("date_page",0))
        if page>0:
            await show_booking_dates(call.message,state,repo,settings,lang,page-1,edit=True)
        else:
            await state.set_state(BookingFlow.area)
            await call.message.edit_text(tr(lang,"choose_area"),reply_markup=area_selection_kb(settings,lang))
    elif current==BookingFlow.slot.state:
        await show_booking_dates(call.message,state,repo,settings,lang,int(data.get("date_page",0)),edit=True)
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

async def reschedule_open_slots(repo: Repository,settings: Settings,state: FSMContext):
    data=await state.get_data()
    return [slot for slot in await free_slots(repo,settings,getattr(getattr(state,"key",None),"user_id",None),data.get("service","check_device"),data.get("device_plan","single"),data.get("reschedule_booking_id")) if slot.id!=data["old_slot_id"]]

async def show_reschedule_dates(message: Message,state: FSMContext,repo: Repository,settings: Settings,lang: str,
                                page: int=0,edit: bool=False):
    slots=await reschedule_open_slots(repo,settings,state)
    dates,page,has_more=date_page_slice(slots,page)
    if not dates:
        method=message.edit_text if edit else message.answer
        return await method(tr(lang,"no_slots"),reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")]]))
    await state.update_data(reschedule_date_page=page); await state.set_state(RescheduleFlow.date)
    rows=[[InlineKeyboardButton(text=date_button_label(day,lang),callback_data=f"rsdate:{day}")] for day in dates]
    if has_more:
        rows.append([InlineKeyboardButton(text=tr(lang,"more_days"),callback_data=f"rsdatepage:{page+1}")])
    back_target="previous" if page>0 else "booking"
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data=f"rsback:{back_target}"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    method=message.edit_text if edit else message.answer
    await method(tr(lang,"reschedule_choose_date"),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

async def show_reschedule_times(message: Message,state: FSMContext,repo: Repository,settings: Settings,lang: str,date_value: str,edit: bool=True):
    slots=[slot for slot in await reschedule_open_slots(repo,settings,state) if slot.date==date_value]
    if not slots:
        await show_reschedule_dates(message,state,repo,settings,lang,int((await state.get_data()).get("reschedule_date_page",0)),edit); return
    await state.update_data(reschedule_date=date_value); await state.set_state(RescheduleFlow.slot)
    rows=[]
    for index in range(0,len(slots),3):
        rows.append([InlineKeyboardButton(text=format_local_time(slot.time,lang),callback_data=f"rsslot:{slot.id}") for slot in slots[index:index+3]])
    rows.append([InlineKeyboardButton(text=tr(lang,"back"),callback_data="rsback:date"),InlineKeyboardButton(text=tr(lang,"cancel"),callback_data="flow:cancel")])
    method=message.edit_text if edit else message.answer
    await method(tr(lang,"reschedule_choose_time",date=format_date(date_value,lang)),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data.startswith("reschedule:"))
async def begin_reschedule(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    try: bid=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    row=await repo.get_booking(bid); lang=await lang_for(call.from_user.id,repo)
    if not row or row["user_id"]!=call.from_user.id:
        return await call.answer(tr(lang,"reschedule_not_allowed"),show_alert=True)
    old_start=row["slot_starts_at"] or slot_start_from_id(row["slot_id"],settings)
    if not old_start or not await repo.can_reschedule(bid,call.from_user.id,old_start,settings.reschedule_min_hours):
        return await call.answer(tr(lang,"reschedule_not_allowed"),show_alert=True)
    await state.clear(); await state.update_data(reschedule_booking_id=bid,old_slot_id=row["slot_id"],old_start=old_start.isoformat(),service=row["service"],device_plan=row["device_plan"])
    await show_reschedule_dates(call.message,state,repo,settings,lang); await call.answer()

@router.callback_query(F.data.startswith("rsdatepage:"),RescheduleFlow.date)
async def reschedule_date_page(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    try: page=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    if page<0: return await call.answer()
    await show_reschedule_dates(call.message,state,repo,settings,await lang_for(call.from_user.id,repo),page,edit=True)
    await call.answer()

@router.callback_query(F.data.startswith("rsdate:"),RescheduleFlow.date)
async def reschedule_date(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    day=call.data.split(":",1)[1]
    try: date.fromisoformat(day)
    except ValueError: return await call.answer()
    await show_reschedule_times(call.message,state,repo,settings,await lang_for(call.from_user.id,repo),day); await call.answer()

@router.callback_query(F.data.startswith("rsback:"))
async def reschedule_back(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings):
    target=call.data.split(":",1)[1]; lang=await lang_for(call.from_user.id,repo); data=await state.get_data()
    current=await state.get_state()
    if target=="booking" and current==RescheduleFlow.date.state:
        await state.clear(); await call.message.answer(tr(lang,"reschedule_cancelled")); await call.answer(); return
    if current not in {RescheduleFlow.date.state,RescheduleFlow.slot.state}: return await call.answer()
    page=int(data.get("reschedule_date_page",0))
    if current==RescheduleFlow.slot.state:
        await show_reschedule_dates(call.message,state,repo,settings,lang,page,edit=True)
    elif target=="previous":
        await show_reschedule_dates(call.message,state,repo,settings,lang,max(0,page-1),edit=True)
    await call.answer()

@router.callback_query(F.data.startswith("rsslot:"),RescheduleFlow.slot)
async def reschedule_slot(call: CallbackQuery,state: FSMContext,repo: Repository,settings: Settings,team_id: int | None):
    slot_id=call.data[7:]; slot=next((item for item in settings.upcoming_slots() if item.id==slot_id),None)
    if not slot: return await call.answer()
    data=await state.get_data(); lang=await lang_for(call.from_user.id,repo)
    old_start=datetime.fromisoformat(data["old_start"])
    result=await repo.reschedule_booking(data["reschedule_booking_id"],call.from_user.id,data["old_slot_id"],old_start,
        slot.id,format_slot(slot,lang),settings.slot_starts_at(slot),settings.capacity_per_slot,settings.reschedule_min_hours,
        worker_count=settings.worker_count,durations=settings.service_durations,buffer_minutes=settings.travel_buffer_minutes,
        legacy_times=schedule_args(settings)["legacy_times"],minimum_notice_hours=settings.reschedule_min_hours)
    if result!="moved":
        text=tr(lang,"reschedule_too_late",hours=settings.reschedule_min_hours) if result=="too_late" else tr(lang,"reschedule_"+result)
        return await call.answer(text,show_alert=True)
    await state.clear()
    await call.message.answer(tr(lang,"reschedule_success",slot=format_slot(slot,lang)),reply_markup=menu_kb(lang))
    booking=await repo.get_booking(data["reschedule_booking_id"])
    if team_id is not None:
        try: await send_team_claim(call.bot,team_id,booking,settings)
        except TelegramAPIError: await call.message.answer(tr(lang,"reschedule_team_failed"))
    else: await call.message.answer(tr(lang,"reschedule_team_failed"))
    await call.answer()

@router.callback_query(F.data.startswith("claim:"))
async def claim_booking(call: CallbackQuery,repo: Repository,team_id: int | None,worker_ids: set[int],
                        worker_phones: dict[int,str] | None = None,settings: Settings | None = None):
    if not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids): return await call.answer()
    booking_id=int(call.data.split(":")[1]); name=clean_single_line(call.from_user.full_name)
    claim_kwargs=schedule_args(settings) if settings is not None else {}
    if settings is not None: claim_kwargs.update(worker_count=settings.worker_count,durations=settings.service_durations)
    claim_result=await repo.claim(booking_id,call.from_user.id,name,**claim_kwargs)
    if claim_result!="claimed":
        lang=await lang_for(call.from_user.id,repo)
        message_key="worker_slot_conflict" if claim_result=="worker_conflict" else "already_claimed"
        await call.answer(tr(lang,message_key),show_alert=True); return
    row=await repo.get_booking(booking_id); lang=await lang_for(row["user_id"],repo)
    phone=(worker_phones or {}).get(call.from_user.id)
    notice,contact_kb=assigned_client_notice(lang,name,call.from_user.id,call.from_user.username,phone)
    try:
        await call.bot.send_photo(chat_id=row["user_id"],photo=FSInputFile(WORKER_BADGE_PATH),caption=notice,reply_markup=contact_kb)
    except TelegramAPIError:
        await call.bot.send_message(row["user_id"],notice,reply_markup=contact_kb)
    await call.message.edit_reply_markup(reply_markup=assigned_actions_kb(booking_id)); await call.answer(tr("en","claimed",id=booking_id,name=name))

@router.callback_query(F.data.startswith("status:"))
async def set_status(call: CallbackQuery,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids):return await call.answer()
    _,bid_s,status=call.data.split(":"); bid=int(bid_s)
    if not await repo.update_status(bid,call.from_user.id,status):
        due=await repo.balance_due_for_worker(bid,call.from_user.id) if status=="done" else None
        return await call.answer(tr("en","balance_required" if due is not None and due>0 else "only_assigned"),show_alert=True)
    row=await repo.get_booking(bid); lang=await lang_for(row["user_id"],repo)
    status_kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"report"),callback_data=f"report:booking:{bid}")]]) if status in {"cancelled","no_show"} else None
    client_text=tr(lang,"status_updated",id=bid,status=tr(lang,"status_"+status))
    if status=="no_show": client_text=tr(lang,"no_show_deposit_kept",id=bid)
    refund=await repo.refund_amount_due(bid) if status=="cancelled" else 0
    if refund: client_text=tr(lang,"team_cancelled_refund",id=bid,amount=refund)
    await call.bot.send_message(row["user_id"],client_text,reply_markup=status_kb)
    if status=="done":
        kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"⭐ {n}",callback_data=f"rating:{bid}:{n}") for n in range(1,6)]])
        await call.bot.send_message(row["user_id"],tr(lang,"rating_prompt"),reply_markup=kb)
    team_kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr("en","mark_refunded",amount=refund),callback_data=f"refund:{bid}")]]) if status=="cancelled" and refund else None
    await call.message.edit_reply_markup(reply_markup=team_kb); await call.answer()

@router.callback_query(F.data.startswith("refund:"))
async def mark_booking_refunded(call: CallbackQuery,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not call.message or not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids): return await call.answer()
    try: booking_id=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    amount=await repo.mark_refunded(booking_id,call.from_user.id)
    if not amount: return await call.answer(tr("en","refund_not_due"),show_alert=True)
    row=await repo.get_booking(booking_id); lang=await lang_for(row["user_id"],repo)
    await call.bot.send_message(row["user_id"],tr(lang,"refund_marked",amount=amount))
    await call.message.edit_reply_markup(reply_markup=None); await call.answer(tr("en","refund_saved"))

async def send_payment_receipt(bot,repo: Repository,user_id: int,payment_id: int,amount: int,method: str,reference: str | None):
    lang=await lang_for(user_id,repo)
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"report"),callback_data=f"report:payment:{payment_id}")]])
    await bot.send_message(user_id,tr(lang,"payment_receipt",amount=amount,method=tr(lang,"payment_method_"+method),reference=reference or tr(lang,"no_reference")),reply_markup=kb)

@router.callback_query(F.data.startswith("paybal:"))
async def pay_balance_start(call: CallbackQuery,state: FSMContext,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not call.message or not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids): return await call.answer()
    try: bid=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    due=await repo.balance_due_for_worker(bid,call.from_user.id)
    if due is None: return await call.answer(tr("en","only_assigned"),show_alert=True)
    if due==0: return await call.answer(tr("en","already_paid"),show_alert=True)
    rows=[[InlineKeyboardButton(text=tr("en","payment_method_telebirr"),callback_data=f"paymethod:{bid}:telebirr"),InlineKeyboardButton(text=tr("en","payment_method_bank"),callback_data=f"paymethod:{bid}:bank")],
          [InlineKeyboardButton(text=tr("en","payment_method_cash"),callback_data=f"paymethod:{bid}:cash")]]
    await state.clear()
    await call.message.answer(tr("en","choose_payment_method",amount=due),reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)); await call.answer()

@router.callback_query(F.data.startswith("paymethod:"))
async def pay_balance_method(call: CallbackQuery,state: FSMContext,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not call.message or not is_team_worker(call.message.chat.id,team_id,call.from_user.id,worker_ids): return await call.answer()
    try: _prefix,bid_s,method=call.data.split(":"); bid=int(bid_s)
    except ValueError: return await call.answer()
    if method not in {"telebirr","bank","cash"}: return await call.answer()
    due=await repo.balance_due_for_worker(bid,call.from_user.id)
    if due is None: return await call.answer(tr("en","only_assigned"),show_alert=True)
    if due==0: return await call.answer(tr("en","already_paid"),show_alert=True)
    if method=="cash":
        result=await repo.record_balance_payment(bid,call.from_user.id,method,None)
        if isinstance(result,tuple):
            payment_id,amount=result; row=await repo.get_booking(bid)
            await send_payment_receipt(call.bot,repo,row["user_id"],payment_id,amount,method,None)
            await call.message.answer(tr("en","payment_saved",amount=amount))
        else: await call.answer(tr("en","payment_"+result),show_alert=True); return
        await state.clear(); await call.answer(); return
    await state.update_data(booking_id=bid,method=method)
    await state.set_state(TeamPayment.reference)
    await call.message.answer(tr("en","enter_payment_reference",amount=due,method=tr("en","payment_method_"+method)))
    await call.answer()

@router.message(TeamPayment.reference,F.text)
async def save_balance_reference(message: Message,state: FSMContext,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(message.chat.id,team_id,message.from_user.id,worker_ids): return
    reference=(message.text or "").strip()
    if not reference or len(reference)>128:
        return await message.answer(tr("en","invalid_payment_reference"))
    data=await state.get_data()
    result=await repo.record_balance_payment(data["booking_id"],message.from_user.id,data["method"],reference)
    await state.clear()
    if not isinstance(result,tuple): return await message.answer(tr("en","payment_"+result))
    payment_id,amount=result; booking=await repo.get_booking(data["booking_id"])
    await send_payment_receipt(message.bot,repo,booking["user_id"],payment_id,amount,data["method"],reference)
    await message.answer(tr("en","payment_saved",amount=amount))

@router.callback_query(F.data.startswith("report:"))
async def report_payment_or_booking(call: CallbackQuery,repo: Repository,team_id: int | None):
    if team_id is None: return await call.answer(tr(await lang_for(call.from_user.id,repo),"report_unavailable"),show_alert=True)
    try: _prefix,kind,id_text=call.data.split(":"); item_id=int(id_text)
    except ValueError: return await call.answer()
    if kind=="payment":
        item=await repo.payment_for_client(item_id,call.from_user.id)
        booking_id=item["booking_id"] if item else None
    elif kind=="booking":
        item=await repo.get_booking(item_id)
        booking_id=item_id if item and item["user_id"]==call.from_user.id else None
    else: booking_id=None
    if booking_id is None: return await call.answer(tr(await lang_for(call.from_user.id,repo),"report_not_allowed"),show_alert=True)
    await call.bot.send_message(team_id,tr("en","client_report_alert",booking_id=booking_id,user_id=call.from_user.id))
    await call.answer(tr(await lang_for(call.from_user.id,repo),"report_sent"))

@router.message(Command("payments"))
async def payments_command(message: Message,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(message.chat.id,team_id,message.from_user.id,worker_ids): return
    rows=await repo.payment_totals()
    if not rows: return await message.answer(tr("en","payments_empty"))
    lines=[tr("en","payments_heading")]
    for row in rows:
        lines.append(tr("en","payments_total",worker_id=row["worker_id"],method=tr("en","payment_method_"+row["method"]),kind=tr("en","payment_type_"+row["payment_type"]),count=row["count"],amount=row["amount"]))
    await message.answer("\n".join(lines))

@router.message(Command("stats"))
async def stats_command(message: Message,repo: Repository,team_id: int | None,worker_ids: set[int]):
    if not is_team_worker(message.chat.id,team_id,message.from_user.id,worker_ids): return
    stats=await repo.stats()
    await message.answer(tr("en","team_stats",**stats))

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

@router.message(F.text.in_(localized_labels("ask_us")))
async def ask_start(message: Message,state: FSMContext,repo: Repository):
    await repo.save_user(message.from_user.id,name=clean_single_line(message.from_user.full_name))
    lang=await lang_for(message.from_user.id,repo); await state.set_state(QuestionFlow.question)
    await message.answer(tr(lang,"question_prompt"),reply_markup=nav_kb(lang))
@router.message(QuestionFlow.question,F.text)
async def forward_question(message: Message,state: FSMContext,repo: Repository,team_id: int | None):
    lang=await lang_for(message.from_user.id,repo)
    if message.text in {tr("en","cancel"),tr("am","cancel"),"Cancel","ሰርዝ"}: return await cancel_flow(message,state,repo)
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

@router.message(F.text.in_(localized_labels("my_booking")))
async def my_booking(message: Message,repo: Repository,settings: Settings):
    lang=await lang_for(message.from_user.id,repo); rows=await repo.user_bookings(message.from_user.id)
    if not rows:return await message.answer(tr(lang,"booking_none"))
    parts=[]; buttons=[]
    for row in rows:
        option_line=tr(lang,"booking_option_line",option=tr(lang,f"plan_{row['device_plan']}"))+"\n" if row["service"]=="check_device" else ""
        refund_line=tr(lang,"refund_due_line",amount=await repo.refund_amount_due(row["id"]))+"\n" if row["status"]=="cancelled" and await repo.refund_amount_due(row["id"]) else ""
        active_marker="🟢 " if row["status"] in {"awaiting_deposit","awaiting_verification","pending","assigned"} else ""
        parts.append(tr(lang,"booking_status",active_marker=active_marker,id=row["id"],status=tr(lang,"status_"+row["status"]),service=tr(lang,row["service"]),device=tr(lang,row["device_type"]),option_line=option_line,refund_line=refund_line,area=area_label(row["area"],lang),slot=format_booking_slot(row,lang,settings),price=row["price"]))
        if row["status"] in ("awaiting_deposit","awaiting_verification","pending","assigned"):
            buttons.append([InlineKeyboardButton(text=tr(lang,"cancel_booking")+f" #{row['id']}",callback_data=f"mycancel:{row['id']}")])
        if row["status"]=="awaiting_deposit":
            buttons.append([InlineKeyboardButton(text=tr(lang,"send_deposit_reference"),callback_data=f"depositresume:{row['id']}")])
        if row["status"] in {"pending","assigned"} and not row["rescheduled"]:
            old_start=row["slot_starts_at"] or slot_start_from_id(row["slot_id"],settings)
            if old_start and await repo.can_reschedule(row["id"],message.from_user.id,old_start,settings.reschedule_min_hours):
                buttons.append([InlineKeyboardButton(text=tr(lang,"reschedule_button")+f" #{row['id']}",callback_data=f"reschedule:{row['id']}")])
    text=tr(lang,"booking_list_heading")+"\n\n"+"\n\n".join(parts)
    keyboard=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    await message.answer(text,reply_markup=keyboard)
@router.callback_query(F.data.startswith("mycancel:"))
async def my_cancel(call: CallbackQuery,repo: Repository):
    bid=int(call.data.split(":")[1]); row=await repo.get_booking(bid); lang=await lang_for(call.from_user.id,repo)
    if not row or row["user_id"]!=call.from_user.id or row["status"] not in {"awaiting_deposit","awaiting_verification","pending","assigned"}:
        return await call.answer(tr(lang,"booking_none"),show_alert=True)
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=tr(lang,"confirm_cancel_booking"),callback_data=f"mycancelconfirm:{bid}")],[InlineKeyboardButton(text=tr(lang,"keep_booking"),callback_data="mycancelkeep")]])
    await call.message.answer(tr(lang,"client_cancel_terms"),reply_markup=kb); await call.answer()

@router.callback_query(F.data.startswith("mycancelconfirm:"))
async def my_cancel_confirm(call: CallbackQuery,repo: Repository):
    try: bid=int(call.data.split(":",1)[1])
    except ValueError: return await call.answer()
    ok=await repo.cancel_booking(bid,call.from_user.id); lang=await lang_for(call.from_user.id,repo)
    await call.message.answer(tr(lang,"booking_cancelled_deposit_kept" if ok else "booking_none")); await call.answer()

@router.callback_query(F.data=="mycancelkeep")
async def my_cancel_keep(call: CallbackQuery,repo: Repository):
    await call.message.answer(tr(await lang_for(call.from_user.id,repo),"booking_kept")); await call.answer()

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
    lang=await lang_for(message.from_user.id,repo)
    if await state.get_state() is not None:
        return await message.answer(tr(lang,"invalid"))
    await state.clear()
    await message.answer(tr(lang,"flow_expired"),reply_markup=menu_kb(lang))
