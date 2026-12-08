from datetime import date

from aiogram.filters.callback_data import CallbackData
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .. import services as svc

BTN_BOOK = "✂️ Записаться"
BTN_MY = "📋 Мои записи"
BTN_PRICES = "💈 Услуги и цены"
BTN_MASTERS = "🧔 Мастера"
BTN_CONTACTS = "📍 Как добраться"


class Book(CallbackData, prefix="bk"):
    """Всё состояние мастера записи хранится прямо в callback_data — бот не теряет контекст после рестарта."""
    step: str
    sid: int = 0      # услуга
    mid: int = -1     # мастер: -1 ещё не выбран, 0 — любой
    d: str = ""       # дата YYYYMMDD
    t: str = ""       # время HHMM


class MyBk(CallbackData, prefix="my"):
    action: str       # ask | yes | keep
    bid: int


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_BOOK)],
            [KeyboardButton(text=BTN_MY), KeyboardButton(text=BTN_PRICES)],
            [KeyboardButton(text=BTN_MASTERS), KeyboardButton(text=BTN_CONTACTS)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Выберите действие",
    )


def request_phone() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Отправить номер", request_contact=True)], [KeyboardButton(text="Отмена")]],
        resize_keyboard=True, one_time_keyboard=True,
    )


def services_kb(services: list[dict]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for s in services:
        kb.button(text=f"{s['emoji']} {s['name']} · {svc.rub(s['price'])}", callback_data=Book(step="svc", sid=s["id"]))
    kb.button(text="✖️ Закрыть", callback_data=Book(step="close"))
    kb.adjust(1)
    return kb.as_markup()


def masters_kb(sid: int, masters: list[dict]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🎲 Любой свободный мастер", callback_data=Book(step="mst", sid=sid, mid=0))
    for m in masters:
        kb.button(text=f"{m['emoji']} {m['name']} — {m['title'].lower()}", callback_data=Book(step="mst", sid=sid, mid=m["id"]))
    kb.button(text="⬅️ Назад", callback_data=Book(step="start"))
    kb.adjust(1)
    return kb.as_markup()


def dates_kb(sid: int, mid: int, dates: list[date]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    today = svc.now().date()
    for d in dates:
        label = "Сегодня" if d == today else "Завтра" if (d - today).days == 1 else f"{svc.WEEKDAYS[d.weekday()]} {d.day:02d}.{d.month:02d}"
        kb.button(text=label, callback_data=Book(step="day", sid=sid, mid=mid, d=d.strftime("%Y%m%d")))
    kb.adjust(3)
    kb.row()
    back = InlineKeyboardBuilder()
    back.button(text="⬅️ Назад", callback_data=Book(step="svc", sid=sid))
    kb.attach(back)
    return kb.as_markup()


def slots_kb(sid: int, mid: int, d: str, times: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for t in times:
        kb.button(text=t, callback_data=Book(step="time", sid=sid, mid=mid, d=d, t=t.replace(":", "")))
    kb.adjust(4)
    back = InlineKeyboardBuilder()
    back.button(text="⬅️ Другая дата", callback_data=Book(step="mst", sid=sid, mid=mid))
    kb.attach(back)
    return kb.as_markup()


def confirm_kb(cb: Book) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить запись", callback_data=Book(step="ok", sid=cb.sid, mid=cb.mid, d=cb.d, t=cb.t))
    kb.button(text="⬅️ Другое время", callback_data=Book(step="day", sid=cb.sid, mid=cb.mid, d=cb.d))
    kb.button(text="✖️ Отмена", callback_data=Book(step="close"))
    kb.adjust(1)
    return kb.as_markup()


def my_bookings_kb(bookings: list[dict]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for b in bookings:
        kb.button(text=f"✖️ Отменить: {b['starts_at'][8:10]}.{b['starts_at'][5:7]} {b['starts_at'][11:]}",
                  callback_data=MyBk(action="ask", bid=b["id"]))
    kb.adjust(1)
    return kb.as_markup()


def cancel_confirm_kb(bid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="Да, отменить", callback_data=MyBk(action="yes", bid=bid))
    kb.button(text="Нет, оставить", callback_data=MyBk(action="keep", bid=bid))
    kb.adjust(2)
    return kb.as_markup()
