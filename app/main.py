"""Точка входа: веб-админка (FastAPI) + Telegram-бот (aiogram, long polling) + напоминания в одном процессе.

Запуск: python -m app.main
"""
import asyncio
import contextlib
import logging
import secrets
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path

from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import services as svc
from .bot import runtime
from .bot.handlers import router as bot_router
from .config import settings
from .db import db
from .seed import seed
from .web.routes import LoginRequired, router as web_router

log = logging.getLogger("barber")


async def reminder_loop() -> None:
    """Раз в минуту отправляет напоминания о скорых визитах."""
    while True:
        try:
            for b in await svc.due_reminders():
                await runtime.send(b["tg_id"], f"⏰ Напоминаем: {svc.human_dt(b['starts_at'])} у вас "
                                               f"<b>{escape(b['service'])}</b> у мастера {escape(b['master'])}. Ждём вас!")
                await svc.mark_reminded(b["id"])
        except Exception:
            log.exception("Ошибка в цикле напоминаний")
        await asyncio.sleep(60)


COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="book", description="Записаться"),
    BotCommand(command="my", description="Мои записи"),
    BotCommand(command="prices", description="Услуги и цены"),
]


def make_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(bot_router)
    return dp


async def run_bot(dp: Dispatcher) -> None:
    """Long polling: процесс постоянно опрашивает Telegram."""
    await runtime.bot.set_my_commands(COMMANDS)
    await runtime.bot.delete_webhook()
    me = await runtime.bot.get_me()
    log.info("Бот @%s запущен (long polling)", me.username)
    await dp.start_polling(runtime.bot, handle_signals=False)


async def setup_webhook() -> None:
    """Вебхук: Telegram присылает обновления на WEBHOOK_URL, процесс может спать между ними."""
    try:
        info = await runtime.bot.get_webhook_info()
        if info.url != settings.webhook_url:
            await runtime.bot.set_webhook(settings.webhook_url, secret_token=settings.webhook_secret or None,
                                          allowed_updates=["message", "callback_query", "my_chat_member"])
            await runtime.bot.set_my_commands(COMMANDS)
            log.info("Вебхук установлен: %s", settings.webhook_url)
    except Exception:
        log.exception("Не удалось установить вебхук")


def create_app(db_path: str | None = None, start_background: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.connect(db_path or settings.db_path)
        if await seed():
            log.info("База заполнена демо-данными")
        app.state.tasks = set()
        app.state.dp = make_dispatcher() if runtime.bot else None
        background = []
        if start_background:
            background.append(asyncio.create_task(reminder_loop()))
            if runtime.bot and settings.webhook_url:
                background.append(asyncio.create_task(setup_webhook()))
            elif runtime.bot:
                background.append(asyncio.create_task(run_bot(app.state.dp)))
            else:
                log.warning("BOT_TOKEN не задан — работает только веб-админка. Укажите токен в .env")
        yield
        for t in background + list(app.state.tasks):
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        if runtime.bot:
            await runtime.bot.session.close()
        await db.close()

    app = FastAPI(title="Barber Admin", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="barber_admin",
                       same_site="lax", max_age=12 * 3600)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "web" / "static"), name="static")
    app.include_router(web_router)

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired):
        return RedirectResponse("/login", status_code=303)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.get("/health")
    async def health():
        return {"ok": True, "bot": runtime.bot is not None}

    @app.post("/tg/webhook", include_in_schema=False)
    async def tg_webhook(request: Request):
        # Telegram подписывает запросы секретом из setWebhook — чужие запросы отбрасываем
        if not settings.webhook_url or not runtime.bot or app.state.dp is None:
            return JSONResponse({"ok": False}, status_code=404)
        if settings.webhook_secret and not secrets.compare_digest(
                request.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), settings.webhook_secret):
            return JSONResponse({"ok": False}, status_code=403)
        update = await request.json()
        task = asyncio.create_task(app.state.dp.feed_webhook_update(runtime.bot, update))
        app.state.tasks.add(task)
        task.add_done_callback(app.state.tasks.discard)
        return {"ok": True}

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print(f"Админка: http://{settings.host}:{settings.port}  (логин {settings.admin_username})")
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
