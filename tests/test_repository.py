import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from app.db import Repository

pytestmark = pytest.mark.asyncio

@pytest.fixture
async def repo():
    dsn = os.getenv("DATABASE_TEST_URL")
    if not dsn:
        pytest.skip("Set DATABASE_TEST_URL to run PostgreSQL integration tests")
    schema = "test_" + uuid.uuid4().hex
    admin = await asyncpg.connect(dsn)
    await admin.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, server_settings={"search_path": schema})
    async with pool.acquire() as conn:
        from pathlib import Path
        await conn.execute(Path("app/schema.sql").read_text())
    instance = Repository(pool)
    try:
        yield instance
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()

async def test_booking_reserves_slot_and_cancellation_reopens_it(repo):
    payload = {"user_id": 101, "service": "check_device", "device_type": "phone", "area": "Bole",
               "request_id": str(uuid.uuid4()), "slot_id": "test-slot", "slot_label": "test time", "phone": "+251900000000", "price": 500}
    created = await repo.create_booking(payload)
    booking_id = created[0]
    assert booking_id is not None
    assert await repo.free_slots(["test-slot"]) == set()
    duplicate = await repo.create_booking({**payload, "user_id": 102, "request_id": str(uuid.uuid4())})
    assert duplicate is None
    assert await repo.cancel_booking(booking_id, 101)
    assert await repo.free_slots(["test-slot"]) == {"test-slot"}
    replacement = await repo.create_booking({**payload, "user_id": 102, "request_id": str(uuid.uuid4())})
    assert replacement is not None

async def test_only_one_team_member_can_claim_booking(repo):
    payload = {"user_id": 201, "service": "shop_with_me", "device_type": "laptop", "area": "Piazza",
               "request_id": str(uuid.uuid4()), "slot_id": "claim-slot", "slot_label": "test time", "phone": "+251900000001", "price": 1200}
    booking_id = (await repo.create_booking(payload))[0]
    first, second = await asyncio.gather(repo.claim(booking_id, 301, "A"), repo.claim(booking_id, 302, "B"))
    assert first == "claimed" or second == "claimed"
    assert {first, second} == {"claimed", "already_taken"}
    row = await repo.get_booking(booking_id)
    assert row["status"] == "assigned"
    assert row["assigned_user_id"] in (301, 302)
    winner = row["assigned_user_id"]
    assert not await repo.update_status(booking_id, 999, "done")
    assert not await repo.update_status(booking_id, winner, "done")
    payment_id, amount = await repo.record_balance_payment(booking_id, winner, "cash", None)
    assert amount == 1200
    payment = await repo.pool.fetchrow("SELECT * FROM payments WHERE id=$1", payment_id)
    assert payment["amount"] == 1200 and payment["worker_id"] == winner and payment["method"] == "cash"
    assert await repo.update_status(booking_id, winner, "done")
    assert await repo.free_slots(["claim-slot"]) == {"claim-slot"}
    assert await repo.rating_allowed(booking_id, 201)
    assert not await repo.rating_allowed(booking_id, 202)
    assert not await repo.add_rating(booking_id, 202, 5, "not the client")
    assert await repo.add_rating(booking_id, 201, 5, "good")

async def test_user_can_view_multiple_bookings(repo):
    base = {"user_id": 401, "service": "check_device", "device_type": "tablet", "area": "Bole",
            "slot_label": "test time", "phone": "+251900000002", "price": 500}
    first = (await repo.create_booking({**base, "request_id": str(uuid.uuid4()), "slot_id": "history-slot-1"}))[0]
    second = (await repo.create_booking({**base, "request_id": str(uuid.uuid4()), "slot_id": "history-slot-2"}))[0]
    rows = await repo.user_bookings(401)
    assert {row["id"] for row in rows} == {first, second}

