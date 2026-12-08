"""Веб-админка барбершопа: FastAPI + Jinja2, сессии с CSRF-защитой."""
import asyncio
import hmac
import secrets
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from .. import services as svc
from ..bot import runtime
from ..config import SHOP, settings
from ..db import db

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def icon(name: str) -> Markup:
    """Иконка lucide из спрайта _icons.html."""
    return Markup('<svg class="ico" aria-hidden="true"><use href="#i-{}"/></svg>').format(name)


templates.env.globals.update(rub=svc.rub, human_dt=svc.human_dt, human_date=svc.human_date, SHOP=SHOP, icon=icon,
                             STATUS_LABELS=svc.STATUS_LABELS, bot_enabled=lambda: runtime.bot is not None)

router = APIRouter()


class LoginRequired(Exception):
    pass


# ---------- Сессия, CSRF, flash ----------
def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(32)
    return request.session["csrf"]


def flash(request: Request, text: str, kind: str = "ok") -> None:
    request.session.setdefault("flash", []).append([kind, text])


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    messages = request.session.pop("flash", [])
    return templates.TemplateResponse(request, name, {"csrf": csrf_token(request), "messages": messages,
                                                      "path": request.url.path, **ctx})


async def require_admin(request: Request) -> None:
    if not request.session.get("admin"):
        raise LoginRequired()


async def check_csrf(request: Request) -> None:
    form = await request.form()
    sent = str(form.get("csrf", ""))
    if not sent or not hmac.compare_digest(sent, request.session.get("csrf", "")):
        raise LoginRequired()


admin_only = [Depends(require_admin)]
post_guard = [Depends(require_admin), Depends(check_csrf)]


