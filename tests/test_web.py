"""Тесты веб-админки через TestClient (запросы обрабатываются в процессе, без сети)."""
import os
import re

os.environ["BOT_TOKEN"] = ""
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin123"

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client():
    with TestClient(create_app(db_path=":memory:", start_background=False), follow_redirects=False) as c:
        yield c


def csrf_of(client, url="/login") -> str:
    html = client.get(url).text
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def login(client):
    r = client.post("/login", data={"username": "admin", "password": "admin123", "csrf": csrf_of(client)})
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_pages_require_login(client):
    for url in ("/", "/bookings", "/schedule", "/clients", "/services", "/masters", "/broadcast"):
        r = client.get(url)
        assert r.status_code == 303 and r.headers["location"] == "/login", url


def test_wrong_password(client):
    r = client.post("/login", data={"username": "admin", "password": "nope", "csrf": csrf_of(client)})
    assert r.headers["location"] == "/login"
    assert client.get("/").status_code == 303


def test_login_without_csrf_rejected(client):
    client.get("/login")
    r = client.post("/login", data={"username": "admin", "password": "admin123", "csrf": "forged"})
    assert r.headers["location"] == "/login"
    assert client.get("/").status_code == 303


def test_all_pages_render_after_login(client):
    login(client)
    for url in ("/", "/bookings", "/bookings?status=booked", "/schedule", "/clients?q=Ал", "/services", "/masters", "/broadcast"):
        r = client.get(url)
        assert r.status_code == 200, url
        assert "Бородач" in r.text


def test_post_without_csrf_is_rejected(client):
    login(client)
    r = client.post("/services", data={"name": "Хак", "price": 1, "duration_min": 30})
    assert r.headers["location"] == "/login"
    assert "Хак" not in client.get("/services").text


def test_create_service_and_validation(client):
    login(client)
    token = csrf_of(client, "/services")
    r = client.post("/services", data={"csrf": token, "name": "Укладка", "price": 700, "duration_min": 30, "emoji": "💨"})
    assert r.status_code == 303
    assert "Укладка" in client.get("/services").text
    client.post("/services", data={"csrf": token, "name": "Плохая", "price": 700, "duration_min": 7})
    page = client.get("/services").text
    assert "Плохая" not in page


def test_change_booking_status(client):
    login(client)
    html = client.get("/bookings?status=booked").text
    booking_id = re.search(r'action="/bookings/(\d+)/status"', html).group(1)
    token = csrf_of(client, "/bookings")
    r = client.post(f"/bookings/{booking_id}/status", data={"csrf": token, "status": "completed", "next": "/bookings"})
    assert r.status_code == 303
    assert "Пришёл" in client.get("/bookings").text


def test_open_redirect_is_blocked(client):
    login(client)
    html = client.get("/bookings?status=booked").text
    booking_id = re.search(r'action="/bookings/(\d+)/status"', html).group(1)
    r = client.post(f"/bookings/{booking_id}/status",
                    data={"csrf": csrf_of(client, "/bookings"), "status": "no_show", "next": "//evil.example"})
    assert r.headers["location"] == "/bookings"


def test_xss_in_broadcast_is_escaped(client):
    login(client)
    client.post("/broadcast", data={"csrf": csrf_of(client, "/broadcast"), "text": "<script>alert(1)</script>"})
    page = client.get("/broadcast").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page


def test_health(client):
    assert client.get("/health").json() == {"ok": True, "bot": False}


def test_webhook_disabled_without_config(client):
    # без WEBHOOK_URL бот работает через long polling, эндпоинт вебхука закрыт
    assert client.post("/tg/webhook", json={"update_id": 1}).status_code == 404
