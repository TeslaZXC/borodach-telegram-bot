"""Демо-данные: услуги, мастера, клиенты и история записей — чтобы админка не была пустой."""
import random
from datetime import timedelta

from .db import db
from .services import FMT, now

SERVICES = [
    ("Мужская стрижка", "Консультация, мытьё головы, стрижка, укладка", 1800, 60, "✂️"),
    ("Стрижка машинкой", "Одна насадка, окантовка", 1000, 30, "🪒"),
    ("Моделирование бороды", "Форма, окантовка опасной бритвой, уход маслом", 1200, 30, "🧔"),
    ("Стрижка + борода", "Комплекс со скидкой", 2700, 90, "💈"),
    ("Королевское бритьё", "Горячие полотенца, опасная бритва, уходовая маска", 1600, 45, "👑"),
    ("Детская стрижка", "Для детей до 12 лет", 1100, 45, "🧒"),
    ("Камуфляж седины", "Тонирование волос или бороды", 1300, 30, "🎨"),
]

MASTERS = [
    ("Артём", "Топ-барбер", "Чемпион Moscow Barber Battle 2024. Классика и фейды.", 8, "🧔🏻", "10:00", "21:00", "12345"),
    ("Дмитрий", "Барбер", "Мастер бороды и королевского бритья.", 5, "👨🏽‍🦱", "10:00", "21:00", "34567"),
    ("Игорь", "Барбер", "Креативные стрижки, текстура, кроп.", 3, "👨🏼", "12:00", "21:00", "1256"),
]

CLIENT_NAMES = ["Алексей", "Максим", "Иван", "Никита", "Сергей", "Павел", "Андрей", "Егор", "Кирилл",
                "Роман", "Олег", "Виктор", "Глеб", "Тимур", "Денис", "Михаил"]


async def is_seeded() -> bool:
    return bool(await db.value("SELECT COUNT(*) FROM services"))


async def seed(force: bool = False) -> bool:
    if force:
        for t in ("bookings", "broadcasts", "clients", "services", "masters"):
            await db.run(f"DELETE FROM {t}")
        await db.run("DELETE FROM sqlite_sequence")
    if await is_seeded():
        return False

    for i, (name, desc, price, dur, emoji) in enumerate(SERVICES):
        await db.run("INSERT INTO services (name, description, price, duration_min, emoji, sort) VALUES (?, ?, ?, ?, ?, ?)",
                     name, desc, price, dur, emoji, i)
    for m in MASTERS:
        await db.run("INSERT INTO masters (name, title, bio, experience_years, emoji, work_start, work_end, work_days) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", *m)

    rnd = random.Random(7)
    # Демо-клиенты получают отрицательные tg_id, чтобы не пересечься с реальными пользователями Telegram
    client_ids = []
    for i, name in enumerate(CLIENT_NAMES):
        created = (now() - timedelta(days=rnd.randint(0, 60))).strftime("%Y-%m-%d %H:%M:%S")
        cid = await db.run("INSERT INTO clients (tg_id, username, first_name, phone, created_at) VALUES (?, ?, ?, ?, ?)",
                           -(1000 + i), f"demo_{i}", name, f"+7 9{rnd.randint(10, 99)} {rnd.randint(100, 999)}-"
                           f"{rnd.randint(10, 99)}-{rnd.randint(10, 99)}", created)
        client_ids.append(cid)

    services = await db.all("SELECT id, price, duration_min FROM services")
    masters = await db.all("SELECT * FROM masters")
    today = now().replace(hour=0, minute=0)
    for day_offset in range(-14, 6):
        day = today + timedelta(days=day_offset)
        for m in masters:
            if str(day.isoweekday()) not in m["work_days"]:
                continue
            h0, h1 = int(m["work_start"][:2]), int(m["work_end"][:2])
            t = day.replace(hour=h0)
            while t.hour < h1 - 1:
                s = rnd.choice(services)
                end = t + timedelta(minutes=s["duration_min"])
                fill = 0.55 if day_offset < 0 else 0.35 if day_offset == 0 else 0.25
                if end <= day.replace(hour=h1) and rnd.random() < fill:
                    if day_offset < 0 or (day_offset == 0 and t < now()):
                        status = rnd.choices(["completed", "cancelled", "no_show"], [85, 10, 5])[0]
                    else:
                        status = "booked"
                    await db.run(
                        "INSERT INTO bookings (client_id, master_id, service_id, starts_at, ends_at, price, status, "
                        "reminded, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
                        rnd.choice(client_ids), m["id"], s["id"], t.strftime(FMT), end.strftime(FMT), s["price"],
                        status, (t - timedelta(days=rnd.randint(1, 5))).strftime("%Y-%m-%d %H:%M:%S"))
                    t = end
                else:
                    t += timedelta(minutes=30)
    await db.run("INSERT INTO broadcasts (text, sent, failed, created_at) VALUES (?, ?, ?, ?)",
                 "🔥 Всю неделю скидка 20% на королевское бритьё! Записывайтесь в боте.", 14, 2,
                 (now() - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S"))
    return True