async def test_slot_capacity_is_three_and_each_worker_gets_one_booking(repo):
    base = {"service": "check_device", "device_type": "phone", "area": "Bole",
            "slot_id": "capacity-slot", "slot_label": "test time", "phone": "+251900000003", "price": 500}
    booking_ids = []
    for user_id in (501, 502, 503):
        booking_ids.append((await repo.create_booking({**base, "user_id": user_id, "request_id": str(uuid.uuid4())}, capacity=3))[0])
    assert all(booking_ids)
    assert await repo.create_booking({**base, "user_id": 504, "request_id": str(uuid.uuid4())}, capacity=3) is None
    assert await repo.free_slots(["capacity-slot"], capacity=3) == set()

    assert await repo.claim(booking_ids[0], 601, "Worker 1") == "claimed"
    assert await repo.claim(booking_ids[1], 601, "Worker 1") == "worker_conflict"
    assert await repo.claim(booking_ids[1], 602, "Worker 2") == "claimed"
    assert await repo.claim(booking_ids[2], 603, "Worker 3") == "claimed"
    balance_payment=await repo.record_balance_payment(booking_ids[0],601,"cash",None)
    assert isinstance(balance_payment,tuple) and balance_payment[1]==500
    assert await repo.update_status(booking_ids[0], 601, "done")
    assert await repo.free_slots(["capacity-slot"], capacity=3) == {"capacity-slot"}

async def test_confirmation_request_is_idempotent_under_concurrent_taps(repo):
    request_id = str(uuid.uuid4())
    payload = {"user_id": 701, "request_id": request_id, "service": "check_device", "device_type": "phone",
               "area": "Bole", "slot_id": "idempotent-slot", "slot_label": "test time", "phone": "+251911111111", "price": 500}
    results = await asyncio.gather(*(repo.create_booking(payload, capacity=3) for _ in range(8)))
    assert len({booking_id for booking_id, _created in results}) == 1
    assert sum(created for _booking_id, created in results) == 1
    assert len(await repo.user_bookings(701)) == 1

async def test_active_booking_limit_is_serialized_per_user(repo):
    base = {"user_id": 702, "service": "check_device", "device_type": "phone", "area": "Bole",
            "slot_label": "test time", "phone": "+251911111112", "price": 500}
    results = await asyncio.gather(*(repo.create_booking({**base, "request_id": str(uuid.uuid4()), "slot_id": f"user-cap-{i}"}) for i in range(6)))
    assert sum(isinstance(result, tuple) for result in results) == 2
    assert results.count("active_limit") == 4
    assert len(await repo.user_bookings(702)) == 2

async def test_client_cannot_book_same_slot_twice_across_services(repo):
    base = {"user_id": 704, "device_type": "phone", "area": "Bole", "slot_id": "same-client-slot",
            "slot_label": "test time", "phone": "+251911111114", "price": 500}
    payloads = [
        {**base, "request_id": str(uuid.uuid4()), "service": "check_device"},
        {**base, "request_id": str(uuid.uuid4()), "service": "shop_with_me"},
    ]
    results = await asyncio.gather(*(repo.create_booking(payload, capacity=3) for payload in payloads))
    assert sum(isinstance(result, tuple) for result in results) == 1
    assert results.count("same_client_slot") == 1
    assert len(await repo.user_bookings(704)) == 1

async def test_hourly_starts_share_worker_capacity_by_full_service_and_travel_intervals(repo):
    day=(datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()+timedelta(days=5)).isoformat()
    starts={hour:datetime.fromisoformat(f"{day}T{hour:02d}:00:00+03:00") for hour in (9,10,11)}
    durations={"check_device_single":60,"check_device_package":120,"shop_with_me":180}
    legacy={"am":"09:00","pm":"13:00"}
    base={"service":"check_device","device_type":"phone","device_plan":"single","area":"Bole","phone":"+251911111001","price":500}
    async def create(user,hour,plan="single"):
        slot=f"{day}-h{hour:02d}00"
        return await repo.create_booking({**base,"user_id":user,"request_id":str(uuid.uuid4()),"device_plan":plan,
            "slot_id":slot,"slot_label":slot,"slot_starts_at":starts[hour],"price":900 if plan=="package" else 500},
            capacity=3,worker_count=3,durations=durations,buffer_minutes=30,legacy_times=legacy)
    first=await asyncio.gather(*(create(user,9) for user in (1301,1302,1303)))
    assert all(isinstance(result,tuple) for result in first)
    assert await create(1304,10)=="slot_taken"  # three workers remain busy through 10:30
    assert isinstance(await create(1305,11),tuple)  # buffer has ended by 10:30

