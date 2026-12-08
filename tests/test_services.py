"""Тесты бизнес-логики записи (общей для бота и админки)."""
import os
from datetime import timedelta

os.environ["BOT_TOKEN"] = ""  # тесты никогда не ходят в Telegram

import pytest

from app import services as svc
from app.db import db
from app.seed import seed


@pytest.fixture(autouse=True)
async def database():
    await db.connect(":memory:")
    await seed()
    await db.run("DELETE FROM bookings")  # чистое расписание для предсказуемых тестов
    yield
    await db.close()


async def next_workday(master_id: int):
    master = await svc.get_master(master_id)
    d = svc.now().date() + timedelta(days=2)
    while not svc.works_on(master, d):
        d += timedelta(days=1)
    return d


async def client(tg_id: int = 111, name: str = "Тест"):
    return await svc.upsert_client(tg_id, "tester", name)


async def test_slots_respect_working_hours_and_duration():
    day = await next_workday(1)
    service = (await svc.list_services())[0]  # 60 минут
    slots = await svc.free_slots(service["id"], day, master_id=1)
    master = await svc.get_master(1)
    assert next(iter(slots)) == master["work_start"]
    # последняя запись на час должна закончиться не позже конца смены
    assert list(slots)[-1] == "20:00"


async def test_booking_blocks_overlapping_slots():
    day = await next_workday(1)
    c = await client()
    service = (await svc.list_services())[0]
    b = await svc.create_booking(c["id"], service["id"], day, "12:00", master_id=1)
    assert b["master_id"] == 1 and b["starts_at"].endswith("12:00") and b["ends_at"].endswith("13:00")
    slots = await svc.free_slots(service["id"], day, master_id=1)
    for t in ("11:30", "12:00", "12:30"):
        assert t not in slots
    assert "11:00" in slots and "13:00" in slots


async def test_double_booking_is_impossible():
    day = await next_workday(1)
    a, b = await client(1, "A"), await client(2, "B")
    sid = (await svc.list_services())[0]["id"]
    await svc.create_booking(a["id"], sid, day, "15:00", master_id=1)
    with pytest.raises(svc.BookingError, match="заняли"):
        await svc.create_booking(b["id"], sid, day, "15:00", master_id=1)


async def test_any_master_gets_assigned_to_free_one():
    day = await next_workday(1)
    sid = (await svc.list_services())[0]["id"]
    slots = await svc.free_slots(sid, day)
    time_hm = next(t for t, masters in slots.items() if len(masters) >= 2)
    first = await svc.create_booking((await client(1))["id"], sid, day, time_hm)
    second = await svc.create_booking((await client(2))["id"], sid, day, time_hm)
    assert first["master_id"] != second["master_id"]


async def test_active_bookings_limit():
    day = await next_workday(1)
    c = await client()
    sid = (await svc.list_services())[1]["id"]  # 30 минут
    for t in ("12:00", "13:00", "14:00"):
        await svc.create_booking(c["id"], sid, day, t, master_id=1)
    with pytest.raises(svc.BookingError, match="3 активные"):
        await svc.create_booking(c["id"], sid, day, "15:00", master_id=1)


async def test_blocked_client_cannot_book():
    day = await next_workday(1)
    c = await client()
    await db.run("UPDATE clients SET is_blocked = 1 WHERE id = ?", c["id"])
    with pytest.raises(svc.BookingError, match="недоступна"):
        await svc.create_booking(c["id"], (await svc.list_services())[0]["id"], day, "12:00", master_id=1)


async def test_client_cannot_cancel_foreign_booking():
    day = await next_workday(1)
    owner, other = await client(1), await client(2)
    b = await svc.create_booking(owner["id"], (await svc.list_services())[0]["id"], day, "12:00", master_id=1)
    with pytest.raises(svc.BookingError, match="не найдена"):
        await svc.cancel_booking(b["id"], by="client", client_id=other["id"])
    cancelled = await svc.cancel_booking(b["id"], by="client", client_id=owner["id"])
    assert cancelled["status"] == "cancelled"
    # после отмены слот снова свободен
    assert "12:00" in await svc.free_slots(b["service_id"], day, master_id=1)


async def test_past_and_too_close_slots_are_hidden():
    today = svc.now().date()
    sid = (await svc.list_services())[0]["id"]
    limit = (svc.now() + timedelta(minutes=30)).strftime("%H:%M")
    for t in await svc.free_slots(sid, today):
        assert t >= limit


async def test_reminders_are_due_two_hours_before():
    c = await client()
    start = svc.now() + timedelta(minutes=90)
    await db.run("INSERT INTO bookings (client_id, master_id, service_id, starts_at, ends_at, price) VALUES (?, 1, 1, ?, ?, 100)",
                 c["id"], start.strftime(svc.FMT), (start + timedelta(hours=1)).strftime(svc.FMT))
    due = await svc.due_reminders()
    assert len(due) == 1
    await svc.mark_reminded(due[0]["id"])
    assert await svc.due_reminders() == []
