"""Бизнес-логика записи: свободные слоты, создание и отмена записей, статистика.

Используется и ботом, и веб-админкой — вся логика в одном месте.
"""
import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import settings
from .db import db

FMT = "%Y-%m-%d %H:%M"
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
STATUS_LABELS = {"booked": "Записан", "completed": "Пришёл", "cancelled": "Отменена", "no_show": "Не пришёл"}

_booking_lock = asyncio.Lock()


class BookingError(Exception):
    """Ошибка, текст которой можно показать пользователю."""


def now() -> datetime:
    return datetime.now(settings.timezone).replace(tzinfo=None, second=0, microsecond=0)


def human_date(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"


def human_dt(s: str) -> str:
    dt = datetime.strptime(s, FMT)
    return f"{human_date(dt.date())} в {dt:%H:%M}"


def rub(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " ₽"


# ---------- Справочники ----------
async def list_services(active_only: bool = True) -> list[dict]:
    where = "WHERE is_active = 1" if active_only else ""
    return await db.all(f"SELECT * FROM services {where} ORDER BY sort, id")


async def list_masters(active_only: bool = True) -> list[dict]:
    where = "WHERE is_active = 1" if active_only else ""
    return await db.all(f"SELECT * FROM masters {where} ORDER BY id")


async def get_service(service_id: int) -> dict | None:
    return await db.one("SELECT * FROM services WHERE id = ?", service_id)


async def get_master(master_id: int) -> dict | None:
    return await db.one("SELECT * FROM masters WHERE id = ?", master_id)


# ---------- Клиенты ----------
async def upsert_client(tg_id: int, username: str | None, first_name: str) -> dict:
    await db.run(
        """INSERT INTO clients (tg_id, username, first_name) VALUES (?, ?, ?)
           ON CONFLICT(tg_id) DO UPDATE SET username = excluded.username, first_name = excluded.first_name,
                                            bot_blocked = 0""",
        tg_id, username, first_name or "",
    )
    return await db.one("SELECT * FROM clients WHERE tg_id = ?", tg_id)


async def set_client_phone(client_id: int, phone: str) -> None:
    await db.run("UPDATE clients SET phone = ? WHERE id = ?", phone[:32], client_id)


# ---------- Слоты ----------
def _parse_hm(day: date, hm: str) -> datetime:
    h, m = map(int, hm.split(":"))
    return datetime(day.year, day.month, day.day, h, m)


def works_on(master: dict, day: date) -> bool:
    return str(day.isoweekday()) in master["work_days"]


async def available_dates(days: int | None = None) -> list[date]:
    """Ближайшие даты, когда работает хотя бы один мастер."""
    masters = await list_masters()
    today = now().date()
    out = []
    for i in range(days or settings.booking_days_ahead):
        d = today + timedelta(days=i)
        if any(works_on(m, d) for m in masters):
            out.append(d)
    return out


async def free_slots(service_id: int, day: date, master_id: int | None = None) -> dict[str, list[int]]:
    """Свободные времена начала на дату: {'14:30': [id мастеров, у которых это время свободно]}."""
    service = await get_service(service_id)
    if not service or not service["is_active"]:
        return {}
    masters = await list_masters()
    if master_id is not None:
        masters = [m for m in masters if m["id"] == master_id]
    duration = timedelta(minutes=service["duration_min"])
    step = timedelta(minutes=settings.slot_step_min)
    earliest = now() + timedelta(minutes=settings.min_lead_min)
    day_start, day_end = day.strftime("%Y-%m-%d 00:00"), (day + timedelta(days=1)).strftime("%Y-%m-%d 00:00")

    result: dict[str, list[int]] = {}
    for m in masters:
        if not works_on(m, day):
            continue
        busy = [
            (datetime.strptime(b["starts_at"], FMT), datetime.strptime(b["ends_at"], FMT))
            for b in await db.all(
                "SELECT starts_at, ends_at FROM bookings WHERE master_id = ? AND status = 'booked' "
                "AND starts_at < ? AND ends_at > ?", m["id"], day_end, day_start)
        ]
        t, end = _parse_hm(day, m["work_start"]), _parse_hm(day, m["work_end"])
        while t + duration <= end:
            if t >= earliest and all(not (t < be and t + duration > bs) for bs, be in busy):
                result.setdefault(t.strftime("%H:%M"), []).append(m["id"])
            t += step
    return dict(sorted(result.items()))


async def create_booking(client_id: int, service_id: int, day: date, time_hm: str,
                         master_id: int | None = None, comment: str = "") -> dict:
    """Создаёт запись. Повторно проверяет слот под блокировкой — двойная запись невозможна."""
    client = await db.one("SELECT * FROM clients WHERE id = ?", client_id)
    if not client:
        raise BookingError("Клиент не найден")
    if client["is_blocked"]:
        raise BookingError("Онлайн-запись для вас недоступна. Позвоните нам, пожалуйста.")
    async with _booking_lock:
        active = await db.value(
            "SELECT COUNT(*) FROM bookings WHERE client_id = ? AND status = 'booked' AND starts_at >= ?",
            client_id, now().strftime(FMT))
        if active >= 3:
            raise BookingError("У вас уже 3 активные записи. Отмените одну из них, чтобы записаться снова.")
        slots = await free_slots(service_id, day, master_id)
        masters = slots.get(time_hm)
        if not masters:
            raise BookingError("Это время только что заняли 😔 Выберите, пожалуйста, другое.")
        chosen = master_id if master_id in masters else masters[0]
        service = await get_service(service_id)
        start = _parse_hm(day, time_hm)
        end = start + timedelta(minutes=service["duration_min"])
        booking_id = await db.run(
            "INSERT INTO bookings (client_id, master_id, service_id, starts_at, ends_at, price, comment) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            client_id, chosen, service_id, start.strftime(FMT), end.strftime(FMT), service["price"], comment[:300])
    return await get_booking(booking_id)


async def get_booking(booking_id: int) -> dict | None:
    return await db.one(
        """SELECT b.*, s.name AS service, s.emoji AS service_emoji, s.duration_min, m.name AS master,
                  c.tg_id, c.first_name, c.username, c.phone
           FROM bookings b JOIN services s ON s.id = b.service_id JOIN masters m ON m.id = b.master_id
           JOIN clients c ON c.id = b.client_id WHERE b.id = ?""", booking_id)


async def client_upcoming(client_id: int) -> list[dict]:
    return await db.all(
        """SELECT b.*, s.name AS service, s.emoji AS service_emoji, m.name AS master
           FROM bookings b JOIN services s ON s.id = b.service_id JOIN masters m ON m.id = b.master_id
           WHERE b.client_id = ? AND b.status = 'booked' AND b.starts_at >= ? ORDER BY b.starts_at""",
        client_id, now().strftime(FMT))


async def cancel_booking(booking_id: int, by: str, client_id: int | None = None) -> dict:
    booking = await get_booking(booking_id)
    if not booking or (client_id is not None and booking["client_id"] != client_id):
        raise BookingError("Запись не найдена")
    if booking["status"] != "booked":
        raise BookingError("Эта запись уже неактивна")
    if by == "client" and booking["starts_at"] < now().strftime(FMT):
        raise BookingError("Время записи уже прошло")
    await db.run("UPDATE bookings SET status = 'cancelled', cancelled_by = ? WHERE id = ?", by, booking_id)
    return await get_booking(booking_id)


async def set_status(booking_id: int, status: str) -> dict:
    if status not in STATUS_LABELS:
        raise BookingError("Неизвестный статус")
    if not await db.run("UPDATE bookings SET status = ?, cancelled_by = CASE WHEN ? = 'cancelled' THEN 'admin' END "
                        "WHERE id = ?", status, status, booking_id):
        raise BookingError("Запись не найдена")
    return await get_booking(booking_id)


async def due_reminders() -> list[dict]:
    """Записи, до начала которых осталось меньше reminder_before_min и напоминание ещё не отправлено."""
    n = now()
    return await db.all(
        """SELECT b.id, b.starts_at, s.name AS service, m.name AS master, c.tg_id
           FROM bookings b JOIN services s ON s.id = b.service_id JOIN masters m ON m.id = b.master_id
           JOIN clients c ON c.id = b.client_id
           WHERE b.status = 'booked' AND b.reminded = 0 AND b.starts_at > ? AND b.starts_at <= ? AND c.bot_blocked = 0""",
        n.strftime(FMT), (n + timedelta(minutes=settings.reminder_before_min)).strftime(FMT))


async def mark_reminded(booking_id: int) -> None:
    await db.run("UPDATE bookings SET reminded = 1 WHERE id = ?", booking_id)


# ---------- Статистика для админки ----------
@dataclass
class Stats:
    today_count: int
    today_revenue: int
    week_count: int
    week_revenue: int
    clients_total: int
    clients_new_week: int
    cancel_rate: int
    by_day: list[dict]
    by_master: list[dict]
    top_services: list[dict]


async def stats() -> Stats:
    n = now()
    today = n.strftime("%Y-%m-%d")
    week_ago = (n - timedelta(days=7)).strftime(FMT)
    t = await db.one("SELECT COUNT(*) AS c, COALESCE(SUM(price),0) AS r FROM bookings "
                     "WHERE status IN ('booked','completed') AND date(starts_at) = ?", today)
    w = await db.one("SELECT COUNT(*) AS c, COALESCE(SUM(price),0) AS r FROM bookings "
                     "WHERE status = 'completed' AND starts_at >= ?", week_ago)
    total = await db.value("SELECT COUNT(*) FROM bookings WHERE starts_at >= ? AND starts_at < ?", week_ago, n.strftime(FMT))
    cancelled = await db.value("SELECT COUNT(*) FROM bookings WHERE status IN ('cancelled','no_show') "
                               "AND starts_at >= ? AND starts_at < ?", week_ago, n.strftime(FMT))
    by_day = []
    for i in range(-6, 7):
        d = (n + timedelta(days=i)).date()
        row = await db.one("SELECT COUNT(*) AS c, COALESCE(SUM(price),0) AS r FROM bookings "
                           "WHERE status IN ('booked','completed') AND date(starts_at) = ?", d.isoformat())
        by_day.append({"date": d, "label": f"{WEEKDAYS[d.weekday()]} {d.day}", "count": row["c"],
                       "revenue": row["r"], "future": i > 0, "today": i == 0})
    by_master = await db.all(
        """SELECT m.name, m.emoji, COUNT(b.id) AS c, COALESCE(SUM(b.price),0) AS r FROM masters m
           LEFT JOIN bookings b ON b.master_id = m.id AND b.status = 'completed' AND b.starts_at >= ?
           WHERE m.is_active = 1 GROUP BY m.id ORDER BY r DESC""", (n - timedelta(days=30)).strftime(FMT))
    top_services = await db.all(
        """SELECT s.name, s.emoji, COUNT(b.id) AS c FROM services s JOIN bookings b ON b.service_id = s.id
           WHERE b.status IN ('booked','completed') AND b.starts_at >= ? GROUP BY s.id ORDER BY c DESC LIMIT 5""",
        (n - timedelta(days=30)).strftime(FMT))
    return Stats(
        today_count=t["c"], today_revenue=t["r"], week_count=w["c"], week_revenue=w["r"],
        clients_total=await db.value("SELECT COUNT(*) FROM clients"),
        clients_new_week=await db.value("SELECT COUNT(*) FROM clients WHERE created_at >= ?", week_ago),
        cancel_rate=round(cancelled * 100 / total) if total else 0,
        by_day=by_day, by_master=by_master, top_services=top_services,
    )