async def test_concurrent_overlapping_start_times_never_exceed_worker_count(repo):
    day=(datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()+timedelta(days=6)).isoformat()
    durations={"check_device_single":60,"check_device_package":120,"shop_with_me":180}
    async def create(user,hour,plan):
        start=datetime.fromisoformat(f"{day}T{hour:02d}:00:00+03:00")
        slot=f"{day}-h{hour:02d}00"
        return await repo.create_booking({"user_id":user,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"tablet",
            "device_plan":plan,"area":"Bole","slot_id":slot,"slot_label":slot,"slot_starts_at":start,"phone":"+251911111002",
            "price":900 if plan=="package" else 500},capacity=3,worker_count=3,durations=durations,buffer_minutes=30,legacy_times={})
    results=await asyncio.gather(create(1311,9,"package"),create(1312,10,"single"),create(1313,10,"single"),create(1314,10,"single"))
    assert sum(isinstance(result,tuple) for result in results)==3
    assert results.count("slot_taken")==1
    assert await repo.pool.fetchval("SELECT COUNT(*) FROM bookings WHERE user_id=ANY($1::bigint[])",[1311,1312,1313,1314])==3

async def test_shop_with_me_duration_and_travel_buffer_hold_worker_through_1230(repo):
    day=(datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()+timedelta(days=6)).isoformat()
    durations={"check_device_single":60,"check_device_package":120,"shop_with_me":180}
    async def create(user,hour,service):
        start=datetime.fromisoformat(f"{day}T{hour:02d}:00:00+03:00"); slot=f"{day}-h{hour:02d}00"
        return await repo.create_booking({"user_id":user,"request_id":str(uuid.uuid4()),"service":service,"device_type":"phone","device_plan":"single",
            "area":"Bole","slot_id":slot,"slot_label":"time","slot_starts_at":start,"phone":"+251911111005","price":1200 if service=="shop_with_me" else 500},
            worker_count=1,durations=durations,buffer_minutes=30,legacy_times={})
    assert isinstance(await create(1351,9,"shop_with_me"),tuple)
    assert await create(1352,12,"check_device")=="slot_taken"
    assert isinstance(await create(1353,13,"check_device"),tuple)

async def test_worker_cannot_claim_overlapping_jobs_with_different_start_ids(repo):
    day=(datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()+timedelta(days=7)).isoformat()
    durations={"check_device_single":60,"check_device_package":120,"shop_with_me":180}
    ids=[]
    for user,hour in ((1321,9),(1322,10)):
        start=datetime.fromisoformat(f"{day}T{hour:02d}:00:00+03:00")
        ids.append((await repo.create_booking({"user_id":user,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"phone",
            "device_plan":"single","area":"Bole","slot_id":f"{day}-h{hour:02d}00","slot_label":"time","slot_starts_at":start,
            "phone":"+251911111003","price":500},worker_count=3,durations=durations,buffer_minutes=30,legacy_times={})) [0])
    assert await repo.claim(ids[0],1331,"Worker",worker_count=3,durations=durations,buffer_minutes=30)=="claimed"
    assert await repo.claim(ids[1],1331,"Worker",worker_count=3,durations=durations,buffer_minutes=30)=="worker_conflict"
    assert await repo.claim(ids[1],1332,"Another",worker_count=3,durations=durations,buffer_minutes=30)=="claimed"

async def test_reschedule_rechecks_overlap_and_24_hour_notice_transactionally(repo):
    day=(datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()+timedelta(days=5)).isoformat()
    durations={"check_device_single":60,"check_device_package":120,"shop_with_me":180}
    async def add(user,hour):
        start=datetime.fromisoformat(f"{day}T{hour:02d}:00:00+03:00"); slot=f"{day}-h{hour:02d}00"
        return (await repo.create_booking({"user_id":user,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"phone","device_plan":"package",
            "area":"Bole","slot_id":slot,"slot_label":"time","slot_starts_at":start,"phone":"+251911111004","price":900},
            worker_count=3,durations=durations,buffer_minutes=30,legacy_times={})) [0]
    moving=await add(1341,13)
    await add(1342,10); await add(1343,10); await add(1344,10)
    old=datetime.fromisoformat(f"{day}T13:00:00+03:00")
    target=datetime.fromisoformat(f"{day}T10:00:00+03:00")
    assert await repo.reschedule_booking(moving,1341,f"{day}-h1300",old,f"{day}-h1000","10:00",target,3,24,
        worker_count=3,durations=durations,buffer_minutes=30,legacy_times={},minimum_notice_hours=24)=="slot_taken"
    too_soon=datetime.now(ZoneInfo("Africa/Addis_Ababa"))+timedelta(hours=23)
    assert await repo.reschedule_booking(moving,1341,f"{day}-h1300",old,"soon","soon",too_soon,3,24,
        worker_count=3,durations=durations,buffer_minutes=30,legacy_times={},minimum_notice_hours=24)=="invalid_target"

