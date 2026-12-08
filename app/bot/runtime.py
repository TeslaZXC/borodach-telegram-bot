"""Общий экземпляр бота и безопасная отправка сообщений (используется и веб-админкой)."""
import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest, TelegramRetryAfter

from ..config import settings
from ..db import db

log = logging.getLogger(__name__)

def _make_bot() -> Bot | None:
    if not settings.bot_token:
        return None
    session = None
    if settings.tg_proxy:  # socks5:// требует пакет aiohttp-socks
        from aiogram.client.session.aiohttp import AiohttpSession
        session = AiohttpSession(proxy=settings.tg_proxy)
    return Bot(settings.bot_token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


bot: Bot | None = _make_bot()


async def send(tg_id: int, text: str, **kwargs) -> str:
    """Отправляет сообщение. Возвращает 'sent' | 'skipped' | 'failed'.

    Демо-клиенты имеют отрицательный tg_id — им ничего не отправляем.
    Если пользователь заблокировал бота, помечаем это в БД, чтобы не слать ему повторно.
    """
    if bot is None or tg_id < 0:
        return "skipped"
    for _ in range(2):
        try:
            await bot.send_message(tg_id, text, **kwargs)
            return "sent"
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except TelegramForbiddenError:
            await db.run("UPDATE clients SET bot_blocked = 1 WHERE tg_id = ?", tg_id)
            return "failed"
        except TelegramBadRequest as e:
            log.warning("Не удалось отправить сообщение %s: %s", tg_id, e)
            return "failed"
    return "failed"


async def notify_admins(text: str) -> None:
    for admin_id in settings.admin_tg_ids:
        await send(admin_id, text)
