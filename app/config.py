"""Конфигурация из переменных окружения / файла .env."""
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = BASE_DIR / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


@dataclass(frozen=True)
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    admin_username: str = os.getenv("ADMIN_USERNAME", "admin")
    admin_password: str = os.getenv("ADMIN_PASSWORD", "admin123")
    secret_key: str = os.getenv("SECRET_KEY", "dev-secret-change-me")
    db_path: str = os.getenv("DB_PATH", str(BASE_DIR / "data" / "barber.db"))
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo(os.getenv("TIMEZONE", "Europe/Moscow")))
    # Telegram ID администраторов, которым бот присылает уведомления о новых записях
    admin_tg_ids: tuple[int, ...] = tuple(
        int(x) for x in os.getenv("ADMIN_TG_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()
    )
    host: str = os.getenv("HOST", "127.0.0.1")
    port: int = int(os.getenv("PORT", "8000"))
    slot_step_min: int = 30
    min_lead_min: int = 30  # нельзя записаться ближе, чем за 30 минут
    booking_days_ahead: int = 14
    reminder_before_min: int = 120
    # Прокси для запросов к Telegram (если api.telegram.org недоступен напрямую), например socks5://127.0.0.1:10808
    tg_proxy: str = os.getenv("TG_PROXY", "")
    # Вебхук вместо long polling: Telegram сам присылает обновления, процесс может спать, пока их нет
    webhook_url: str = os.getenv("WEBHOOK_URL", "")
    webhook_secret: str = os.getenv("WEBHOOK_SECRET", "")


settings = Settings()

SHOP = {
    "name": "Барбершоп «Бородач»",
    "address": "Москва, ул. Пятницкая, 25, стр. 1",
    "phone": "+7 (495) 000-00-00",
    "hours": "Ежедневно 10:00–21:00",
    "lat": 55.7413,
    "lon": 37.6286,
}