async def test_package_option_is_stored_and_visible_on_booking(repo):
    payload = {"user_id": 705, "request_id": str(uuid.uuid4()), "service": "check_device", "device_type": "tablet",
               "device_plan": "package", "area": "Bole", "slot_id": "package-slot", "slot_label": "test time",
               "phone": "+251911111115", "price": 900}
    booking_id, _created = await repo.create_booking(payload)
    booking = await repo.get_booking(booking_id)
    assert booking["device_plan"] == "package"
    assert booking["price"] == 900

async def test_balance_payment_reference_is_unique_across_payment_types(repo):
    base = {"service": "check_device", "device_type": "phone", "device_plan": "single", "area": "Bole",
            "slot_label": "test time", "phone": "+251911111116", "price": 500}
    first_id = (await repo.create_booking({**base,"user_id":706,"request_id":str(uuid.uuid4()),"slot_id":"pay-ref-1"}))[0]
    second_id = (await repo.create_booking({**base,"user_id":707,"request_id":str(uuid.uuid4()),"slot_id":"pay-ref-2"}))[0]
    assert await repo.claim(first_id,801,"Worker") == "claimed"
    assert await repo.claim(second_id,802,"Worker") == "claimed"
    first_payment = await repo.record_balance_payment(first_id,801,"bank","TX-100")
    assert isinstance(first_payment,tuple)
    async with repo.pool.acquire() as conn:
        await conn.execute("""INSERT INTO payments(booking_id,payment_type,amount,method,reference,status,worker_id,paid_at,processed_at)
            VALUES($1,'deposit',100,'telebirr','DEP-200','verified',801,now(),now())""", first_id)
    assert await repo.record_balance_payment(second_id,802,"telebirr","tx-100") == "reference_used"

async def test_payment_totals_include_deposits_grouped_by_worker_and_method(repo):
    booking_id = (await repo.create_booking({"user_id":708,"request_id":str(uuid.uuid4()),"service":"check_device",
        "device_type":"phone","area":"Bole","slot_id":"deposit-total-slot","slot_label":"test time",
        "phone":"+251911111117","price":500}))[0]
    async with repo.pool.acquire() as conn:
        await conn.execute("""INSERT INTO payments(booking_id,payment_type,amount,method,reference,status,worker_id,paid_at,processed_at)
            VALUES($1,'deposit',100,'telebirr','DEP-TOTAL','verified',803,now(),now())""", booking_id)
    totals = await repo.payment_totals()
    assert any(row["worker_id"]==803 and row["method"]=="telebirr" and row["payment_type"]=="deposit" and row["amount"]==100 for row in totals)

async def test_deposit_holds_slot_and_counts_toward_client_limit(repo):
    start=datetime.now(timezone.utc)+timedelta(days=2)
    base={"user_id":901,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"phone","device_plan":"single",
          "area":"Bole","slot_id":"deposit-hold-slot","slot_label":"test time","slot_starts_at":start,
          "phone":"+251911111118","price":500}
    booking_id,_=await repo.create_booking(base,capacity=1,deposit_amount=100,deposit_hold_minutes=60)
    row=await repo.get_booking(booking_id)
    assert row["status"]=="awaiting_deposit" and row["deposit_required"]==100
    assert row["deposit_deadline"]>datetime.now(timezone.utc)
    assert await repo.active_booking_count(901)==1
    assert await repo.free_slots(["deposit-hold-slot"],capacity=1)==set()

