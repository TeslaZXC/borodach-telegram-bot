"""Сквозной тест диалога с ботом: апдейты проходят через настоящий Dispatcher aiogram,
а запросы к Telegram перехватывает фейковая сессия (сеть не нужна)."""
import os
from datetime import datetime, timedelta
from itertools import count

os.environ["BOT_TOKEN"] = ""

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendLocation, SendMessage
from aiogram.types import CallbackQuery, Chat, Contact, InlineKeyboardMarkup, Message, Update, User

from app import services as svc
from app.bot import keyboards as kb
from app.bot.handlers import router
from app.db import db
from app.seed import seed

USER = User(id=5550001, is_bot=False, first_name="Олег", username="oleg_test")
CHAT = Chat(id=USER.id, type="private")
_ids = count(1)


class FakeSession(BaseSession):
    """Записывает все вызовы Bot API и возвращает правдоподобные ответы."""

    def __init__(self):
        super().__init__()
        self.calls = []

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, (SendMessage, SendLocation, EditMessageText)):
            markup = getattr(method, "reply_markup", None)
            return Message(message_id=next(_ids), date=datetime.now(), chat=CHAT, text=getattr(method, "text", None),
                           reply_markup=markup if isinstance(markup, InlineKeyboardMarkup) else None)
        if isinstance(method, AnswerCallbackQuery):
            return True
        return True

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass

    def texts(self):
        return [c.text for c in self.calls if isinstance(c, (SendMessage, EditMessageText))]

    def last_markup(self):
        return next(c.reply_markup for c in reversed(self.calls)
                    if isinstance(getattr(c, "reply_markup", None), InlineKeyboardMarkup))


# Роутер можно подключить только к одному диспетчеру — создаём его один раз на модуль
DP = Dispatcher(storage=MemoryStorage())
DP.include_router(router)


@pytest.fixture
async def env():
    await db.connect(":memory:")
    try:
        await seed()
        await db.run("DELETE FROM bookings")
        session = FakeSession()
        yield Bot("123456:TEST-TOKEN", session=session), DP, session
    finally:
        await db.close()


def msg(text=None, contact=None):
    return Update(update_id=next(_ids), message=Message(
        message_id=next(_ids), date=datetime.now(), chat=CHAT, from_user=USER, text=text, contact=contact))


def press(data: str):
    bot_msg = Message(message_id=next(_ids), date=datetime.now(), chat=CHAT, text="...")
    return Update(update_id=next(_ids), callback_query=CallbackQuery(
        id=str(next(_ids)), from_user=USER, chat_instance="ci", data=data, message=bot_msg))


def buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


async def test_full_booking_dialog(env):
    bot, dp, s = env
    await dp.feed_update(bot, msg("/start"))
    assert "Олег" in s.texts()[-1]

    await dp.feed_update(bot, msg(kb.BTN_BOOK))
    assert "Выберите услугу" in s.texts()[-1]
    service_btn = buttons(s.last_markup())[0]  # «Мужская стрижка»

    await dp.feed_update(bot, press(service_btn.callback_data))
    assert "Выберите мастера" in s.texts()[-1]
    master_btn = next(b for b in buttons(s.last_markup()) if "Артём" in b.text)

    await dp.feed_update(bot, press(master_btn.callback_data))
    assert "Выберите дату" in s.texts()[-1]
    date_btn = next(b for b in buttons(s.last_markup()) if b.text not in ("Сегодня", "⬅️ Назад"))

    await dp.feed_update(bot, press(date_btn.callback_data))
    assert "Выберите время" in s.texts()[-1]
    time_btn = buttons(s.last_markup())[0]

    await dp.feed_update(bot, press(time_btn.callback_data))
    assert "Проверьте запись" in s.texts()[-1] and "Артём" in s.texts()[-1]
    ok_btn = buttons(s.last_markup())[0]

    await dp.feed_update(bot, press(ok_btn.callback_data))
    assert "номер телефона" in " ".join(s.texts()[-2:])

    # чужой контакт не принимается
    await dp.feed_update(bot, msg(contact=Contact(phone_number="+70000000000", first_name="X", user_id=999)))
    assert "свой номер" in s.texts()[-1]

    await dp.feed_update(bot, msg(contact=Contact(phone_number="+79991234567", first_name="Олег", user_id=USER.id)))
    assert "Вы записаны" in s.texts()[-1]

    client = await db.one("SELECT * FROM clients WHERE tg_id = ?", USER.id)
    assert client["phone"] == "+79991234567"
    booking = (await svc.client_upcoming(client["id"]))[0]
    assert booking["master"] == "Артём" and booking["starts_at"].endswith(time_btn.text)

    # «Мои записи» → отмена
    await dp.feed_update(bot, msg(kb.BTN_MY))
    assert "Ваши записи" in s.texts()[-1]
    cancel_btn = buttons(s.last_markup())[0]
    await dp.feed_update(bot, press(cancel_btn.callback_data))
    yes_btn = buttons(s.last_markup())[0]
    await dp.feed_update(bot, press(yes_btn.callback_data))
    assert "Запись отменена" in s.texts()[-1]
    assert await svc.client_upcoming(client["id"]) == []


async def test_second_booking_skips_phone_step(env):
    bot, dp, s = env
    c = await svc.upsert_client(USER.id, USER.username, USER.first_name)
    await svc.set_client_phone(c["id"], "+79990000000")
    day = svc.now().date() + timedelta(days=1)
    while not svc.works_on(await svc.get_master(1), day):
        day += timedelta(days=1)
    data = kb.Book(step="ok", sid=1, mid=1, d=day.strftime("%Y%m%d"), t="1500").pack()
    await dp.feed_update(bot, press(data))
    assert "Вы записаны" in s.texts()[-1]


async def test_foreign_booking_cannot_be_cancelled_via_callback(env):
    bot, dp, s = env
    other = await svc.upsert_client(42, "other", "Другой")
    day = svc.now().date() + timedelta(days=2)
    while not svc.works_on(await svc.get_master(1), day):
        day += timedelta(days=1)
    b = await svc.create_booking(other["id"], 1, day, "16:00", master_id=1)
    await dp.feed_update(bot, press(kb.MyBk(action="yes", bid=b["id"]).pack()))
    answer = next(c for c in reversed(s.calls) if isinstance(c, AnswerCallbackQuery))
    assert answer.text == "Запись не найдена"
    assert (await svc.get_booking(b["id"]))["status"] == "booked"


async def test_prices_and_unknown_text(env):
    bot, dp, s = env
    await dp.feed_update(bot, msg(kb.BTN_PRICES))
    assert "Мужская стрижка" in s.texts()[-1]
    await dp.feed_update(bot, msg("абракадабра"))
    assert "Не понял" in s.texts()[-1]
