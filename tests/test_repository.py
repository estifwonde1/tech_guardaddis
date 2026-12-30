import asyncio
import os
import uuid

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
    assert sorted([first, second]) == [False, True]
    row = await repo.get_booking(booking_id)
    assert row["status"] == "assigned"
    assert row["assigned_user_id"] in (301, 302)
    winner = row["assigned_user_id"]
    assert not await repo.update_status(booking_id, 999, "done")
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

    assert await repo.claim(booking_ids[0], 601, "Worker 1")
    assert not await repo.claim(booking_ids[1], 601, "Worker 1")
    assert await repo.claim(booking_ids[1], 602, "Worker 2")
    assert await repo.claim(booking_ids[2], 603, "Worker 3")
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

async def test_ask_us_limit_is_three_messages_in_ten_minutes(repo):
    await repo.save_user(703)
    assert [await repo.consume_ask_quota(703) for _ in range(4)] == [True, True, True, False]
    async with repo.pool.acquire() as conn:
        await conn.execute("UPDATE ask_us_limits SET window_started=now()-interval '11 minutes' WHERE user_id=703")
    assert await repo.consume_ask_quota(703)
