import asyncio
import logging
import os
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand
from dotenv import load_dotenv

from .config import Settings, parse_worker_phones
from .db import Repository
from .handlers import router
from .health import start_health_server
from .i18n import tr
from .middleware import UserActivityMiddleware
from .reminders import reminder_loop

async def expire_deposit_holds(bot: Bot, repo: Repository) -> None:
    while True:
        try:
            expired=await repo.expire_unpaid_bookings()
        except Exception:
            await asyncio.sleep(30)
            continue
        for booking in expired:
            try:
                await bot.send_message(booking["user_id"],tr(await repo.language(booking["user_id"]),"deposit_expired"))
            except TelegramAPIError:
                continue
        await asyncio.sleep(30)

async def main() -> None:
    load_dotenv()
    token=os.environ.get("BOT_TOKEN")
    database_url=os.environ.get("DATABASE_URL")
    group_id_value = os.environ.get("GROUP_ID") if "GROUP_ID" in os.environ else os.environ.get("TEAM_GROUP_ID")
    team_id = group_id_value or None
    worker_ids_raw=os.environ.get("WORKER_IDS","").strip()
    try:
        worker_ids={int(value.strip()) for value in worker_ids_raw.split(",") if value.strip()}
    except ValueError as exc:
        raise RuntimeError("WORKER_IDS must be comma-separated numeric Telegram user IDs") from exc
    if any(user_id <= 0 for user_id in worker_ids):
        raise RuntimeError("WORKER_IDS must contain positive Telegram user IDs")
    try:
        worker_phones=parse_worker_phones(os.environ.get("WORKER_PHONES", ""))
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    if not set(worker_phones).issubset(worker_ids):
        raise RuntimeError("WORKER_PHONES IDs must also be listed in WORKER_IDS")
    if not token or not database_url:
        raise RuntimeError("Set BOT_TOKEN and DATABASE_URL in .env")
    if team_id:
        try:
            team_id=int(team_id)
        except ValueError as exc:
            raise RuntimeError("GROUP_ID must be a numeric Telegram group ID") from exc
        if team_id >= 0:
            raise RuntimeError("GROUP_ID must be a negative group ID; run /chatid inside the team group")
    settings=Settings.load(Path(__file__).parent.parent / "config.json")
    repo=await Repository.connect(database_url)
    bot=Bot(token)
    try:
        await bot.set_my_commands([BotCommand(command="start", description="Start using TechGuard Addis")])
    except TelegramAPIError:
        logging.exception("Could not register Telegram bot commands")
    dp=Dispatcher()
    dp.update.outer_middleware(UserActivityMiddleware())
    dp.include_router(router)
    expiry_task=asyncio.create_task(expire_deposit_holds(bot,repo))
    reminders_task=asyncio.create_task(reminder_loop(bot,repo,settings,team_id))
    health_server=None
    health_enabled=os.environ.get("HEALTH_SERVER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    try:
        if health_enabled:
            raw_port=os.environ.get("PORT")
            if raw_port is None:
                raise RuntimeError("PORT must be set when HEALTH_SERVER_ENABLED is enabled")
            try:
                port=int(raw_port)
            except ValueError as exc:
                raise RuntimeError("PORT must be an integer between 1 and 65535") from exc
            if not 1 <= port <= 65535:
                raise RuntimeError("PORT must be an integer between 1 and 65535")
            health_server=await start_health_server(port)
        await dp.start_polling(bot,repo=repo,settings=settings,team_id=team_id,worker_ids=worker_ids,
                               worker_phones=worker_phones)
    finally:
        if health_server is not None:
            health_server.close()
            await health_server.wait_closed()
        expiry_task.cancel()
        reminders_task.cancel()
        await asyncio.gather(expiry_task,reminders_task,return_exceptions=True)
        await bot.session.close()
        await repo.close()

if __name__ == "__main__": asyncio.run(main())
