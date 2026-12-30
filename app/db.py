from pathlib import Path
from typing import Any, Literal
from uuid import UUID
import asyncpg

class Repository:
    def __init__(self, pool: asyncpg.Pool): self.pool = pool

    @classmethod
    async def connect(cls, database_url: str) -> "Repository":
        # Render may provide the legacy ``postgres://`` spelling; asyncpg expects
        # ``postgresql://``. Keep URL options such as sslmode intact.
        if database_url.startswith("postgres://"):
            database_url = "postgresql://" + database_url[len("postgres://"):]
        pool = await asyncpg.create_pool(database_url, min_size=1, max_size=10)
        async with pool.acquire() as conn:
            await conn.execute(Path(__file__).with_name("schema.sql").read_text())
        return cls(pool)

    async def close(self) -> None: await self.pool.close()

    async def save_user(self, user_id: int, language: str | None = None, name: str | None = None) -> None:
        async with self.pool.acquire() as c:
            await c.execute("""INSERT INTO users(telegram_id,language,display_name) VALUES($1,COALESCE($2,'en'),$3)
            ON CONFLICT(telegram_id) DO UPDATE SET language=COALESCE($2,users.language),display_name=COALESCE($3,users.display_name),updated_at=now()""", user_id, language, name)

    async def language(self, user_id: int) -> str:
        async with self.pool.acquire() as c: row = await c.fetchrow("SELECT language FROM users WHERE telegram_id=$1", user_id)
        return row["language"] if row else "en"

    async def free_slots(self, slot_ids: list[str], capacity: int = 1) -> set[str]:
        if not slot_ids: return set()
        async with self.pool.acquire() as c:
            rows = await c.fetch("""SELECT slot_id FROM bookings
                WHERE slot_id=ANY($1::text[]) AND status IN ('pending','assigned')
                GROUP BY slot_id HAVING COUNT(*) >= $2""", slot_ids, capacity)
        return set(slot_ids) - {r["slot_id"] for r in rows}

    async def active_booking_count(self, user_id: int) -> int:
        async with self.pool.acquire() as c:
            return await c.fetchval("SELECT COUNT(*) FROM bookings WHERE user_id=$1 AND status IN ('pending','assigned')", user_id)

    async def create_booking(self, data: dict[str, Any], capacity: int = 1, active_limit: int = 2) -> tuple[int, bool] | Literal["active_limit"] | None:
        request_id = UUID(data["request_id"])
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.execute("INSERT INTO users(telegram_id) VALUES($1) ON CONFLICT DO NOTHING", data["user_id"])
                await c.execute("SELECT pg_advisory_xact_lock($1::bigint)", data["user_id"])
                existing = await c.fetchval("SELECT id FROM bookings WHERE user_id=$1 AND request_id=$2", data["user_id"], request_id)
                if existing is not None: return existing, False
                await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)", data["slot_id"])
                same_slot = await c.fetchval("""SELECT EXISTS(SELECT 1 FROM bookings
                    WHERE user_id=$1 AND slot_id=$2 AND status IN ('pending','assigned'))""", data["user_id"], data["slot_id"])
                if same_slot: return "same_client_slot"
                active = await c.fetchval("SELECT COUNT(*) FROM bookings WHERE user_id=$1 AND status IN ('pending','assigned')", data["user_id"])
                if active >= active_limit: return "active_limit"
                count = await c.fetchval("""SELECT COUNT(*) FROM bookings
                    WHERE slot_id=$1 AND status IN ('pending','assigned')""", data["slot_id"])
                if count >= capacity: return None
                row = await c.fetchrow("""INSERT INTO bookings(request_id,user_id,service,device_type,area,slot_id,slot_label,phone,price)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
                    request_id, data["user_id"], data["service"], data["device_type"], data["area"], data["slot_id"], data["slot_label"], data["phone"], data["price"])
                return row["id"], True

    async def consume_ask_quota(self, user_id: int, limit: int = 3, window_seconds: int = 600) -> bool:
        async with self.pool.acquire() as c:
            async with c.transaction():
                row = await c.fetchrow("""INSERT INTO ask_us_limits(user_id,window_started,count)
                    VALUES($1,now(),1)
                    ON CONFLICT(user_id) DO UPDATE SET
                      window_started=CASE WHEN ask_us_limits.window_started <= now()-make_interval(secs=>$3::double precision) THEN now() ELSE ask_us_limits.window_started END,
                      count=CASE WHEN ask_us_limits.window_started <= now()-make_interval(secs=>$3::double precision) THEN 1 ELSE ask_us_limits.count+1 END
                    WHERE ask_us_limits.window_started <= now()-make_interval(secs=>$3::double precision) OR ask_us_limits.count < $2
                    RETURNING count""", user_id, limit, window_seconds)
                return row is not None

    async def user_bookings(self, user_id: int):
        async with self.pool.acquire() as c:
            return await c.fetch("SELECT * FROM bookings WHERE user_id=$1 ORDER BY created_at DESC LIMIT 10", user_id)

    async def get_booking(self, booking_id: int):
        async with self.pool.acquire() as c: return await c.fetchrow("SELECT * FROM bookings WHERE id=$1", booking_id)

    async def cancel_booking(self, booking_id: int, user_id: int) -> bool:
        async with self.pool.acquire() as c:
            result = await c.execute("UPDATE bookings SET status='cancelled',updated_at=now() WHERE id=$1 AND user_id=$2 AND status IN ('pending','assigned')", booking_id, user_id)
            return result.endswith("1")

    async def claim(self, booking_id: int, user_id: int, name: str) -> bool:
        async with self.pool.acquire() as c:
            async with c.transaction():
                slot_id = await c.fetchval("SELECT slot_id FROM bookings WHERE id=$1", booking_id)
                if slot_id is None: return False
                await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)", slot_id)
                already_assigned = await c.fetchval("""SELECT EXISTS(SELECT 1 FROM bookings
                    WHERE slot_id=$1 AND assigned_user_id=$2 AND status='assigned')""", slot_id, user_id)
                if already_assigned: return False
                row = await c.fetchrow("""UPDATE bookings SET status='assigned',assigned_user_id=$2,assigned_name=$3,updated_at=now()
                    WHERE id=$1 AND status='pending' RETURNING id""", booking_id, user_id, name)
                return row is not None

    async def update_status(self, booking_id: int, actor_id: int, status: str) -> bool:
        async with self.pool.acquire() as c:
            row = await c.fetchrow("""UPDATE bookings SET status=$3,updated_at=now() WHERE id=$1 AND assigned_user_id=$2
            AND status='assigned' AND $3 IN ('done','cancelled','no_show') RETURNING id""", booking_id, actor_id, status)
            return row is not None

    async def add_support_message(self, team_message_id: int, user_id: int, user_message_id: int) -> None:
        async with self.pool.acquire() as c:
            await c.execute("INSERT INTO support_messages(team_message_id,user_id,user_message_id) VALUES($1,$2,$3) ON CONFLICT DO NOTHING", team_message_id, user_id, user_message_id)

    async def support_user(self, team_message_id: int) -> int | None:
        async with self.pool.acquire() as c: row = await c.fetchrow("SELECT user_id FROM support_messages WHERE team_message_id=$1", team_message_id)
        return row["user_id"] if row else None

    async def rating_allowed(self, booking_id: int, user_id: int) -> bool:
        async with self.pool.acquire() as c:
            return await c.fetchval("SELECT EXISTS(SELECT 1 FROM bookings WHERE id=$1 AND user_id=$2 AND status='done')", booking_id, user_id)

    async def add_rating(self, booking_id: int, user_id: int, rating: int, comment: str | None) -> bool:
        async with self.pool.acquire() as c:
            row = await c.fetchrow("""INSERT INTO ratings(booking_id,user_id,rating,comment)
                SELECT $1,$2,$3,$4 FROM bookings WHERE id=$1 AND user_id=$2 AND status='done'
                ON CONFLICT(booking_id) DO UPDATE SET rating=EXCLUDED.rating,comment=EXCLUDED.comment
                WHERE ratings.user_id=EXCLUDED.user_id RETURNING booking_id""", booking_id, user_id, rating, comment)
            return row is not None