async def test_rejected_deposit_can_be_resent_and_only_verified_booking_is_claimable(repo):
    start=datetime.now(timezone.utc)+timedelta(days=3)
    payload={"user_id":902,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"tablet","device_plan":"package",
        "area":"Bole","slot_id":"deposit-review-slot","slot_label":"test time","slot_starts_at":start,"phone":"+251911111119","price":900}
    booking_id,_=await repo.create_booking(payload,capacity=3,deposit_amount=150)
    assert await repo.claim(booking_id,811,"Worker") == "already_taken"
    first=await repo.submit_deposit(booking_id,902,"telebirr","DEP-REJECT-1")
    assert isinstance(first,int)
    assert await repo.claim(booking_id,811,"Worker") == "already_taken"
    user_id,returned_booking=await repo.decide_deposit(first,812,False)
    assert (user_id,returned_booking)==(902,booking_id)
    row=await repo.get_booking(booking_id)
    assert row["status"]=="awaiting_deposit" and row["deposit_deadline"]>datetime.now(timezone.utc)
    second=await repo.submit_deposit(booking_id,902,"bank","DEP-VERIFY-2")
    assert isinstance(second,int)
    await repo.decide_deposit(second,813,True,reference="ACCOUNT-VERIFY-2")
    row=await repo.get_booking(booking_id)
    assert row["status"]=="pending"
    assert await repo.claim(booking_id,811,"Worker") == "claimed"
    deposit=await repo.pool.fetchrow("SELECT * FROM payments WHERE id=$1",second)
    assert deposit["status"]=="verified" and deposit["worker_id"]==813 and deposit["paid_at"] is not None
    assert await repo.balance_due_for_worker(booking_id,811)==750

async def test_screenshot_deposit_keeps_only_file_id_and_waits_for_account_reference(repo):
    start=datetime.now(timezone.utc)+timedelta(days=3)
    payload={"user_id":920,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"phone","device_plan":"single",
        "area":"Bole","slot_id":"deposit-screenshot-slot","slot_label":"test time","slot_starts_at":start,
        "phone":"+251911111129","price":500}
    booking_id,_=await repo.create_booking(payload,capacity=3,deposit_amount=100)
    payment_id=await repo.submit_deposit(booking_id,920,"telebirr",proof_file_id="telegram-photo-file-id")
    assert isinstance(payment_id,int)
    payment=await repo.pool.fetchrow("SELECT reference,proof_file_id,status FROM payments WHERE id=$1",payment_id)
    assert payment["reference"] is None and payment["proof_file_id"]=="telegram-photo-file-id"
    assert payment["status"]=="pending"
    booking=await repo.get_booking(booking_id)
    assert booking["status"]=="awaiting_verification" and booking["deposit_deadline"] is None
    assert await repo.expire_unpaid_bookings()==[]
    assert await repo.decide_deposit(payment_id,820,True,reference="ACCOUNT-SCREENSHOT-1")== (920,booking_id)
    payment=await repo.pool.fetchrow("SELECT reference,worker_id,status FROM payments WHERE id=$1",payment_id)
    assert payment["reference"]=="ACCOUNT-SCREENSHOT-1" and payment["worker_id"]==820 and payment["status"]=="verified"

async def test_verified_deposit_references_are_unique_across_payments(repo):
    async def pending(user_id,slot):
        payload={"user_id":user_id,"request_id":str(uuid.uuid4()),"service":"shop_with_me","device_type":"phone",
            "area":"Bole","slot_id":slot,"slot_label":"test time","slot_starts_at":datetime.now(timezone.utc)+timedelta(days=3),
            "phone":"+251911111130","price":1200}
        booking_id,_=await repo.create_booking(payload,capacity=3,deposit_amount=150)
        payment_id=await repo.submit_deposit(booking_id,user_id,"bank",proof_file_id=f"file-{user_id}")
        return booking_id,payment_id

    first_booking,first_payment=await pending(921,"deposit-ref-unique-1")
    second_booking,second_payment=await pending(922,"deposit-ref-unique-2")
    assert await repo.decide_deposit(first_payment,821,True,reference="ACCOUNT-UNIQUE-REF")== (921,first_booking)
    assert await repo.decide_deposit(second_payment,822,True,reference="ACCOUNT-UNIQUE-REF")=="reference_used"
    assert (await repo.get_booking(second_booking))["status"]=="awaiting_verification"

