from datetime import datetime
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from .. import services as svc
from ..config import SHOP, settings
from . import keyboards as kb
from .runtime import notify_admins

router = Router(name="client")


class Flow(StatesGroup):
    waiting_phone = State()


async def _client(user) -> dict:
    return await svc.upsert_client(user.id, user.username, user.first_name or "")


def _summary(service: dict, master_name: str, d: str, t: str) -> str:
    day = datetime.strptime(d, "%Y%m%d").date()
    return (f"{service['emoji']} <b>{escape(service['name'])}</b>\n"
            f"🧔 Мастер: <b>{escape(master_name)}</b>\n"
            f"📅 {svc.human_date(day)}, <b>{t[:2]}:{t[2:]}</b>\n"
            f"⏱ {service['duration_min']} мин · 💰 {svc.rub(service['price'])}")


def _booked_text(b: dict) -> str:
    return (f"🎉 <b>Вы записаны!</b>\n\n{b['service_emoji']} {escape(b['service'])}\n"
            f"🧔 Мастер: {escape(b['master'])}\n📅 {svc.human_dt(b['starts_at'])}\n💰 {svc.rub(b['price'])}\n\n"
            f"📍 {SHOP['address']}\nНапомним за {settings.reminder_before_min // 60} часа до визита. "
            f"Отменить запись можно в разделе «{kb.BTN_MY}».")


# ---------- Главное меню ----------
@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    client = await _client(message.from_user)
    await message.answer(
        f"Привет, {escape(client['first_name'] or 'друг')}! 👋\n\n"
        f"Это бот <b>{SHOP['name']}</b>. Здесь можно за минуту записаться на стрижку, "
        f"посмотреть цены и управлять своими записями.",
        reply_markup=kb.main_menu(),
    )


@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    await message.answer("Команды:\n/start — главное меню\n/book — записаться\n/my — мои записи\n/prices — услуги и цены",
                         reply_markup=kb.main_menu())


@router.message(F.text == kb.BTN_PRICES)
@router.message(Command("prices"))
async def prices(message: Message) -> None:
    lines = [f"{s['emoji']} <b>{escape(s['name'])}</b> — {svc.rub(s['price'])}\n<i>{escape(s['description'])}, {s['duration_min']} мин</i>"
             for s in await svc.list_services()]
    await message.answer("💈 <b>Услуги и цены</b>\n\n" + "\n\n".join(lines))


@router.message(F.text == kb.BTN_MASTERS)
async def masters(message: Message) -> None:
    lines = [f"{m['emoji']} <b>{escape(m['name'])}</b> · {escape(m['title'])}, стаж {m['experience_years']} лет\n{escape(m['bio'])}"
             for m in await svc.list_masters()]
    await message.answer("🧔 <b>Наши мастера</b>\n\n" + "\n\n".join(lines))


@router.message(F.text == kb.BTN_CONTACTS)
async def contacts(message: Message) -> None:
    await message.answer_location(SHOP["lat"], SHOP["lon"])
    await message.answer(f"📍 <b>{SHOP['name']}</b>\n{SHOP['address']}\n🕙 {SHOP['hours']}\n📞 {SHOP['phone']}")


# ---------- Запись ----------
@router.message(F.text == kb.BTN_BOOK)
@router.message(Command("book"))
async def book_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    client = await _client(message.from_user)
    if client["is_blocked"]:
        await message.answer("Онлайн-запись для вас недоступна. Позвоните нам: " + SHOP["phone"])
        return
    await message.answer("Шаг 1 из 4. <b>Выберите услугу:</b>", reply_markup=kb.services_kb(await svc.list_services()))


@router.callback_query(kb.Book.filter())
async def book_flow(call: CallbackQuery, callback_data: kb.Book, state: FSMContext) -> None:
    cb = callback_data
    msg = call.message
    if cb.step == "close":
        await msg.edit_text("Запись отменена. Возвращайтесь, когда будет удобно 🙂")
    elif cb.step == "start":
        await msg.edit_text("Шаг 1 из 4. <b>Выберите услугу:</b>", reply_markup=kb.services_kb(await svc.list_services()))
    elif cb.step == "svc":
        service = await svc.get_service(cb.sid)
        if not service or not service["is_active"]:
            await call.answer("Услуга недоступна", show_alert=True)
            return
        await msg.edit_text(f"{service['emoji']} {escape(service['name'])}\n\nШаг 2 из 4. <b>Выберите мастера:</b>",
                            reply_markup=kb.masters_kb(cb.sid, await svc.list_masters()))
    elif cb.step == "mst":
        dates = await svc.available_dates()
        if cb.mid:
            master = await svc.get_master(cb.mid)
            dates = [d for d in dates if master and svc.works_on(master, d)]
        await msg.edit_text("Шаг 3 из 4. <b>Выберите дату:</b>", reply_markup=kb.dates_kb(cb.sid, cb.mid, dates))
    elif cb.step == "day":
        day = datetime.strptime(cb.d, "%Y%m%d").date()
        slots = await svc.free_slots(cb.sid, day, cb.mid or None)
        if not slots:
            await call.answer("На этот день свободного времени нет — выберите другую дату", show_alert=True)
            return
        await msg.edit_text(f"📅 {svc.human_date(day)}\n\nШаг 4 из 4. <b>Выберите время:</b>",
                            reply_markup=kb.slots_kb(cb.sid, cb.mid, cb.d, list(slots)))
    elif cb.step == "time":
        service = await svc.get_service(cb.sid)
        master_name = (await svc.get_master(cb.mid))["name"] if cb.mid else "любой свободный"
        await msg.edit_text("Проверьте запись:\n\n" + _summary(service, master_name, cb.d, cb.t),
                            reply_markup=kb.confirm_kb(cb))
    elif cb.step == "ok":
        client = await _client(call.from_user)
        if not client["phone"]:
            await state.set_state(Flow.waiting_phone)
            await state.update_data(sid=cb.sid, mid=cb.mid, d=cb.d, t=cb.t)
            await msg.edit_text("Почти готово! Осталось оставить номер телефона, чтобы мастер мог связаться с вами.")
            await msg.answer("Нажмите кнопку ниже 👇", reply_markup=kb.request_phone())
        else:
            await _finish_booking(msg, client, cb.sid, cb.mid, cb.d, cb.t, edit=True)
    await call.answer()


