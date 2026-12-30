import asyncio
import os
from pathlib import Path

from aiogram import Bot, Dispatcher
from dotenv import load_dotenv

from .config import Settings
from .db import Repository
from .handlers import router
from .health import start_health_server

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
    dp=Dispatcher()
    dp.include_router(router)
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
        await dp.start_polling(bot,repo=repo,settings=settings,team_id=team_id,worker_ids=worker_ids)
    finally:
        if health_server is not None:
            health_server.close()
            await health_server.wait_closed()
        await bot.session.close()
        await repo.close()

if __name__ == "__main__": asyncio.run(main())