async def test_deposit_proof_attempt_limit_applies_to_resubmissions(repo):
    payload={"user_id":923,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"tablet","area":"Bole",
        "slot_id":"deposit-attempt-limit","slot_label":"test time","slot_starts_at":datetime.now(timezone.utc)+timedelta(days=3),
        "phone":"+251911111131","price":500}
    booking_id,_=await repo.create_booking(payload,capacity=3,deposit_amount=100)
    first=await repo.submit_deposit(booking_id,923,"telebirr",proof_file_id="file-first",max_attempts=2)
    assert isinstance(first,int)
    assert await repo.decide_deposit(first,823,False)==(923,booking_id)
    second=await repo.submit_deposit(booking_id,923,"telebirr",proof_file_id="file-second",max_attempts=2)
    assert isinstance(second,int)
    assert await repo.decide_deposit(second,823,False)==(923,booking_id)
    assert await repo.submit_deposit(booking_id,923,"telebirr",proof_file_id="file-third",max_attempts=2)=="attempt_limit"

async def test_expired_unpaid_booking_releases_slot_but_verification_does_not(repo):
    def payload(user_id,slot):
        return {"user_id":user_id,"request_id":str(uuid.uuid4()),"service":"shop_with_me","device_type":"phone","device_plan":"single",
            "area":"Bole","slot_id":slot,"slot_label":"test time","slot_starts_at":datetime.now(timezone.utc)+timedelta(days=2),
            "phone":"+251911111120","price":1200}
    expired_id,_=await repo.create_booking(payload(904,"expired-slot"),capacity=1,deposit_amount=150)
    verifying_id,_=await repo.create_booking(payload(905,"verifying-slot"),capacity=1,deposit_amount=150)
    payment_id=await repo.submit_deposit(verifying_id,905,"bank","DEP-WAITING")
    assert isinstance(payment_id,int)
    async with repo.pool.acquire() as conn:
        await conn.execute("UPDATE bookings SET deposit_deadline=now()-interval '1 second' WHERE id=$1",expired_id)
        await conn.execute("UPDATE bookings SET deposit_deadline=now()-interval '1 second' WHERE id=$1",verifying_id)
    expired=await repo.expire_unpaid_bookings()
    assert any(row["id"]==expired_id for row in expired)
    assert not any(row["id"]==verifying_id for row in expired)
    assert (await repo.get_booking(expired_id))["status"]=="cancelled"
    assert (await repo.get_booking(verifying_id))["status"]=="awaiting_verification"
    assert await repo.free_slots(["expired-slot"],capacity=1)=={"expired-slot"}
    assert await repo.free_slots(["verifying-slot"],capacity=1)==set()

async def test_team_cancellation_marks_refund_due_but_client_cancellation_keeps_deposit(repo):
    start=datetime.now(timezone.utc)+timedelta(days=2)
    async def paid_booking(user_id,slot,reference):
        data={"user_id":user_id,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"phone","device_plan":"single",
              "area":"Bole","slot_id":slot,"slot_label":"test time","slot_starts_at":start,"phone":"+251911111121","price":500}
        bid,_=await repo.create_booking(data,capacity=3,deposit_amount=100)
        pid=await repo.submit_deposit(bid,user_id,"telebirr",reference)
        await repo.decide_deposit(pid,814,True,reference=f"ACCOUNT-{reference}")
        return bid
    team_cancelled=await paid_booking(906,"refund-slot-1","DEP-REFUND-1")
    client_cancelled=await paid_booking(907,"refund-slot-2","DEP-REFUND-2")
    assert await repo.claim(team_cancelled,815,"Assigned") == "claimed"
    assert await repo.update_status(team_cancelled,815,"cancelled")
    assert await repo.refund_amount_due(team_cancelled)==100
    assert await repo.mark_refunded(team_cancelled,816)==100
    assert await repo.refund_amount_due(team_cancelled)==0
    assert await repo.cancel_booking(client_cancelled,907)
    assert await repo.refund_amount_due(client_cancelled)==0

