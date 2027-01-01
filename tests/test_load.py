import asyncio
import os
import time
import uuid

import asyncpg
import pytest

from app.db import Repository


pytestmark = pytest.mark.asyncio


@pytest.fixture
async def load_repo():
    dsn = os.getenv("DATABASE_TEST_URL")
    if not dsn:
        pytest.skip("Set DATABASE_TEST_URL to run PostgreSQL integration tests")
    schema = "load_" + uuid.uuid4().hex
    admin = await asyncpg.connect(dsn)
    await admin.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, server_settings={"search_path": schema}, max_size=10)
    try:
        from pathlib import Path

        async with pool.acquire() as conn:
            await conn.execute(Path("app/schema.sql").read_text())
        yield Repository(pool)
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()


async def run_together(calls):
    """Run all async call factories from one barrier and return value/time pairs."""
    gate = asyncio.Barrier(len(calls))

    async def timed_call(call):
        await gate.wait()
        started = time.perf_counter()
        value = await call()
        return value, (time.perf_counter() - started) * 1000

    settled = await asyncio.gather(*(timed_call(call) for call in calls), return_exceptions=True)
    errors = [result for result in settled if isinstance(result, BaseException)]
    assert not errors, f"Unhandled database call errors: {[repr(error) for error in errors]}"
    return settled


def assert_confirm_pair(pair):
    values = [value for value, _elapsed in pair]
    accepted = [value for value in values if isinstance(value, tuple)]
    if accepted:
        assert len(accepted) == 2
        assert accepted[0][0] == accepted[1][0]
        assert sum(created for _booking_id, created in accepted) == 1
    else:
        assert values == [None, None]
    return bool(accepted)


async def test_30_clients_double_confirm_capacity_and_concurrent_claim_load(load_repo):
    repo = load_repo
    booking_timings = []

    # Thirty clients send two concurrent taps with the same confirmation ID to
    # one slot. Only three distinct booking rows can be created.
    hot_slot = "load-hot-slot"
    hot_requests = []
    for index in range(30):
        payload = {
            "user_id": 10000 + index,
            "request_id": str(uuid.uuid4()),
            "service": "check_device",
            "device_type": "phone",
            "area": "Bole",
            "slot_id": hot_slot,
            "slot_label": "load test slot",
            "phone": "+251911000001",
            "price": 500,
        }
        hot_requests.append(payload)

    hot_calls = [
        lambda payload=payload: repo.create_booking(payload, capacity=3)
        for payload in hot_requests
        for _tap in range(2)
    ]
    hot_results = await run_together(hot_calls)
    booking_timings.extend(elapsed for _value, elapsed in hot_results)

    hot_accepts = [assert_confirm_pair(hot_results[i : i + 2]) for i in range(0, 60, 2)]
    assert sum(hot_accepts) == 3
    hot_count = await repo.pool.fetchval(
        "SELECT count(*) FROM bookings WHERE slot_id=$1 AND status IN ('pending','assigned')", hot_slot
    )
    assert hot_count == 3

    # Every client next double-confirms three different slots concurrently.
    # Exactly two request IDs per client may reserve a booking.
    clients = list(range(11000, 11030))
    limit_requests = []
    for client in clients:
        for attempt in range(3):
            limit_requests.append(
                {
                    "user_id": client,
                    "request_id": str(uuid.uuid4()),
                    "service": "shop_with_me",
                    "device_type": "laptop",
                    "area": "Piazza",
                    "slot_id": f"load-limit-{client}-{attempt}",
                    "slot_label": "load test slot",
                    "phone": "+251911000002",
                    "price": 1200,
                }
            )
    limit_calls = [
        lambda payload=payload: repo.create_booking(payload, capacity=3, active_limit=2)
        for payload in limit_requests
        for _tap in range(2)
    ]
    limit_results = await run_together(limit_calls)
    booking_timings.extend(elapsed for _value, elapsed in limit_results)

    accepted_requests = 0
    for request_index in range(len(limit_requests)):
        pair = limit_results[request_index * 2 : request_index * 2 + 2]
        values = [value for value, _elapsed in pair]
        if all(isinstance(value, tuple) for value in values):
            assert values[0][0] == values[1][0]
            assert sum(created for _booking_id, created in values) == 1
            accepted_requests += 1
        else:
            assert values == ["active_limit", "active_limit"]
    assert accepted_requests == len(clients) * 2

    per_client_counts = await repo.pool.fetch(
        """SELECT user_id, count(*) AS booking_count FROM bookings
           WHERE user_id=ANY($1::bigint[]) AND status IN ('pending','assigned') GROUP BY user_id""",
        clients,
    )
    assert len(per_client_counts) == len(clients)
    assert all(row["booking_count"] == 2 for row in per_client_counts)

    # Eight workers race across three pending bookings on one slot. Each
    # booking is claimed once and each winning worker gets only one booking.
    claim_slot = "load-claim-slot"
    claim_booking_ids = []
    for index in range(3):
        created = await repo.create_booking(
            {
                "user_id": 12000 + index,
                "request_id": str(uuid.uuid4()),
                "service": "check_device",
                "device_type": "tablet",
                "area": "Kazanchis",
                "slot_id": claim_slot,
                "slot_label": "load test slot",
                "phone": "+251911000003",
                "price": 500,
            },
            capacity=3,
        )
        assert isinstance(created, tuple)
        claim_booking_ids.append(created[0])

    worker_ids = list(range(13000, 13008))
    claim_calls = [
        lambda worker=worker, booking_id=booking_id: repo.claim(
            booking_id, worker, f"Load worker {worker}"
        )
        for worker in worker_ids
        for booking_id in claim_booking_ids
    ]
    claim_results = await run_together(claim_calls)
    claim_timings = [elapsed for _value, elapsed in claim_results]
    claim_values = [value for value, _elapsed in claim_results]
    assert claim_values.count("claimed") == 3
    assert claim_values.count("already_taken") + claim_values.count("worker_conflict") == 21

    assigned = await repo.pool.fetch(
        "SELECT id, assigned_user_id FROM bookings WHERE slot_id=$1 AND status='assigned'", claim_slot
    )
    assert {row["id"] for row in assigned} == set(claim_booking_ids)
    assert len({row["assigned_user_id"] for row in assigned}) == 3

    over_capacity = await repo.pool.fetch(
        """SELECT slot_id, count(*) AS booking_count FROM bookings
           WHERE status IN ('awaiting_verification','pending','assigned')
              OR (status='awaiting_deposit' AND deposit_deadline>now())
           GROUP BY slot_id HAVING count(*) > 3"""
    )
    assert not over_capacity

    all_timings = booking_timings + claim_timings
    print(
        "30-client concurrency load response times (ms): "
        f"booking avg={sum(booking_timings) / len(booking_timings):.2f}, "
        f"slowest={max(booking_timings):.2f}; "
        f"claim avg={sum(claim_timings) / len(claim_timings):.2f}, "
        f"slowest={max(claim_timings):.2f}; "
        f"combined avg={sum(all_timings) / len(all_timings):.2f}, "
        f"slowest={max(all_timings):.2f}"
    )
