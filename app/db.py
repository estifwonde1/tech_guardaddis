from pathlib import Path
from typing import Any, Literal
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo
import asyncpg

class Repository:
    def __init__(self, pool: asyncpg.Pool): self.pool = pool

    @classmethod
    async def connect(cls, database_url: str) -> "Repository":
        # Render may provide the legacy ``postgres://`` spelling; asyncpg expects
        # ``postgresql://``. Keep all other URL options, including sslmode, intact.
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

    async def record_user_seen(self, user_id: int) -> None:
        async with self.pool.acquire() as c:
            await c.execute("""INSERT INTO users(telegram_id,last_seen_at) VALUES($1,now())
                ON CONFLICT(telegram_id) DO UPDATE SET last_seen_at=now()""", user_id)

    async def record_booking_started(self, user_id: int) -> None:
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.execute("""INSERT INTO users(telegram_id,last_seen_at) VALUES($1,now())
                    ON CONFLICT(telegram_id) DO UPDATE SET last_seen_at=now()""", user_id)
                await c.execute("INSERT INTO user_events(user_id,event_type) VALUES($1,'booking_started')", user_id)

    async def stats(self, now: datetime | None = None) -> dict[str, int]:
        local_now = now or datetime.now(ZoneInfo("Africa/Addis_Ababa"))
        local_now = local_now.astimezone(ZoneInfo("Africa/Addis_Ababa"))
        today_start = datetime.combine(local_now.date(), time.min, ZoneInfo("Africa/Addis_Ababa"))
        week_start = local_now - timedelta(days=7)
        async with self.pool.acquire() as c:
            row = await c.fetchrow("""SELECT
                (SELECT COUNT(*) FROM users) AS total_users,
                (SELECT COUNT(*) FROM users WHERE last_seen_at >= $1) AS active_today,
                (SELECT COUNT(*) FROM users WHERE last_seen_at >= $2) AS active_7d,
                (SELECT COUNT(*) FROM users WHERE created_at >= $2) AS new_users_7d,
                (SELECT COUNT(*) FROM user_events WHERE event_type='booking_started' AND created_at >= $2) AS booking_started_7d,
                (SELECT COUNT(*) FROM bookings WHERE status IN ('pending','assigned','done')) AS confirmed,
                (SELECT COUNT(*) FROM bookings WHERE status='done') AS completed,
                (SELECT COUNT(*) FROM bookings WHERE status='cancelled') AS cancelled""", today_start, week_start)
            return {key: row[key] for key in row.keys()}

    async def language(self, user_id: int) -> str:
        async with self.pool.acquire() as c: row = await c.fetchrow("SELECT language FROM users WHERE telegram_id=$1", user_id)
        return row["language"] if row else "en"

    @staticmethod
    def _schedule_duration(row: Any, durations: dict[str, int]) -> int:
        service=row["service"]
        key=(f"check_device_{row.get('device_plan') or 'single'}" if service=="check_device" else "shop_with_me")
        return int(durations[key])

    @staticmethod
    def _schedule_start(row: Any, legacy_times: dict[str, str]) -> datetime | None:
        start=row.get("slot_starts_at")
        if start is not None: return start
        slot_id=row.get("slot_id","")
        if len(slot_id)<12 or slot_id[10]!="-": return None
        try:
            day=date.fromisoformat(slot_id[:10]); clock=legacy_times[slot_id[11:]]
            return datetime.combine(day,time.fromisoformat(clock),ZoneInfo("Africa/Addis_Ababa"))
        except (ValueError,KeyError): return None

    @classmethod
    def _interval(cls,row: Any,durations: dict[str,int],buffer_minutes: int,legacy_times: dict[str,str]):
        start=cls._schedule_start(row,legacy_times)
        if start is None: return None
        end=start+timedelta(minutes=cls._schedule_duration(row,durations)+buffer_minutes)
        return start,end

    @staticmethod
    def _peak_overlap(intervals: list[tuple[datetime,datetime]], candidate: tuple[datetime,datetime]) -> int:
        start,end=candidate
        points=[]
        for left,right in intervals:
            if left < end and right > start:
                points.append((max(left,start),1)); points.append((min(right,end),-1))
        points.extend(((start,0),(end,0)))
        # At equal times process end events before starts: intervals are half-open.
        points.sort(key=lambda p:(p[0],p[1]))
        active=peak=0
        for _,delta in points:
            active+=delta; peak=max(peak,active)
        return peak

    async def _active_schedule_rows(self,c: asyncpg.Connection,day: date,exclude_id: int | None=None):
        local_start=datetime.combine(day,time.min,ZoneInfo("Africa/Addis_Ababa"))
        local_end=local_start+timedelta(days=1)
        return await c.fetch("""SELECT id,user_id,service,device_plan,slot_id,slot_starts_at,status,deposit_deadline
            FROM bookings WHERE ($3::bigint IS NULL OR id<>$3) AND
              (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now())) AND
              ((slot_starts_at >= $1 AND slot_starts_at < $2) OR slot_starts_at IS NULL)""",local_start,local_end,exclude_id)

    async def _schedule_available(self,c: asyncpg.Connection,user_id: int,start: datetime,service: str,device_plan: str,
                                  worker_count: int,durations: dict[str,int],buffer_minutes: int,legacy_times: dict[str,str],
                                  exclude_id: int | None=None) -> str | None:
        rows=await self._active_schedule_rows(c,start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date(),exclude_id)
        return self._schedule_reason(rows,user_id,start,service,device_plan,worker_count,durations,buffer_minutes,legacy_times)

    @classmethod
    def _schedule_reason(cls,rows: list[Any],user_id: int,start: datetime,service: str,device_plan: str,
                         worker_count: int,durations: dict[str,int],buffer_minutes: int,legacy_times: dict[str,str]) -> str | None:
        candidate_row={"service":service,"device_plan":device_plan}
        candidate=(start,start+timedelta(minutes=cls._schedule_duration(candidate_row,durations)+buffer_minutes))
        intervals=[]
        for row in rows:
            interval=cls._interval(row,durations,buffer_minutes,legacy_times)
            if interval is None: continue
            intervals.append(interval)
            if row["user_id"]==user_id and interval[0]<candidate[1] and interval[1]>candidate[0]:
                return "same_client_slot"
        if cls._peak_overlap(intervals,candidate)>=worker_count: return "slot_taken"
        return None

    async def free_slots(self, slot_ids: list[str], capacity: int = 1, *, slot_starts: dict[str,datetime] | None=None,
                         service: str="check_device", device_plan: str="single", worker_count: int | None=None,
                         durations: dict[str,int] | None=None, buffer_minutes: int=0,
                         legacy_times: dict[str,str] | None=None, user_id: int | None=None,
                         exclude_id: int | None=None) -> set[str]:
        if not slot_ids: return set()
        if slot_starts and worker_count is not None and durations is not None:
            available=set()
            async with self.pool.acquire() as c:
                rows_by_day={}
                for slot_id in slot_ids:
                    start=slot_starts.get(slot_id)
                    if start is None: continue
                    day=start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date()
                    if day not in rows_by_day:
                        rows_by_day[day]=await self._active_schedule_rows(c,day,exclude_id)
                    reason=self._schedule_reason(rows_by_day[day],user_id or -1,start,service,device_plan,worker_count,durations,buffer_minutes,legacy_times or {})
                    if reason is None: available.add(slot_id)
            return available
        async with self.pool.acquire() as c:
            rows = await c.fetch("""SELECT slot_id FROM bookings
                WHERE slot_id=ANY($1::text[]) AND
                  (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now()))
                GROUP BY slot_id HAVING COUNT(*) >= $2""", slot_ids, capacity)
        return set(slot_ids) - {r["slot_id"] for r in rows}

    async def active_booking_count(self, user_id: int) -> int:
        async with self.pool.acquire() as c:
            return await c.fetchval("""SELECT COUNT(*) FROM bookings WHERE user_id=$1 AND
                (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now()))""", user_id)

    async def create_booking(self, data: dict[str, Any], capacity: int = 1, active_limit: int = 2,
                             deposit_amount: int = 0, deposit_hold_minutes: int = 60, *,
                             worker_count: int | None=None,durations: dict[str,int] | None=None,
                             buffer_minutes: int=0,legacy_times: dict[str,str] | None=None,
                             minimum_notice_hours: int=24) -> tuple[int, bool] | Literal["active_limit","same_client_slot","slot_taken"] | None:
        request_id = UUID(data["request_id"])
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.execute("INSERT INTO users(telegram_id) VALUES($1) ON CONFLICT DO NOTHING", data["user_id"])
                await c.execute("SELECT pg_advisory_xact_lock($1::bigint)", data["user_id"])
                existing = await c.fetchval("SELECT id FROM bookings WHERE user_id=$1 AND request_id=$2", data["user_id"], request_id)
                if existing is not None: return existing, False
                start=data.get("slot_starts_at")
                if worker_count is not None and durations is not None and start is not None:
                    if start < datetime.now(ZoneInfo("Africa/Addis_Ababa"))+timedelta(hours=minimum_notice_hours): return "slot_taken"
                    local_day=start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date().isoformat()
                    await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)", "schedule:"+local_day)
                else:
                    await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)", data["slot_id"])
                same_slot = await c.fetchval("""SELECT EXISTS(SELECT 1 FROM bookings
                    WHERE user_id=$1 AND slot_id=$2 AND
                      (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now())))""", data["user_id"], data["slot_id"])
                if same_slot: return "same_client_slot"
                active = await c.fetchval("""SELECT COUNT(*) FROM bookings WHERE user_id=$1 AND
                    (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now()))""", data["user_id"])
                if active >= active_limit: return "active_limit"
                if worker_count is not None and durations is not None and start is not None:
                    schedule_reason=await self._schedule_available(c,data["user_id"],start,data["service"],data.get("device_plan","single"),worker_count,durations,buffer_minutes,legacy_times or {})
                    if schedule_reason is not None: return schedule_reason
                if worker_count is None or durations is None or start is None:
                    count = await c.fetchval("""SELECT COUNT(*) FROM bookings
                        WHERE slot_id=$1 AND
                          (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now()))""", data["slot_id"])
                    if count >= capacity: return None
                status="awaiting_deposit" if deposit_amount>0 else "pending"
                deadline=deposit_hold_minutes if deposit_amount>0 else None
                row = await c.fetchrow("""INSERT INTO bookings(request_id,user_id,service,device_type,device_plan,area,slot_id,slot_label,phone,price,
                    status,deposit_required,deposit_deadline,slot_starts_at)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,
                      CASE WHEN $13::int IS NULL THEN NULL ELSE now()+make_interval(mins=>$13) END,$14) RETURNING id""",
                    request_id, data["user_id"], data["service"], data["device_type"], data.get("device_plan","single"), data["area"], data["slot_id"], data["slot_label"], data["phone"], data["price"],status,deposit_amount,deadline,data.get("slot_starts_at"))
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

    async def latest_booking_phone(self, user_id: int) -> str | None:
        async with self.pool.acquire() as c:
            return await c.fetchval("""SELECT phone FROM bookings
                WHERE user_id=$1 AND phone IS NOT NULL AND phone<>''
                ORDER BY created_at DESC,id DESC LIMIT 1""", user_id)

    async def get_booking(self, booking_id: int):
        async with self.pool.acquire() as c: return await c.fetchrow("SELECT b.*,u.display_name FROM bookings b LEFT JOIN users u ON u.telegram_id=b.user_id WHERE b.id=$1", booking_id)

    async def cancel_booking(self, booking_id: int, user_id: int) -> bool:
        async with self.pool.acquire() as c:
            async with c.transaction():
                row=await c.fetchrow("""UPDATE bookings SET status='cancelled',deposit_deadline=NULL,updated_at=now()
                    WHERE id=$1 AND user_id=$2 AND status IN ('awaiting_deposit','awaiting_verification','pending','assigned') RETURNING id""",booking_id,user_id)
                if row:
                    await c.execute("UPDATE payments SET status='rejected',processed_at=now() WHERE booking_id=$1 AND status='pending'",booking_id)
            return row is not None

    async def claim(self, booking_id: int, user_id: int, name: str, *, worker_count: int | None=None,
                    durations: dict[str,int] | None=None, buffer_minutes: int=0,
                    legacy_times: dict[str,str] | None=None) -> str:
        async with self.pool.acquire() as c:
            async with c.transaction():
                booking = await c.fetchrow("SELECT * FROM bookings WHERE id=$1", booking_id)
                if booking is None: return "already_taken"
                start=self._schedule_start(booking,legacy_times or {})
                if worker_count is not None and durations is not None and start is not None:
                    day=start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date().isoformat()
                    await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)","schedule:"+day)
                else:
                    await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)", booking["slot_id"])
                booking = await c.fetchrow("SELECT * FROM bookings WHERE id=$1", booking_id)
                if booking is None or booking["status"] != "pending": return "already_taken"
                if worker_count is not None and durations is not None and start is not None:
                    own=await c.fetch("""SELECT * FROM bookings WHERE assigned_user_id=$1 AND status='assigned' AND id<>$2
                        AND ((slot_starts_at >= $3 AND slot_starts_at < $4) OR slot_starts_at IS NULL)""",
                        user_id,booking_id,datetime.combine(start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date(),time.min,ZoneInfo("Africa/Addis_Ababa")),
                        datetime.combine(start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date()+timedelta(days=1),time.min,ZoneInfo("Africa/Addis_Ababa")))
                    target=self._interval(booking,durations,buffer_minutes,legacy_times or {})
                    if target is not None:
                        for other in own:
                            interval=self._interval(other,durations,buffer_minutes,legacy_times or {})
                            if interval and interval[0]<target[1] and interval[1]>target[0]: return "worker_conflict"
                else:
                    already_assigned = await c.fetchval("""SELECT EXISTS(SELECT 1 FROM bookings
                        WHERE slot_id=$1 AND assigned_user_id=$2 AND status='assigned' AND id<>$3)""", booking["slot_id"], user_id, booking_id)
                    if already_assigned: return "worker_conflict"
                row = await c.fetchrow("""UPDATE bookings SET status='assigned',assigned_user_id=$2,assigned_name=$3,updated_at=now()
                    WHERE id=$1 AND status='pending' RETURNING id""", booking_id, user_id, name)
                return "claimed" if row is not None else "already_taken"

    async def update_status(self, booking_id: int, actor_id: int, status: str) -> bool:
        async with self.pool.acquire() as c:
            async with c.transaction():
                row = await c.fetchrow("""UPDATE bookings SET status=$3,deposit_deadline=NULL,updated_at=now() WHERE id=$1 AND assigned_user_id=$2
                    AND status='assigned' AND $3 IN ('done','cancelled','no_show')
                    AND ($3 <> 'done' OR (SELECT COALESCE(SUM(amount),0) FROM payments WHERE booking_id=$1 AND status='verified') >= price)
                    RETURNING id""", booking_id, actor_id, status)
                if row and status=="cancelled":
                    await c.execute("UPDATE payments SET refund_status='due' WHERE booking_id=$1 AND status='verified' AND refund_status='none'",booking_id)
                return row is not None

    async def submit_deposit(self, booking_id: int, user_id: int, method: str, reference: str | None = None,
                             proof_file_id: str | None = None, max_attempts: int = 3) -> int | str:
        if method not in {"telebirr","bank"}: return "invalid_method"
        reference=(reference or "").strip() or None
        proof_file_id=(proof_file_id or "").strip() or None
        if reference and len(reference)>128: return "reference_invalid"
        if reference is None and proof_file_id is None: return "proof_required"
        async with self.pool.acquire() as c:
            async with c.transaction():
                booking=await c.fetchrow("SELECT id,user_id,status,deposit_required,deposit_deadline,now() AS db_now FROM bookings WHERE id=$1 FOR UPDATE",booking_id)
                if not booking or booking["user_id"]!=user_id: return "not_allowed"
                if booking["status"]!="awaiting_deposit" or not booking["deposit_deadline"] or booking["deposit_deadline"]<=booking["db_now"]: return "expired"
                attempts=await c.fetchval("SELECT COUNT(*) FROM payments WHERE booking_id=$1 AND payment_type='deposit'",booking_id)
                if attempts>=max_attempts: return "attempt_limit"
                row=await c.fetchrow("""INSERT INTO payments(booking_id,payment_type,amount,method,reference,proof_file_id,status)
                    VALUES($1,'deposit',$2,$3,$4,$5,'pending') ON CONFLICT DO NOTHING RETURNING id""",
                    booking_id,booking["deposit_required"],method,reference,proof_file_id)
                if row is None: return "reference_used"
                await c.execute("UPDATE bookings SET status='awaiting_verification',deposit_deadline=NULL,updated_at=now() WHERE id=$1",booking_id)
                return row["id"]

    async def deposit_waiting(self, booking_id: int, user_id: int) -> int | None:
        async with self.pool.acquire() as c:
            row=await c.fetchrow("""SELECT deposit_required FROM bookings WHERE id=$1 AND user_id=$2 AND status='awaiting_deposit'
                AND deposit_deadline>now()""",booking_id,user_id)
        return row["deposit_required"] if row else None

    async def pending_deposit(self, payment_id: int):
        async with self.pool.acquire() as c:
            return await c.fetchrow("""SELECT p.id,p.amount,p.method,p.reference,p.proof_file_id,
                    b.id AS booking_id,b.user_id,b.status AS booking_status
                FROM payments p JOIN bookings b ON b.id=p.booking_id
                WHERE p.id=$1 AND p.payment_type='deposit' AND p.status='pending'
                  AND b.status='awaiting_verification'""",payment_id)

    async def decide_deposit(self, payment_id: int, worker_id: int, accepted: bool,
                             hold_minutes: int = 60, reference: str | None = None) -> tuple[int,int] | str:
        reference=(reference or "").strip() or None
        if accepted and (reference is None or len(reference)>128): return "reference_required"
        try:
            async with self.pool.acquire() as c:
                async with c.transaction():
                    row=await c.fetchrow("""SELECT p.booking_id,p.status,b.user_id,b.status AS booking_status
                        FROM payments p JOIN bookings b ON b.id=p.booking_id WHERE p.id=$1 FOR UPDATE OF p,b""",payment_id)
                    if not row or row["status"]!="pending" or row["booking_status"]!="awaiting_verification": return "not_pending"
                    if accepted:
                        await c.execute("UPDATE payments SET reference=$3,status='verified',worker_id=$2,paid_at=now(),processed_at=now() WHERE id=$1",payment_id,worker_id,reference)
                        await c.execute("UPDATE bookings SET status='pending',deposit_deadline=NULL,updated_at=now() WHERE id=$1",row["booking_id"])
                    else:
                        await c.execute("UPDATE payments SET status='rejected',worker_id=$2,processed_at=now() WHERE id=$1",payment_id,worker_id)
                        await c.execute("UPDATE bookings SET status='awaiting_deposit',deposit_deadline=now()+make_interval(mins=>$2),updated_at=now() WHERE id=$1",row["booking_id"],hold_minutes)
                    return row["user_id"],row["booking_id"]
        except asyncpg.UniqueViolationError:
            return "reference_used"

    async def expire_unpaid_bookings(self) -> list[asyncpg.Record]:
        async with self.pool.acquire() as c:
            return await c.fetch("""UPDATE bookings SET status='cancelled',deposit_deadline=NULL,updated_at=now()
                WHERE status='awaiting_deposit' AND deposit_deadline<=now() RETURNING id,user_id""")

    async def refund_amount_due(self, booking_id: int) -> int:
        async with self.pool.acquire() as c:
            return await c.fetchval("SELECT COALESCE(SUM(amount),0) FROM payments WHERE booking_id=$1 AND refund_status='due'",booking_id)

    async def mark_refunded(self, booking_id: int, worker_id: int) -> int:
        async with self.pool.acquire() as c:
            async with c.transaction():
                status=await c.fetchval("SELECT status FROM bookings WHERE id=$1 FOR UPDATE",booking_id)
                if status!="cancelled": return 0
                rows=await c.fetch("""UPDATE payments SET refund_status='refunded',refunded_by=$2,refunded_at=now()
                    WHERE booking_id=$1 AND refund_status='due' RETURNING amount""",booking_id,worker_id)
                return sum(row["amount"] for row in rows)

    async def can_reschedule(self, booking_id: int, user_id: int, fallback_start: datetime, minimum_hours: int) -> bool:
        async with self.pool.acquire() as c:
            return await c.fetchval("""SELECT EXISTS(SELECT 1 FROM bookings WHERE id=$1 AND user_id=$2
                AND status IN ('pending','assigned') AND rescheduled=false
                AND COALESCE(slot_starts_at,$3::timestamptz)>=now()+make_interval(hours=>$4))""",
                booking_id,user_id,fallback_start,minimum_hours)

    async def reschedule_booking(self, booking_id: int, user_id: int, old_slot_id: str, old_start: datetime,
                                 target_slot_id: str, target_label: str, target_start: datetime,
                                 capacity: int, minimum_hours: int, *, worker_count: int | None=None,
                                 durations: dict[str,int] | None=None, buffer_minutes: int=0,
                                 legacy_times: dict[str,str] | None=None,minimum_notice_hours: int | None=None) -> str:
        async with self.pool.acquire() as c:
            async with c.transaction():
                if worker_count is not None and durations is not None:
                    lock_days=sorted({old_start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date().isoformat(),target_start.astimezone(ZoneInfo("Africa/Addis_Ababa")).date().isoformat()})
                    for day in lock_days: await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)","schedule:"+day)
                else:
                    for slot_id in sorted({old_slot_id,target_slot_id}):
                        await c.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)",slot_id)
                booking=await c.fetchrow("SELECT *,now() AS db_now FROM bookings WHERE id=$1 AND user_id=$2 FOR UPDATE",booking_id,user_id)
                if not booking or booking["slot_id"]!=old_slot_id or booking["status"] not in {"pending","assigned"}: return "not_allowed"
                if booking["rescheduled"]: return "already_rescheduled"
                start=booking["slot_starts_at"] or old_start
                if start < booking["db_now"]+timedelta(hours=minimum_hours): return "too_late"
                notice=minimum_notice_hours if minimum_notice_hours is not None else minimum_hours
                if target_start<booking["db_now"]+timedelta(hours=notice): return "invalid_target"
                if target_slot_id==old_slot_id: return "same_slot"
                same_client=await c.fetchval("""SELECT EXISTS(SELECT 1 FROM bookings WHERE user_id=$1 AND slot_id=$2 AND id<>$3
                    AND (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now())) )""",
                    user_id,target_slot_id,booking_id)
                if same_client: return "same_client_slot"
                if worker_count is not None and durations is not None:
                    reason=await self._schedule_available(c,user_id,target_start,booking["service"],booking["device_plan"],worker_count,durations,buffer_minutes,legacy_times or {},booking_id)
                    if reason is not None: return reason
                if worker_count is None or durations is None:
                    count=await c.fetchval("""SELECT COUNT(*) FROM bookings WHERE slot_id=$1 AND
                        (status IN ('awaiting_verification','pending','assigned') OR (status='awaiting_deposit' AND deposit_deadline>now()))""",target_slot_id)
                    if count>=capacity: return "slot_taken"
                await c.execute("""UPDATE bookings SET slot_id=$2,slot_label=$3,slot_starts_at=$4,status='pending',
                    assigned_user_id=NULL,assigned_name=NULL,rescheduled=true,updated_at=now() WHERE id=$1""",
                    booking_id,target_slot_id,target_label,target_start)
                return "moved"

    async def due_booking_reminders(self, now: datetime, min_days_ahead: int, hours_before: int,
                                    reschedule_min_hours: int, day_of_time) -> list[asyncpg.Record]:
        async with self.pool.acquire() as c:
            return await c.fetch("""SELECT b.*,u.language,u.display_name,
                    GREATEST(0,b.price-COALESCE((SELECT SUM(p.amount) FROM payments p
                        WHERE p.booking_id=b.id AND p.status='verified'),0))::int AS balance_due,
                    (b.slot_starts_at <= $1::timestamptz+($3::int*interval '1 hour') AND
                     b.slot_starts_at >= $1::timestamptz+($4::int*interval '1 hour')) AS remind_48h,
                    ((b.slot_starts_at AT TIME ZONE 'Africa/Addis_Ababa')::date =
                       ($1 AT TIME ZONE 'Africa/Addis_Ababa')::date AND
                     ($1 AT TIME ZONE 'Africa/Addis_Ababa')::time >= $5::time) AS remind_day
                FROM bookings b JOIN users u ON u.telegram_id=b.user_id
                WHERE b.status IN ('pending','assigned') AND b.slot_starts_at IS NOT NULL
                  AND b.slot_starts_at>$1
                  AND b.created_at <= b.slot_starts_at-($2::int*interval '1 day')
                  AND ((b.slot_starts_at <= $1::timestamptz+($3::int*interval '1 hour') AND
                        b.slot_starts_at >= $1::timestamptz+($4::int*interval '1 hour')) OR
                       ((b.slot_starts_at AT TIME ZONE 'Africa/Addis_Ababa')::date =
                          ($1 AT TIME ZONE 'Africa/Addis_Ababa')::date AND
                        ($1 AT TIME ZONE 'Africa/Addis_Ababa')::time >= $5::time))
                ORDER BY b.slot_starts_at,b.id""",now,min_days_ahead,hours_before,reschedule_min_hours,day_of_time)

    async def claim_booking_reminder(self, booking_id: int, reminder_type: str, recipient_kind: str,
                                     recipient_id: int, slot_starts_at: datetime, message_text: str,
                                     attempted_at: datetime) -> int | None:
        async with self.pool.acquire() as c:
            row=await c.fetchrow("""INSERT INTO booking_reminders
                    (booking_id,reminder_type,recipient_kind,recipient_id,slot_starts_at,message_text,attempted_at)
                SELECT b.id,$2,$3,$4,b.slot_starts_at,$6,$7 FROM bookings b
                WHERE b.id=$1 AND b.status IN ('pending','assigned') AND b.slot_starts_at=$5
                  AND (($3='client' AND b.user_id=$4) OR
                       ($3='worker' AND b.status='assigned' AND b.assigned_user_id=$4) OR
                       ($3='team' AND b.status='pending' AND b.assigned_user_id IS NULL))
                ON CONFLICT(booking_id,reminder_type,recipient_kind,recipient_id,slot_starts_at) DO NOTHING
                RETURNING id""",booking_id,reminder_type,recipient_kind,recipient_id,slot_starts_at,message_text,attempted_at)
        return row["id"] if row else None

    async def finish_booking_reminder(self, reminder_id: int, sent_at: datetime | None,
                                      error_type: str | None = None) -> None:
        status="sent" if sent_at is not None else "failed"
        async with self.pool.acquire() as c:
            await c.execute("UPDATE booking_reminders SET status=$2,sent_at=$3,error_type=$4 WHERE id=$1 AND status='sending'",
                            reminder_id,status,sent_at,error_type)

    async def balance_due_for_worker(self, booking_id: int, worker_id: int) -> int | None:
        async with self.pool.acquire() as c:
            row = await c.fetchrow("""SELECT b.price,b.status,b.assigned_user_id,
                COALESCE((SELECT SUM(amount) FROM payments p WHERE p.booking_id=b.id AND p.status='verified'),0) AS paid
                FROM bookings b WHERE b.id=$1""", booking_id)
        if not row or row["status"]!="assigned" or row["assigned_user_id"]!=worker_id: return None
        return max(0,row["price"]-row["paid"])

    async def record_balance_payment(self, booking_id: int, worker_id: int, method: str, reference: str | None) -> tuple[int,int] | str:
        if method not in {"telebirr","bank","cash"}: return "invalid_method"
        reference=(reference or "").strip() or None
        if method!="cash" and not reference: return "reference_required"
        if method=="cash": reference=None
        async with self.pool.acquire() as c:
            async with c.transaction():
                booking=await c.fetchrow("SELECT id,price,status,assigned_user_id FROM bookings WHERE id=$1 FOR UPDATE",booking_id)
                if not booking or booking["status"]!="assigned" or booking["assigned_user_id"]!=worker_id: return "unauthorized"
                paid=await c.fetchval("SELECT COALESCE(SUM(amount),0) FROM payments WHERE booking_id=$1 AND status='verified'",booking_id)
                due=max(0,booking["price"]-paid)
                if due==0: return "already_paid"
                row=await c.fetchrow("""INSERT INTO payments(booking_id,payment_type,amount,method,reference,status,worker_id,paid_at,processed_at)
                    VALUES($1,'balance',$2,$3,$4,'verified',$5,now(),now()) ON CONFLICT DO NOTHING RETURNING id""",
                    booking_id,due,method,reference,worker_id)
                if row is None: return "reference_used"
                return row["id"],due

    async def payment_for_client(self, payment_id: int, user_id: int):
        async with self.pool.acquire() as c:
            return await c.fetchrow("""SELECT p.*,b.user_id FROM payments p JOIN bookings b ON b.id=p.booking_id
                WHERE p.id=$1 AND b.user_id=$2""",payment_id,user_id)

    async def payment_totals(self):
        async with self.pool.acquire() as c:
            return await c.fetch("""SELECT worker_id,method,payment_type,SUM(amount)::int AS amount,COUNT(*)::int AS count
                FROM payments WHERE status='verified' AND paid_at >= now()-interval '7 days'
                GROUP BY worker_id,method,payment_type ORDER BY worker_id,method,payment_type""")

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