async def test_reschedule_once_keeps_deposit_clears_worker_and_enforces_24_hours(repo):
    old_start=datetime.now(timezone.utc)+timedelta(days=3)
    payload={"user_id":908,"request_id":str(uuid.uuid4()),"service":"check_device","device_type":"phone","device_plan":"single",
        "area":"Bole","slot_id":"old-reschedule-slot","slot_label":"old time","slot_starts_at":old_start,
        "phone":"+251911111122","price":500}
    booking_id,_=await repo.create_booking(payload,capacity=3,deposit_amount=100)
    deposit_id=await repo.submit_deposit(booking_id,908,"bank","DEP-RESCHEDULE")
    await repo.decide_deposit(deposit_id,817,True,reference="ACCOUNT-RESCHEDULE")
    assert await repo.claim(booking_id,818,"Worker") == "claimed"
    result=await repo.reschedule_booking(booking_id,908,"old-reschedule-slot",old_start,"new-reschedule-slot","new time",
        datetime.now(timezone.utc)+timedelta(days=4),3,24)
    assert result=="moved"
    row=await repo.get_booking(booking_id)
    assert row["slot_id"]=="new-reschedule-slot" and row["status"]=="pending"
    assert row["assigned_user_id"] is None and row["rescheduled"] is True
    assert await repo.balance_due_for_worker(booking_id,818) is None
    assert await repo.pool.fetchval("SELECT COUNT(*) FROM payments WHERE booking_id=$1 AND payment_type='deposit' AND status='verified'",booking_id)==1
    assert await repo.reschedule_booking(booking_id,908,"new-reschedule-slot",row["slot_starts_at"],"third-slot","third time",
        datetime.now(timezone.utc)+timedelta(days=5),3,24)=="already_rescheduled"

async def test_reschedule_is_rejected_inside_24_hour_window(repo):
    old_start=datetime.now(timezone.utc)+timedelta(hours=23)
    payload={"user_id":909,"request_id":str(uuid.uuid4()),"service":"shop_with_me","device_type":"laptop","area":"Bole",
        "slot_id":"late-reschedule-slot","slot_label":"old time","slot_starts_at":old_start,"phone":"+251911111123","price":1200}
    booking_id,_=await repo.create_booking(payload)
    result=await repo.reschedule_booking(booking_id,909,"late-reschedule-slot",old_start,"later-slot","new time",
        datetime.now(timezone.utc)+timedelta(days=3),3,24)
    assert result=="too_late"
    assert (await repo.get_booking(booking_id))["slot_id"]=="late-reschedule-slot"

async def test_schema_upgrade_preserves_existing_bookings_and_payments():
    dsn=os.getenv("DATABASE_TEST_URL")
    if not dsn: pytest.skip("Set DATABASE_TEST_URL to run PostgreSQL integration tests")
    schema="upgrade_"+uuid.uuid4().hex
    admin=await asyncpg.connect(dsn)
    await admin.execute(f'CREATE SCHEMA "{schema}"')
    pool=await asyncpg.create_pool(dsn,server_settings={"search_path":schema})
    try:
        async with pool.acquire() as conn:
            await conn.execute("""CREATE TABLE users(telegram_id BIGINT PRIMARY KEY,language TEXT NOT NULL DEFAULT 'en',display_name TEXT,updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
                CREATE TABLE bookings(id BIGSERIAL PRIMARY KEY,request_id UUID,user_id BIGINT REFERENCES users(telegram_id),service TEXT,device_type TEXT,device_plan TEXT NOT NULL DEFAULT 'single',area TEXT,slot_id TEXT,slot_label TEXT,phone TEXT,price INTEGER,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','assigned','done','cancelled','no_show')),assigned_user_id BIGINT,assigned_name TEXT,created_at TIMESTAMPTZ NOT NULL DEFAULT now(),updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
                CREATE TABLE payments(id BIGSERIAL PRIMARY KEY,booking_id BIGINT REFERENCES bookings(id),payment_type TEXT,amount INTEGER,method TEXT,reference TEXT,status TEXT NOT NULL DEFAULT 'verified',worker_id BIGINT,paid_at TIMESTAMPTZ,created_at TIMESTAMPTZ NOT NULL DEFAULT now(),processed_at TIMESTAMPTZ);
                INSERT INTO users(telegram_id,display_name) VALUES(9901,'Existing client');
                INSERT INTO bookings(user_id,service,device_type,area,slot_id,slot_label,phone,price,status) VALUES(9901,'check_device','phone','Bole','old-am','old time','+251911111199',500,'pending') RETURNING id""")
            booking_id=await conn.fetchval("SELECT id FROM bookings WHERE user_id=9901")
            await conn.execute("INSERT INTO payments(booking_id,payment_type,amount,method,reference,status,worker_id,paid_at) VALUES($1,'deposit',100,'telebirr','OLD-REF','verified',811,now())",booking_id)
            await conn.execute(__import__('pathlib').Path('app/schema.sql').read_text())
            booking=await conn.fetchrow("SELECT * FROM bookings WHERE id=$1",booking_id)
            payment=await conn.fetchrow("SELECT * FROM payments WHERE booking_id=$1",booking_id)
            assert booking["status"]=="pending" and booking["price"]==500 and booking["device_plan"]=="single"
            assert booking["deposit_required"]==0 and booking["rescheduled"] is False
            assert payment["reference"]=="OLD-REF" and payment["amount"]==100 and payment["refund_status"]=="none"
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()