async def _finish_booking(msg: Message, client: dict, sid: int, mid: int, d: str, t: str, edit: bool = False) -> None:
    try:
        b = await svc.create_booking(client["id"], sid, datetime.strptime(d, "%Y%m%d").date(), f"{t[:2]}:{t[2:]}", mid or None)
    except svc.BookingError as e:
        text = f"⚠️ {e}"
        await (msg.edit_text(text) if edit else msg.answer(text, reply_markup=kb.main_menu()))
        return
    if edit:
        await msg.edit_text(_booked_text(b))
    else:
        await msg.answer(_booked_text(b), reply_markup=kb.main_menu())
    who = f"@{b['username']}" if b["username"] else escape(b["first_name"])
    await notify_admins(f"🆕 <b>Новая запись #{b['id']}</b>\n{escape(b['service'])} · {escape(b['master'])}\n"
                        f"📅 {svc.human_dt(b['starts_at'])}\n👤 {who}, {escape(b['phone'] or '')}")


@router.message(Flow.waiting_phone, F.contact)
async def got_phone(message: Message, state: FSMContext) -> None:
    if message.contact.user_id != message.from_user.id:
        await message.answer("Пожалуйста, отправьте свой номер кнопкой ниже.", reply_markup=kb.request_phone())
        return
    client = await _client(message.from_user)
    await svc.set_client_phone(client["id"], message.contact.phone_number)
    data = await state.get_data()
    await state.clear()
    client["phone"] = message.contact.phone_number
    await _finish_booking(message, client, data["sid"], data["mid"], data["d"], data["t"])


@router.message(Flow.waiting_phone)
async def phone_other(message: Message, state: FSMContext) -> None:
    if message.text == "Отмена":
        await state.clear()
        await message.answer("Запись отменена.", reply_markup=kb.main_menu())
        return
    await message.answer("Нажмите «📱 Отправить номер» — так мы получим корректный номер.", reply_markup=kb.request_phone())


# ---------- Мои записи ----------
@router.message(F.text == kb.BTN_MY)
@router.message(Command("my"))
async def my_bookings(message: Message) -> None:
    client = await _client(message.from_user)
    items = await svc.client_upcoming(client["id"])
    if not items:
        await message.answer("У вас нет предстоящих записей. Нажмите «✂️ Записаться», чтобы выбрать время.")
        return
    text = "📋 <b>Ваши записи</b>\n\n" + "\n\n".join(
        f"{b['service_emoji']} <b>{escape(b['service'])}</b>\n📅 {svc.human_dt(b['starts_at'])}\n🧔 {escape(b['master'])} · {svc.rub(b['price'])}"
        for b in items)
    await message.answer(text, reply_markup=kb.my_bookings_kb(items))


@router.callback_query(kb.MyBk.filter())
async def my_booking_action(call: CallbackQuery, callback_data: kb.MyBk) -> None:
    client = await _client(call.from_user)
    b = await svc.get_booking(callback_data.bid)
    if not b or b["client_id"] != client["id"]:
        await call.answer("Запись не найдена", show_alert=True)
        return
    if callback_data.action == "ask":
        await call.message.answer(f"Отменить запись на {svc.human_dt(b['starts_at'])} ({escape(b['service'])})?",
                                  reply_markup=kb.cancel_confirm_kb(b["id"]))
    elif callback_data.action == "keep":
        await call.message.edit_text("Хорошо, запись сохранена 👍")
    elif callback_data.action == "yes":
        try:
            await svc.cancel_booking(b["id"], by="client", client_id=client["id"])
        except svc.BookingError as e:
            await call.answer(str(e), show_alert=True)
            return
        await call.message.edit_text("Запись отменена. Будем рады видеть вас в другой раз!")
        await notify_admins(f"❌ Клиент отменил запись #{b['id']}: {escape(b['service'])}, {svc.human_dt(b['starts_at'])}")
    await call.answer()


# ---------- Для администраторов ----------
@router.message(Command("today"))
async def admin_today(message: Message) -> None:
    if message.from_user.id not in settings.admin_tg_ids:
        return
    from ..db import db
    rows = await db.all(
        """SELECT b.starts_at, s.name AS service, m.name AS master, c.first_name, c.phone FROM bookings b
           JOIN services s ON s.id = b.service_id JOIN masters m ON m.id = b.master_id JOIN clients c ON c.id = b.client_id
           WHERE b.status = 'booked' AND date(b.starts_at) = ? ORDER BY b.starts_at""", svc.now().date().isoformat())
    if not rows:
        await message.answer("Сегодня записей нет.")
        return
    await message.answer("📅 <b>Записи на сегодня</b>\n\n" + "\n".join(
        f"<b>{r['starts_at'][11:]}</b> {escape(r['master'])} — {escape(r['service'])}, {escape(r['first_name'])} {escape(r['phone'] or '')}"
        for r in rows))


@router.message()
async def fallback(message: Message) -> None:
    await message.answer("Не понял вас 🤔 Воспользуйтесь кнопками меню.", reply_markup=kb.main_menu())