def back(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# ---------- Вход ----------
_attempts: dict[str, list[float]] = defaultdict(list)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return render(request, "login.html")


@router.post("/login")
async def login(request: Request, username: str = Form(...), password: str = Form(...), csrf: str = Form("")):
    ip = request.client.host if request.client else "?"
    window = [t for t in _attempts[ip] if t > time.time() - 900]
    _attempts[ip] = window
    if len(window) >= 10:
        flash(request, "Слишком много попыток входа. Подождите 15 минут.", "error")
        return back("/login")
    if not hmac.compare_digest(csrf, request.session.get("csrf", "")):
        flash(request, "Сессия устарела, попробуйте ещё раз.", "error")
        return back("/login")
    ok_user = hmac.compare_digest(username.encode(), settings.admin_username.encode())
    ok_pass = hmac.compare_digest(password.encode(), settings.admin_password.encode())
    if not (ok_user and ok_pass):
        _attempts[ip].append(time.time())
        flash(request, "Неверный логин или пароль", "error")
        return back("/login")
    request.session.clear()
    request.session["admin"] = username
    return back("/")


@router.post("/logout", dependencies=post_guard)
async def logout(request: Request):
    request.session.clear()
    return back("/login")


# ---------- Дашборд ----------
@router.get("/", response_class=HTMLResponse, dependencies=admin_only)
async def dashboard(request: Request):
    st = await svc.stats()
    upcoming = await db.all(
        """SELECT b.*, s.name AS service, s.emoji AS service_emoji, m.name AS master, c.first_name, c.username, c.phone
           FROM bookings b JOIN services s ON s.id = b.service_id JOIN masters m ON m.id = b.master_id
           JOIN clients c ON c.id = b.client_id WHERE b.status = 'booked' AND b.starts_at >= ?
           ORDER BY b.starts_at LIMIT 8""", svc.now().strftime(svc.FMT))
    max_rev = max([d["revenue"] for d in st.by_day] + [1])
    return render(request, "dashboard.html", st=st, upcoming=upcoming, max_rev=max_rev, chairs=await chairs_now())


async def chairs_now() -> list[dict]:
    """Что происходит у каждого кресла прямо сейчас: занято, свободно или мастер не на смене."""
    n = svc.now()
    now_s, today = n.strftime(svc.FMT), n.date()
    out = []
    for m in await svc.list_masters():
        start, end = (f"{today.isoformat()} {m['work_start']}", f"{today.isoformat()} {m['work_end']}")
        current = await db.one(
            """SELECT b.ends_at, s.name AS service, c.first_name FROM bookings b JOIN services s ON s.id = b.service_id
               JOIN clients c ON c.id = b.client_id WHERE b.master_id = ? AND b.status IN ('booked','completed')
               AND b.starts_at <= ? AND b.ends_at > ?""", m["id"], now_s, now_s)
        nxt = await db.one("SELECT starts_at FROM bookings WHERE master_id = ? AND status = 'booked' AND starts_at > ? "
                           "AND date(starts_at) = ? ORDER BY starts_at LIMIT 1", m["id"], now_s, today.isoformat())
        if not svc.works_on(m, today):
            state, note = "off", "сегодня выходной"
        elif now_s < start:
            state, note = "off", f"смена с {m['work_start']}"
        elif now_s >= end:
            state, note = "off", "смена закончилась"
        elif current:
            state, note = "busy", f"до {current['ends_at'][11:]} · {current['service']}, {current['first_name']}"
        else:
            state, note = "free", f"до {nxt['starts_at'][11:]}" if nxt else "до конца смены"
        out.append({"name": m["name"], "state": state, "note": note})
    return out


# ---------- Записи ----------
@router.get("/bookings", response_class=HTMLResponse, dependencies=admin_only)
async def bookings(request: Request, day: str = "", status: str = "", master: int = 0, q: str = ""):
    where, params = ["1=1"], []
    if day:
        where.append("date(b.starts_at) = ?")
        params.append(day)
    if status in svc.STATUS_LABELS:
        where.append("b.status = ?")
        params.append(status)
    if master:
        where.append("b.master_id = ?")
        params.append(master)
    if q:
        where.append("(c.first_name LIKE ? OR c.phone LIKE ? OR c.username LIKE ?)")
        params += [f"%{q}%"] * 3
    rows = await db.all(
        f"""SELECT b.*, s.name AS service, s.emoji AS service_emoji, m.name AS master, c.first_name, c.username, c.phone
            FROM bookings b JOIN services s ON s.id = b.service_id JOIN masters m ON m.id = b.master_id
            JOIN clients c ON c.id = b.client_id WHERE {' AND '.join(where)}
            ORDER BY b.starts_at DESC LIMIT 300""", *params)
    return render(request, "bookings.html", rows=rows, masters=await svc.list_masters(False),
                  f={"day": day, "status": status, "master": master, "q": q})


@router.post("/bookings/{booking_id}/status", dependencies=post_guard)
async def booking_status(request: Request, booking_id: int, status: str = Form(...), next: str = Form("/bookings")):
    try:
        before = await svc.get_booking(booking_id)
        b = await svc.set_status(booking_id, status)
    except svc.BookingError as e:
        flash(request, str(e), "error")
        return back(next if next.startswith("/") else "/bookings")
    if status == "cancelled" and before and before["status"] == "booked":
        await runtime.send(b["tg_id"], f"😔 К сожалению, ваша запись на {svc.human_dt(b['starts_at'])} "
                                       f"({escape(b['service'])}) отменена администратором.\nЗапишитесь на другое время в меню бота.")
    flash(request, f"Запись #{booking_id}: {svc.STATUS_LABELS[status]}")
    return back(next if next.startswith("/") and not next.startswith("//") else "/bookings")


# ---------- Расписание (сетка на день) ----------
@router.get("/schedule", response_class=HTMLResponse, dependencies=admin_only)
async def schedule(request: Request, day: str = ""):
    try:
        d = date.fromisoformat(day) if day else svc.now().date()
    except ValueError:
        d = svc.now().date()
    masters = [m for m in await svc.list_masters() if svc.works_on(m, d)]
    rows = await db.all(
        """SELECT b.*, s.name AS service, s.emoji AS service_emoji, c.first_name, c.phone FROM bookings b
           JOIN services s ON s.id = b.service_id JOIN clients c ON c.id = b.client_id
           WHERE date(b.starts_at) = ? AND b.status != 'cancelled' ORDER BY b.starts_at""", d.isoformat())
    start_h, end_h = 10, 21
    px_per_min = 1.6

    def top(s: str) -> float:
        t = datetime.strptime(s, svc.FMT)
        return ((t.hour - start_h) * 60 + t.minute) * px_per_min

    for r in rows:
        r["top"] = top(r["starts_at"])
        r["height"] = top(r["ends_at"]) - r["top"]
    for m in masters:
        m["off_top"] = (int(m["work_start"][:2]) - start_h) * 60 * px_per_min
    return render(request, "schedule.html", day=d, prev=d - timedelta(days=1), next=d + timedelta(days=1),
                  masters=masters, rows=rows, hours=list(range(start_h, end_h + 1)), px=px_per_min * 60,
                  total_h=(end_h - start_h) * 60 * px_per_min)


# ---------- Услуги ----------
@router.get("/services", response_class=HTMLResponse, dependencies=admin_only)
async def services_page(request: Request):
    return render(request, "services.html", items=await svc.list_services(False))


def _validate_service(name: str, price: int, duration_min: int) -> str | None:
    if not name.strip():
        return "Укажите название"
    if not 0 <= price <= 100_000:
        return "Цена должна быть от 0 до 100 000"
    if not 15 <= duration_min <= 240 or duration_min % 15:
        return "Длительность — от 15 до 240 минут, кратно 15"
    return None


@router.post("/services", dependencies=post_guard)
async def service_save(request: Request, id: int = Form(0), name: str = Form(...), description: str = Form(""),
                       price: int = Form(...), duration_min: int = Form(...), emoji: str = Form("✂️")):
    if err := _validate_service(name, price, duration_min):
        flash(request, err, "error")
        return back("/services")
    if id:
        await db.run("UPDATE services SET name=?, description=?, price=?, duration_min=?, emoji=? WHERE id=?",
                     name.strip()[:80], description.strip()[:200], price, duration_min, emoji[:8], id)
    else:
        await db.run("INSERT INTO services (name, description, price, duration_min, emoji, sort) VALUES (?, ?, ?, ?, ?, 99)",
                     name.strip()[:80], description.strip()[:200], price, duration_min, emoji[:8])
    flash(request, "Услуга сохранена")
    return back("/services")


@router.post("/services/{sid}/toggle", dependencies=post_guard)
async def service_toggle(request: Request, sid: int):
    await db.run("UPDATE services SET is_active = 1 - is_active WHERE id = ?", sid)
    return back("/services")


# ---------- Мастера ----------
@router.get("/masters", response_class=HTMLResponse, dependencies=admin_only)
async def masters_page(request: Request):
    items = await svc.list_masters(False)
    month_ago = (svc.now() - timedelta(days=30)).strftime(svc.FMT)
    for m in items:
        m["stats"] = await db.one("SELECT COUNT(*) AS c, COALESCE(SUM(price),0) AS r FROM bookings "
                                  "WHERE master_id = ? AND status = 'completed' AND starts_at >= ?", m["id"], month_ago)
    return render(request, "masters.html", items=items, weekdays=svc.WEEKDAYS)


@router.post("/masters", dependencies=post_guard)
async def master_save(request: Request):
    form = await request.form()
    mid = int(form.get("id") or 0)
    name = str(form.get("name", "")).strip()[:60]
    start, end = str(form.get("work_start", "10:00")), str(form.get("work_end", "21:00"))
    days = "".join(str(i) for i in range(1, 8) if form.get(f"day{i}"))
    try:
        ok = name and datetime.strptime(start, "%H:%M") < datetime.strptime(end, "%H:%M") and days
    except ValueError:
        ok = False
    if not ok:
        flash(request, "Проверьте имя, рабочие часы и дни", "error")
        return back("/masters")
    vals = (name, str(form.get("title", "Барбер"))[:40], str(form.get("bio", ""))[:300],
            int(form.get("experience_years") or 1), str(form.get("emoji", "💈"))[:8], start, end, days)
    if mid:
        await db.run("UPDATE masters SET name=?, title=?, bio=?, experience_years=?, emoji=?, work_start=?, work_end=?, "
                     "work_days=? WHERE id=?", *vals, mid)
    else:
        await db.run("INSERT INTO masters (name, title, bio, experience_years, emoji, work_start, work_end, work_days) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", *vals)
    flash(request, "Мастер сохранён")
    return back("/masters")


@router.post("/masters/{mid}/toggle", dependencies=post_guard)
async def master_toggle(request: Request, mid: int):
    await db.run("UPDATE masters SET is_active = 1 - is_active WHERE id = ?", mid)
    return back("/masters")


# ---------- Клиенты ----------
@router.get("/clients", response_class=HTMLResponse, dependencies=admin_only)
async def clients_page(request: Request, q: str = ""):
    rows = await db.all(
        """SELECT c.*, COUNT(b.id) FILTER (WHERE b.status = 'completed') AS visits,
                  COALESCE(SUM(b.price) FILTER (WHERE b.status = 'completed'), 0) AS spent,
                  MAX(b.starts_at) FILTER (WHERE b.status = 'completed') AS last_visit
           FROM clients c LEFT JOIN bookings b ON b.client_id = c.id
           WHERE (? = '' OR c.first_name LIKE ? OR c.phone LIKE ? OR c.username LIKE ?)
           GROUP BY c.id ORDER BY spent DESC""", q, f"%{q}%", f"%{q}%", f"%{q}%")
    return render(request, "clients.html", rows=rows, q=q)


@router.post("/clients/{cid}/block", dependencies=post_guard)
async def client_block(request: Request, cid: int):
    await db.run("UPDATE clients SET is_blocked = 1 - is_blocked WHERE id = ?", cid)
    flash(request, "Статус клиента обновлён")
    return back("/clients")


# ---------- Рассылки ----------
@router.get("/broadcast", response_class=HTMLResponse, dependencies=admin_only)
async def broadcast_page(request: Request):
    history = await db.all("SELECT * FROM broadcasts ORDER BY id DESC LIMIT 20")
    audience = {
        "all": await db.value("SELECT COUNT(*) FROM clients WHERE bot_blocked = 0"),
        "inactive": await db.value(
            "SELECT COUNT(*) FROM clients c WHERE bot_blocked = 0 AND NOT EXISTS (SELECT 1 FROM bookings b "
            "WHERE b.client_id = c.id AND b.starts_at >= ?)", (svc.now() - timedelta(days=30)).strftime(svc.FMT)),
    }
    return render(request, "broadcast.html", history=history, audience=audience)


async def _run_broadcast(broadcast_id: int, text: str, tg_ids: list[int]) -> None:
    sent = failed = 0
    for tg_id in tg_ids:
        result = await runtime.send(tg_id, text)
        sent += result == "sent"
        failed += result == "failed"
        await asyncio.sleep(0.05)  # ~20 сообщений в секунду — в пределах лимитов Telegram
    await db.run("UPDATE broadcasts SET sent = ?, failed = ? WHERE id = ?", sent, failed, broadcast_id)


@router.post("/broadcast", dependencies=post_guard)
async def broadcast_send(request: Request, text: str = Form(...), audience: str = Form("all")):
    text = text.strip()
    if not 3 <= len(text) <= 3500:
        flash(request, "Текст рассылки — от 3 до 3500 символов", "error")
        return back("/broadcast")
    if audience == "inactive":
        rows = await db.all("SELECT tg_id FROM clients c WHERE bot_blocked = 0 AND is_blocked = 0 AND NOT EXISTS "
                            "(SELECT 1 FROM bookings b WHERE b.client_id = c.id AND b.starts_at >= ?)",
                            (svc.now() - timedelta(days=30)).strftime(svc.FMT))
    else:
        audience = "all"
        rows = await db.all("SELECT tg_id FROM clients WHERE bot_blocked = 0 AND is_blocked = 0")
    # В БД храним исходный текст (шаблоны экранируют его сами), в Telegram отправляем экранированный HTML
    bid = await db.run("INSERT INTO broadcasts (text, audience) VALUES (?, ?)", text, audience)
    task = asyncio.create_task(_run_broadcast(bid, escape(text), [r["tg_id"] for r in rows]))
    request.app.state.tasks.add(task)
    task.add_done_callback(request.app.state.tasks.discard)
    flash(request, f"Рассылка запущена: {len(rows)} получателей"
                   + ("" if runtime.bot else " (бот не подключён — сообщения не будут доставлены)"))
    return back("/broadcast")