async def test_ask_us_limit_is_three_messages_in_ten_minutes(repo):
    await repo.save_user(703)
    assert [await repo.consume_ask_quota(703) for _ in range(4)] == [True, True, True, False]
    async with repo.pool.acquire() as conn:
        await conn.execute("UPDATE ask_us_limits SET window_started=now()-interval '11 minutes' WHERE user_id=703")
    assert await repo.consume_ask_quota(703)

async def test_stats_use_addis_ababa_day_and_seven_day_windows_without_message_content(repo):
    local = ZoneInfo("Africa/Addis_Ababa")
    now = datetime(2026, 10, 5, 0, 15, tzinfo=local)
    for user_id in (9911, 9912, 9913, 9914):
        await repo.record_user_seen(user_id)
    async with repo.pool.acquire() as conn:
        await conn.execute("UPDATE users SET created_at=$2,last_seen_at=$3 WHERE telegram_id=$1", 9911,
                           now - timedelta(hours=2), now - timedelta(minutes=10))
        await conn.execute("UPDATE users SET created_at=$2,last_seen_at=$3 WHERE telegram_id=$1", 9912,
                           now - timedelta(days=9), now - timedelta(days=5))
        await conn.execute("UPDATE users SET created_at=$2,last_seen_at=NULL WHERE telegram_id=$1", 9913,
                           now - timedelta(days=2))
        await conn.execute("UPDATE users SET created_at=$2,last_seen_at=$3 WHERE telegram_id=$1", 9914,
                           now - timedelta(days=10), now - timedelta(days=8))
        await conn.execute("INSERT INTO user_events(user_id,event_type,created_at) VALUES(9911,'booking_started',$1)",
                           now - timedelta(hours=1))
        await conn.execute("INSERT INTO user_events(user_id,event_type,created_at) VALUES(9912,'booking_started',$1)",
                           now - timedelta(days=8))

    async def booking(user_id, slot, status):
        booking_id, _ = await repo.create_booking({
            "user_id": user_id, "request_id": str(uuid.uuid4()), "service": "check_device",
            "device_type": "phone", "area": "Bole", "slot_id": slot, "slot_label": "time",
            "phone": "+251911111111", "price": 500,
        })
        async with repo.pool.acquire() as conn:
            await conn.execute("UPDATE bookings SET status=$2 WHERE id=$1", booking_id, status)

    await booking(9911, "stats-done", "done")
    await booking(9912, "stats-assigned", "assigned")
    await booking(9913, "stats-cancelled", "cancelled")

    stats = await repo.stats(now)
    assert stats == {
        "total_users": 4, "active_today": 1, "active_7d": 2, "new_users_7d": 2,
        "booking_started_7d": 1, "confirmed": 2, "completed": 1, "cancelled": 1,
    }
    async with repo.pool.acquire() as conn:
        columns = await conn.fetch("""SELECT column_name FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='user_events'""")
    assert {row["column_name"] for row in columns} == {"id", "user_id", "event_type", "created_at"}
