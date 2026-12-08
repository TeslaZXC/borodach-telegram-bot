"""Работа с SQLite через aiosqlite: одно соединение на процесс, схема создаётся при старте."""
from pathlib import Path
from typing import Any

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS services (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    price        INTEGER NOT NULL CHECK (price >= 0),
    duration_min INTEGER NOT NULL CHECK (duration_min BETWEEN 15 AND 240),
    emoji        TEXT NOT NULL DEFAULT '✂️',
    is_active    INTEGER NOT NULL DEFAULT 1,
    sort         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS masters (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    title            TEXT NOT NULL DEFAULT 'Барбер',
    bio              TEXT NOT NULL DEFAULT '',
    experience_years INTEGER NOT NULL DEFAULT 1,
    emoji            TEXT NOT NULL DEFAULT '💈',
    work_start       TEXT NOT NULL DEFAULT '10:00',
    work_end         TEXT NOT NULL DEFAULT '21:00',
    work_days        TEXT NOT NULL DEFAULT '1234567',
    is_active        INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS clients (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id       INTEGER NOT NULL UNIQUE,
    username    TEXT,
    first_name  TEXT NOT NULL DEFAULT '',
    phone       TEXT,
    is_blocked  INTEGER NOT NULL DEFAULT 0,
    bot_blocked INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS bookings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id    INTEGER NOT NULL REFERENCES clients(id),
    master_id    INTEGER NOT NULL REFERENCES masters(id),
    service_id   INTEGER NOT NULL REFERENCES services(id),
    starts_at    TEXT NOT NULL,
    ends_at      TEXT NOT NULL,
    price        INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'booked'
                 CHECK (status IN ('booked', 'completed', 'cancelled', 'no_show')),
    cancelled_by TEXT,
    comment      TEXT NOT NULL DEFAULT '',
    reminded     INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS broadcasts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    text       TEXT NOT NULL,
    audience   TEXT NOT NULL DEFAULT 'all',
    sent       INTEGER NOT NULL DEFAULT 0,
    failed     INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_bookings_master_time ON bookings(master_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_bookings_client ON bookings(client_id);
CREATE INDEX IF NOT EXISTS idx_bookings_status ON bookings(status, starts_at);
"""


class Database:
    def __init__(self) -> None:
        self.conn: aiosqlite.Connection | None = None

    async def connect(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(path, isolation_level=None)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            await self.conn.execute("PRAGMA journal_mode = WAL")
        await self.conn.executescript(SCHEMA)

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()
            self.conn = None

    async def all(self, sql: str, *params: Any) -> list[dict]:
        async with self.conn.execute(sql, params) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def one(self, sql: str, *params: Any) -> dict | None:
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def value(self, sql: str, *params: Any) -> Any:
        row = await self.one(sql, *params)
        return next(iter(row.values())) if row else None

    async def run(self, sql: str, *params: Any) -> int:
        """Выполняет запрос и возвращает lastrowid (для INSERT) или rowcount."""
        cur = await self.conn.execute(sql, params)
        return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount


db = Database()
