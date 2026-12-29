import asyncio
import os
from pathlib import Path

from aiogram import Bot, Dispatcher
from dotenv import load_dotenv

from .config import Settings
from .db import Repository
from .handlers import router

async def main() -> None:
    load_dotenv()
    token=os.environ.get("BOT_TOKEN")
    database_url=os.environ.get("DATABASE_URL")
    group_id_value = os.environ.get("GROUP_ID") if "GROUP_ID" in os.environ else os.environ.get("TEAM_GROUP_ID")
    team_id = group_id_value or None
    if not token or not database_url:
        raise RuntimeError("Set BOT_TOKEN and DATABASE_URL in .env")
    settings=Settings.load(Path(__file__).parent.parent / "config.json")
    repo=await Repository.connect(database_url)
    bot=Bot(token)
    dp=Dispatcher()
    dp.include_router(router)
    try:
        await dp.start_polling(bot,repo=repo,settings=settings,team_id=int(team_id) if team_id else None)
    finally:
        await bot.session.close()
        await repo.close()

if __name__ == "__main__": asyncio.run(main())
