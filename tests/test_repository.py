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
               "slot_id": "test-slot", "slot_label": "test time", "phone": "+251900000000", "price": 500}
    booking_id = await repo.create_booking(payload)
    assert booking_id is not None
    assert await repo.free_slots(["test-slot"]) == set()
    duplicate = await repo.create_booking({**payload, "user_id": 102})
    assert duplicate is None
    assert await repo.cancel_booking(booking_id, 101)
    assert await repo.free_slots(["test-slot"]) == {"test-slot"}
    replacement = await repo.create_booking({**payload, "user_id": 102})
    assert replacement is not None

async def test_only_one_team_member_can_claim_booking(repo):
    payload = {"user_id": 201, "service": "shop_with_me", "device_type": "laptop", "area": "Piazza",
               "slot_id": "claim-slot", "slot_label": "test time", "phone": "+251900000001", "price": 1200}
    booking_id = await repo.create_booking(payload)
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
    first = await repo.create_booking({**base, "slot_id": "history-slot-1"})
    second = await repo.create_booking({**base, "slot_id": "history-slot-2"})
    rows = await repo.user_bookings(401)
    assert {row["id"] for row in rows} == {first, second}

async def test_slot_capacity_is_three_and_each_worker_gets_one_booking(repo):
    base = {"service": "check_device", "device_type": "phone", "area": "Bole",
            "slot_id": "capacity-slot", "slot_label": "test time", "phone": "+251900000003", "price": 500}
    booking_ids = []
    for user_id in (501, 502, 503):
        booking_ids.append(await repo.create_booking({**base, "user_id": user_id}, capacity=3))
    assert all(booking_ids)
    assert await repo.create_booking({**base, "user_id": 504}, capacity=3) is None
    assert await repo.free_slots(["capacity-slot"], capacity=3) == set()

    assert await repo.claim(booking_ids[0], 601, "Worker 1")
    assert not await repo.claim(booking_ids[1], 601, "Worker 1")
    assert await repo.claim(booking_ids[1], 602, "Worker 2")
    assert await repo.claim(booking_ids[2], 603, "Worker 3")
    assert await repo.update_status(booking_ids[0], 601, "done")
    assert await repo.free_slots(["capacity-slot"], capacity=3) == {"capacity-slot"}
