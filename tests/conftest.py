"""Тестовое окружение задаётся до импорта приложения: настройки читаются один раз при первом импорте,
а переменные окружения имеют приоритет над файлом .env (если он есть, например на сервере)."""
import os

os.environ["BOT_TOKEN"] = ""  # тесты никогда не ходят в Telegram
os.environ["ADMIN_TG_IDS"] = ""
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin123"
os.environ["SECRET_KEY"] = "test-secret"
