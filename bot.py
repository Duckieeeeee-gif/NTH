import asyncio
import csv
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlparse

import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

try:
    import pymysql
except ImportError:
    pymysql = None

load_dotenv()
load_dotenv(".ENV")
TOKEN = os.getenv("DISCORD_TOKEN")

DBIntegrityError = (sqlite3.IntegrityError, pymysql.err.IntegrityError) if pymysql else (sqlite3.IntegrityError,)
DBOperationalError = (sqlite3.OperationalError, pymysql.err.OperationalError) if pymysql else (sqlite3.OperationalError,)

# =====================================================
#     CẤU HÌNH MÔN PHÁI NGHỊCH THỦY HÀN & GIAO DIỆN
# =====================================================
VN = timezone(timedelta(hours=7))

# Cấu trúc: Tên chuẩn -> (Viết tắt, Emoji, Vai trò, Màu Hex, Mã màu ANSI)
SECT_INFO = {
    "Thiết Y":     ("TY", "🛡️", "Chống chịu", 0xE67E22, "\u001b[1;33m"),  # Vàng cam
    "Tố Vấn":      ("TV", "🌸", "Trị liệu",   0xFF6B81, "\u001b[1;32m"),  # Hồng / Xanh lá ANSI
    "Huyết Hà":    ("HH", "🩸", "Sát thương", 0xE74C3C, "\u001b[1;31m"),  # Đỏ
    "Thần Tương":  ("TT", "🪕", "Sát thương", 0x3498DB, "\u001b[1;34m"),  # Xanh dương
    "Toái Mộng":   ("TM", "🗡️", "Sát thương", 0x1ABC9C, "\u001b[1;36m"),  # Xanh ngọc
    "Cửu Linh":    ("CL", "🔮", "Sát thương", 0x9B59B6, "\u001b[1;35m"),  # Tím
    "Long Ngâm":   ("LN", "⚡", "Sát thương", 0xF1C40F, "\u001b[1;33m"),  # Vàng kim
    "Huyền Cơ":    ("HC", "⚙️", "Sát thương", 0x95A5A6, "\u001b[1;37m"),  # Bạc
    "Triều Quang": ("TQ", "🌊", "Trị liệu",   0x00CEC9, "\u001b[1;36m"),  # Xanh biển
    "Thương Lan":  ("TL", "🐾", "Chống chịu", 0xD35400, "\u001b[1;33m"),  # Nâu cam
}
DEFAULT_SECT = ("?", "⚔️", "Khác", 0x5865F2, "\u001b[0;37m")


def fold(text: str) -> str:
    """Bỏ dấu tiếng Việt + chuyển chữ thường để tìm kiếm thông minh."""
    text = unicodedata.normalize("NFD", str(text).replace("đ", "d").replace("Đ", "D"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return " ".join(text.lower().split())


SECT_ALIASES = {}
for canonical, (short, *_rest) in SECT_INFO.items():
    SECT_ALIASES[fold(canonical)] = canonical
    SECT_ALIASES[short.lower()] = canonical


def normalize_sect(raw_name: str) -> str:
    """Tự động chuẩn hóa tên môn phái (VD: 'to van', 'TV' -> 'Tố Vấn')."""
    cleaned = " ".join(str(raw_name or "").split())
    if not cleaned:
        return "?"
    return SECT_ALIASES.get(fold(cleaned), cleaned)


def get_sect(name: str):
    return SECT_INFO.get(normalize_sect(name), DEFAULT_SECT)


def short_class(name: str) -> str:
    norm = normalize_sect(name)
    if norm in SECT_INFO:
        return SECT_INFO[norm][0]
    return "".join(p[0] for p in norm.split()).upper() or "?"


def progress_bar(cur: int, total: int, size: int = 12) -> str:
    """Thanh tiến độ hiển thị sắc nét trên mọi thiết bị."""
    filled = min(size, round(cur / total * size)) if total > 0 else 0
    pct = round(cur / total * 100) if total > 0 else 0
    bar = "▰" * filled + "░" * (size - filled)
    return f"`{bar}` **{pct}%**"


def rank_badge(idx: int) -> str:
    if idx == 1:
        return "🥇"
    if idx == 2:
        return "🥈"
    if idx == 3:
        return "🥉"
    return f"`#{idx:>2}`"


def now() -> str:
    return datetime.now(VN).strftime("%d/%m/%Y %H:%M")


def to_int(text, default: int = 0) -> int:
    digits = re.sub(r"\D", "", str(text or ""))
    return int(digits) if digits else default


def fit(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


# =====================================================
#   CƠ SỞ DỮ LIỆU: JAWSDB MARIA (MARIADB) / SQLITE
# =====================================================
class DBRow(dict):
    """Row hỗ trợ cả truy cập theo tên cột row['col'] lẫn chỉ số row[0]."""

    def __init__(self, columns, values):
        super().__init__(zip(columns, values))
        self._vals = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._vals[key]
        return super().__getitem__(key)


class _CursorResult:
    def __init__(self, rows=None, lastrowid=None, rowcount=0):
        self._rows = rows or []
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


def _qmark_to_pymysql(sql: str, has_params: bool) -> str:
    """Chuyển placeholder ? -> %s (bỏ qua ? nằm trong chuỗi '...')."""
    out = []
    in_quote = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_quote = not in_quote
        elif ch == "%" and has_params:
            out.append("%%")
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class DBWrapper:
    def __init__(self):
        db_url = (
            os.getenv("JAWSDB_MARIA_URL")
            or os.getenv("JAWSDB_URL")
            or os.getenv("DATABASE_URL")
            or ""
        ).strip()
        if db_url.startswith(("mysql://", "mariadb://", "mysql+pymysql://")):
            if pymysql is None:
                raise RuntimeError("Thiếu thư viện PyMySQL để kết nối JawsDB Maria.")
            self.is_mysql = True
            self._url = db_url
            self._conn = self._connect_mysql()
        else:
            self.is_mysql = False
            self._url = ""
            self._conn = sqlite3.connect("players.db")
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")

    def _connect_mysql(self):
        parsed = urlparse(self._url)
        return pymysql.connect(
            host=parsed.hostname,
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            database=parsed.path.lstrip("/"),
            charset="utf8mb4",
            autocommit=False,
            connect_timeout=10,
            read_timeout=30,
            write_timeout=30,
        )

    def _ensure_mysql_conn(self):
        try:
            self._conn.ping(reconnect=False)
        except Exception:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = self._connect_mysql()

    def execute(self, sql: str, params=()):
        if not self.is_mysql:
            return self._conn.execute(sql, params)

        param_tuple = tuple(params) if params else None
        converted_sql = _qmark_to_pymysql(sql, has_params=bool(param_tuple))
        for attempt in range(2):
            try:
                self._ensure_mysql_conn()
                with self._conn.cursor() as cur:
                    cur.execute(converted_sql, param_tuple)
                    if cur.description:
                        cols = [d[0] for d in cur.description]
                        rows = [DBRow(cols, r) for r in cur.fetchall()]
                    else:
                        rows = []
                    return _CursorResult(rows=rows, lastrowid=cur.lastrowid, rowcount=cur.rowcount)
            except (pymysql.err.OperationalError, pymysql.err.InterfaceError) as e:
                if attempt == 0 and (
                    isinstance(e, pymysql.err.InterfaceError)
                    or (e.args and e.args[0] in (2006, 2013, 2055, 4031))
                ):
                    try:
                        self._conn.close()
                    except Exception:
                        pass
                    self._conn = self._connect_mysql()
                    continue
                raise

    def commit(self):
        self._conn.commit()

    def backup(self, dst: sqlite3.Connection):
        if not self.is_mysql:
            self._conn.backup(dst)
            return
        for ddl in (
            """
            CREATE TABLE IF NOT EXISTS members (
                ign         TEXT PRIMARY KEY COLLATE NOCASE,
                power       INTEGER NOT NULL DEFAULT 0,
                clazz       TEXT NOT NULL DEFAULT '?',
                level       INTEGER NOT NULL DEFAULT 1,
                discord_id  INTEGER,
                ntk_partner TEXT,
                updated_at  TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS events (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                title      TEXT NOT NULL,
                start_ts   INTEGER NOT NULL,
                duration   INTEGER NOT NULL DEFAULT 60,
                capacity   INTEGER NOT NULL DEFAULT 60,
                channel_id INTEGER,
                message_id INTEGER,
                started    INTEGER NOT NULL DEFAULT 0,
                closed     INTEGER NOT NULL DEFAULT 0,
                reminded   INTEGER NOT NULL DEFAULT 0
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS rsvp (
                event_id   INTEGER NOT NULL,
                discord_id INTEGER NOT NULL,
                status     TEXT NOT NULL,
                note       TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL DEFAULT 0,
                mode       TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (event_id, discord_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS settings (
                `key`   TEXT PRIMARY KEY,
                `value` TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS pending_requests (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                discord_id INTEGER NOT NULL,
                ign        TEXT NOT NULL,
                clazz      TEXT NOT NULL,
                power      INTEGER NOT NULL DEFAULT 0,
                level      INTEGER NOT NULL DEFAULT 69,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS discord_names (
                discord_id   INTEGER PRIMARY KEY,
                username     TEXT NOT NULL DEFAULT '',
                display_name TEXT NOT NULL DEFAULT '',
                updated_at   INTEGER NOT NULL DEFAULT 0
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS lottery_draws (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id    INTEGER,
                event_title TEXT NOT NULL DEFAULT '',
                drawn_at    INTEGER NOT NULL,
                drawn_by    INTEGER NOT NULL,
                num_cards   INTEGER NOT NULL,
                categories  TEXT NOT NULL,
                pool        TEXT NOT NULL,
                winners     TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS maintenance (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT NOT NULL,
                note        TEXT NOT NULL DEFAULT '',
                start_ts    INTEGER NOT NULL,
                end_ts      INTEGER NOT NULL,
                done        INTEGER NOT NULL DEFAULT 0,
                cancelled   INTEGER NOT NULL DEFAULT 0,
                extended    INTEGER NOT NULL DEFAULT 0,
                tag_role_id INTEGER,
                channel_id  INTEGER,
                message_id  INTEGER,
                last_render TEXT NOT NULL DEFAULT '',
                created_by  INTEGER
            )
            """,
        ):
            dst.execute(ddl)
        tables = (
            ("members", ("ign", "power", "clazz", "level", "discord_id", "ntk_partner", "updated_at")),
            ("events", ("id", "title", "start_ts", "duration", "capacity", "channel_id", "message_id", "started", "closed", "reminded")),
            ("rsvp", ("event_id", "discord_id", "status", "note", "updated_at", "mode")),
            ("settings", ("key", "value")),
            ("pending_requests", ("id", "discord_id", "ign", "clazz", "power", "level", "created_at")),
            ("discord_names", ("discord_id", "username", "display_name", "updated_at")),
            ("lottery_draws", ("id", "event_id", "event_title", "drawn_at", "drawn_by", "num_cards", "categories", "pool", "winners")),
            ("maintenance", ("id", "title", "note", "start_ts", "end_ts", "done", "cancelled", "extended", "tag_role_id", "channel_id", "message_id", "last_render", "created_by")),
        )
        for table, cols in tables:
            col_sql = ", ".join(f"`{c}`" for c in cols)
            rows = self.execute(f"SELECT {col_sql} FROM {table}").fetchall()
            if rows:
                placeholders = ", ".join("?" for _ in cols)
                dst.executemany(
                    f"INSERT OR REPLACE INTO {table} ({col_sql}) VALUES ({placeholders})",
                    [tuple(r[c] for c in cols) for r in rows],
                )
        dst.commit()


db = DBWrapper()

if db.is_mysql:
    for ddl in (
        """
        CREATE TABLE IF NOT EXISTS members (
            ign         VARCHAR(100) NOT NULL PRIMARY KEY,
            power       BIGINT NOT NULL DEFAULT 0,
            clazz       VARCHAR(50) NOT NULL DEFAULT '?',
            level       INT NOT NULL DEFAULT 1,
            discord_id  BIGINT NULL,
            ntk_partner VARCHAR(100) NULL,
            updated_at  VARCHAR(64) NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
        """
        CREATE TABLE IF NOT EXISTS events (
            id         INT AUTO_INCREMENT PRIMARY KEY,
            title      VARCHAR(255) NOT NULL,
            start_ts   BIGINT NOT NULL,
            duration   INT NOT NULL DEFAULT 60,
            capacity   INT NOT NULL DEFAULT 60,
            channel_id BIGINT NULL,
            message_id BIGINT NULL,
            started    TINYINT NOT NULL DEFAULT 0,
            closed     TINYINT NOT NULL DEFAULT 0,
            reminded   TINYINT NOT NULL DEFAULT 0
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
        """
        CREATE TABLE IF NOT EXISTS rsvp (
            event_id   INT NOT NULL,
            discord_id BIGINT NOT NULL,
            status     VARCHAR(32) NOT NULL,
            note       VARCHAR(500) NOT NULL DEFAULT '',
            updated_at BIGINT NOT NULL DEFAULT 0,
            mode       VARCHAR(32) NOT NULL DEFAULT '',
            PRIMARY KEY (event_id, discord_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
        """
        CREATE TABLE IF NOT EXISTS settings (
            `key`   VARCHAR(120) NOT NULL PRIMARY KEY,
            `value` LONGTEXT NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
        """
        CREATE TABLE IF NOT EXISTS pending_requests (
            id         INT AUTO_INCREMENT PRIMARY KEY,
            discord_id BIGINT NOT NULL,
            ign        VARCHAR(100) NOT NULL,
            clazz      VARCHAR(50) NOT NULL,
            power      BIGINT NOT NULL DEFAULT 0,
            level      INT NOT NULL DEFAULT 69,
            created_at VARCHAR(64) NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
        """
        CREATE TABLE IF NOT EXISTS discord_names (
            discord_id   BIGINT NOT NULL PRIMARY KEY,
            username     VARCHAR(100) NOT NULL DEFAULT '',
            display_name VARCHAR(100) NOT NULL DEFAULT '',
            updated_at   BIGINT NOT NULL DEFAULT 0
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
        """
        CREATE TABLE IF NOT EXISTS lottery_draws (
            id          INT AUTO_INCREMENT PRIMARY KEY,
            event_id    INT NULL DEFAULT NULL,
            event_title VARCHAR(255) NOT NULL DEFAULT '',
            drawn_at    BIGINT NOT NULL,
            drawn_by    BIGINT NOT NULL,
            num_cards   INT NOT NULL,
            categories  LONGTEXT NOT NULL,
            pool        LONGTEXT NOT NULL,
            winners     LONGTEXT NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
        """
        CREATE TABLE IF NOT EXISTS maintenance (
            id          INT AUTO_INCREMENT PRIMARY KEY,
            title       VARCHAR(255) NOT NULL,
            note        VARCHAR(2000) NOT NULL DEFAULT '',
            start_ts    BIGINT NOT NULL,
            end_ts      BIGINT NOT NULL,
            done        TINYINT NOT NULL DEFAULT 0,
            cancelled   TINYINT NOT NULL DEFAULT 0,
            extended    INT NOT NULL DEFAULT 0,
            tag_role_id BIGINT NULL,
            channel_id  BIGINT NULL,
            message_id  BIGINT NULL,
            last_render VARCHAR(255) NOT NULL DEFAULT '',
            created_by  BIGINT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """,
    ):
        db.execute(ddl)

    for alter_sql in (
        "ALTER TABLE members ADD COLUMN ntk_partner VARCHAR(100) NULL",
        "ALTER TABLE events ADD COLUMN reminded TINYINT NOT NULL DEFAULT 0",
        "ALTER TABLE rsvp ADD COLUMN note VARCHAR(500) NOT NULL DEFAULT ''",
        "ALTER TABLE rsvp ADD COLUMN updated_at BIGINT NOT NULL DEFAULT 0",
        "ALTER TABLE rsvp ADD COLUMN mode VARCHAR(32) NOT NULL DEFAULT ''",
        "CREATE INDEX idx_members_discord ON members(discord_id)",
        "CREATE INDEX idx_rsvp_event ON rsvp(event_id, status)",
        "CREATE UNIQUE INDEX idx_lottery_event ON lottery_draws(event_id)",
    ):
        try:
            db.execute(alter_sql)
        except DBOperationalError:
            pass

    for trig_name, trig_sql in (
        (
            "lottery_no_update",
            """
            CREATE TRIGGER lottery_no_update
            BEFORE UPDATE ON lottery_draws
            FOR EACH ROW
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Kết quả quay thưởng không thể chỉnh sửa'
            """,
        ),
        (
            "lottery_no_delete",
            """
            CREATE TRIGGER lottery_no_delete
            BEFORE DELETE ON lottery_draws
            FOR EACH ROW
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Kết quả quay thưởng không thể xóa'
            """,
        ),
    ):
        try:
            exists = db.execute(
                "SELECT 1 FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE() AND TRIGGER_NAME = ?",
                (trig_name,),
            ).fetchone()
            if not exists:
                db.execute(trig_sql)
        except Exception:
            pass
    db.commit()


def _import_sqlite_db(src_conn: sqlite3.Connection, mode: str = "gop"):
    """Đồng bộ dữ liệu từ file SQLite (players.db / backup) vào DB đang chạy."""
    if mode == "thay_the":
        for tbl in ("rsvp", "events", "members", "settings", "pending_requests", "discord_names", "maintenance"):
            db.execute(f"DELETE FROM {tbl}")

    table_specs = (
        ("members", ("ign", "power", "clazz", "level", "discord_id", "ntk_partner", "updated_at"), ("ign",)),
        ("events", ("id", "title", "start_ts", "duration", "capacity", "channel_id", "message_id", "started", "closed", "reminded"), ("id",)),
        ("settings", ("key", "value"), ("key",)),
        ("pending_requests", ("id", "discord_id", "ign", "clazz", "power", "level", "created_at"), ("id",)),
        ("discord_names", ("discord_id", "username", "display_name", "updated_at"), ("discord_id",)),
        ("maintenance", ("id", "title", "note", "start_ts", "end_ts", "done", "cancelled", "extended", "tag_role_id", "channel_id", "message_id", "last_render", "created_by"), ("id",)),
    )
    for table, cols, pk_cols in table_specs:
        col_sql = ", ".join(f"`{c}`" for c in cols)
        placeholders = ", ".join("?" for _ in cols)
        try:
            rows = src_conn.execute(f"SELECT {col_sql} FROM {table}").fetchall()
        except sqlite3.OperationalError:
            continue
        if not rows:
            continue
        if db.is_mysql:
            non_pk = [c for c in cols if c not in pk_cols]
            if table == "members" and mode == "gop":
                upd_parts = []
                for c in non_pk:
                    if c in ("discord_id", "ntk_partner"):
                        upd_parts.append(f"`{c}` = COALESCE(VALUES(`{c}`), `{c}`)")
                    else:
                        upd_parts.append(f"`{c}` = VALUES(`{c}`)")
                upd = ", ".join(upd_parts)
            else:
                upd = ", ".join(f"`{c}` = VALUES(`{c}`)" for c in non_pk) if non_pk else f"`{pk_cols[0]}` = `{pk_cols[0]}`"
            sql = f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders}) ON DUPLICATE KEY UPDATE {upd}"
        else:
            sql = f"INSERT OR REPLACE INTO {table} ({col_sql}) VALUES ({placeholders})"
        for r in rows:
            db.execute(sql, tuple(r[c] for c in cols))

    try:
        rsvp_cols = ("event_id", "discord_id", "status", "note", "updated_at", "mode")
        rsvp_rows = src_conn.execute(
            "SELECT event_id, discord_id, status, note, updated_at, mode FROM rsvp"
        ).fetchall()
    except sqlite3.OperationalError:
        rsvp_rows = []
    for r in rsvp_rows:
        vals = tuple(r[c] for c in rsvp_cols)
        if db.is_mysql:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, note, updated_at, mode)
                VALUES (?, ?, ?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    status = IF(VALUES(updated_at) >= updated_at, VALUES(status), status),
                    note = IF(VALUES(updated_at) >= updated_at, VALUES(note), note),
                    mode = IF(VALUES(updated_at) >= updated_at, VALUES(mode), IF(mode = '', VALUES(mode), mode)),
                    updated_at = GREATEST(updated_at, VALUES(updated_at))
                """,
                vals,
            )
        else:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, note, updated_at, mode)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id, discord_id) DO UPDATE SET
                    status = excluded.status,
                    note = excluded.note,
                    mode = CASE WHEN excluded.mode != '' THEN excluded.mode ELSE rsvp.mode END,
                    updated_at = excluded.updated_at
                WHERE excluded.updated_at >= rsvp.updated_at
                """,
                vals,
            )

    try:
        lot_cols = ("id", "event_id", "event_title", "drawn_at", "drawn_by", "num_cards", "categories", "pool", "winners")
        lot_rows = src_conn.execute(
            "SELECT id, event_id, event_title, drawn_at, drawn_by, num_cards, categories, pool, winners FROM lottery_draws"
        ).fetchall()
    except sqlite3.OperationalError:
        lot_rows = []
    for r in lot_rows:
        vals = [r[c] for c in lot_cols]
        if db.is_mysql and vals[1] == 0:
            vals[1] = None
        ins_kw = "INSERT IGNORE" if db.is_mysql else "INSERT OR IGNORE"
        db.execute(
            f"{ins_kw} INTO lottery_draws (id, event_id, event_title, drawn_at, drawn_by, num_cards, categories, pool, winners) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            tuple(vals),
        )
    db.commit()


_SYNC_MARKER = "2026-11-30-zip2"
_SYNCED_ON_BOOT = False
if db.is_mysql and os.path.exists("players.db"):
    _m_row = db.execute("SELECT `value` FROM settings WHERE `key` = ?", ("db_sync_marker",)).fetchone()
    if not _m_row or _m_row["value"] != _SYNC_MARKER:
        _src_conn = sqlite3.connect("file:players.db?mode=ro", uri=True)
        _src_conn.row_factory = sqlite3.Row
        try:
            _import_sqlite_db(_src_conn, mode="gop")
            db.execute(
                "INSERT INTO settings (`key`, `value`) VALUES (?, ?) ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
                ("db_sync_marker", _SYNC_MARKER),
            )
            db.commit()
            _SYNCED_ON_BOOT = True
            print("✅ Đã tự động đồng bộ/gộp dữ liệu mới từ players.db sang JawsDB.")
        finally:
            _src_conn.close()

if not db.is_mysql:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS members (
            ign         TEXT PRIMARY KEY COLLATE NOCASE,
            power       INTEGER NOT NULL DEFAULT 0,
            clazz       TEXT NOT NULL DEFAULT '?',
            level       INTEGER NOT NULL DEFAULT 1,
            discord_id  INTEGER,
            ntk_partner TEXT,
            updated_at  TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            title      TEXT NOT NULL,
            start_ts   INTEGER NOT NULL,
            duration   INTEGER NOT NULL DEFAULT 60,
            capacity   INTEGER NOT NULL DEFAULT 60,
            channel_id INTEGER,
            message_id INTEGER,
            started    INTEGER NOT NULL DEFAULT 0,
            closed     INTEGER NOT NULL DEFAULT 0,
            reminded   INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS rsvp (
            event_id   INTEGER NOT NULL,
            discord_id INTEGER NOT NULL,
            status     TEXT NOT NULL,
            note       TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (event_id, discord_id)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            `key`   TEXT PRIMARY KEY,
            `value` TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS pending_requests (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            discord_id INTEGER NOT NULL,
            ign        TEXT NOT NULL,
            clazz      TEXT NOT NULL,
            power      INTEGER NOT NULL DEFAULT 0,
            level      INTEGER NOT NULL DEFAULT 69,
            created_at TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS discord_names (
            discord_id   INTEGER PRIMARY KEY,
            username     TEXT NOT NULL DEFAULT '',
            display_name TEXT NOT NULL DEFAULT '',
            updated_at   INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS lottery_draws (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id    INTEGER,
            event_title TEXT NOT NULL DEFAULT '',
            drawn_at    INTEGER NOT NULL,
            drawn_by    INTEGER NOT NULL,
            num_cards   INTEGER NOT NULL,
            categories  TEXT NOT NULL,
            pool        TEXT NOT NULL,
            winners     TEXT NOT NULL
        )
        """
    )
    # Mỗi bang chiến chỉ quay 1 lần
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_lottery_event ON lottery_draws(event_id) WHERE event_id > 0"
    )
    # Kết quả đã quay thì KHÔNG sửa / xóa được (chặn ngay ở tầng dữ liệu)
    db.execute(
        """
        CREATE TRIGGER IF NOT EXISTS lottery_no_update BEFORE UPDATE ON lottery_draws
        BEGIN SELECT RAISE(ABORT, 'Kết quả quay thưởng không thể chỉnh sửa'); END
        """
    )
    db.execute(
        """
        CREATE TRIGGER IF NOT EXISTS lottery_no_delete BEFORE DELETE ON lottery_draws
        BEGIN SELECT RAISE(ABORT, 'Kết quả quay thưởng không thể xóa'); END
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS maintenance (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            note        TEXT NOT NULL DEFAULT '',
            start_ts    INTEGER NOT NULL,
            end_ts      INTEGER NOT NULL,
            done        INTEGER NOT NULL DEFAULT 0,
            cancelled   INTEGER NOT NULL DEFAULT 0,
            extended    INTEGER NOT NULL DEFAULT 0,
            tag_role_id INTEGER,
            channel_id  INTEGER,
            message_id  INTEGER,
            last_render TEXT NOT NULL DEFAULT '',
            created_by  INTEGER
        )
        """
    )

    for alter_sql in (
        "ALTER TABLE members ADD COLUMN ntk_partner TEXT",
        "ALTER TABLE events ADD COLUMN reminded INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE rsvp ADD COLUMN note TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE rsvp ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE rsvp ADD COLUMN mode TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_members_discord ON members(discord_id)",
        "CREATE INDEX IF NOT EXISTS idx_rsvp_event ON rsvp(event_id, status)",
    ):
        try:
            db.execute(alter_sql)
        except sqlite3.OperationalError:
            pass
    db.commit()


def get_setting(key: str, default: str = "") -> str:
    row = db.execute("SELECT `value` FROM settings WHERE `key` = ?", (key,)).fetchone()
    if row is not None:
        return row["value"]
    env_map = {
        "admin_id": os.getenv("ADMIN_ID", ""),
        "announce_channel_id": os.getenv("ANNOUNCE_CHANNEL_ID", ""),
    }
    return env_map.get(key, default)


def set_setting(key: str, value: str):
    if db.is_mysql:
        db.execute(
            """
            INSERT INTO settings (`key`, `value`) VALUES (?, ?)
            ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)
            """,
            (key, str(value)),
        )
    else:
        db.execute(
            """
            INSERT INTO settings (`key`, `value`) VALUES (?, ?)
            ON CONFLICT(`key`) DO UPDATE SET `value` = excluded.`value`
            """,
            (key, str(value)),
        )
    db.commit()


def _auto_migrate_sqlite_to_mysql():
    """Nếu đang chạy JawsDB Maria lần đầu (DB trống) và có players.db, tự động chép dữ liệu sang."""
    if not db.is_mysql or not os.path.exists("players.db"):
        return
    if get_setting("migrated_from_sqlite", "") == "1":
        return
    has_data = (
        db.execute("SELECT COUNT(*) FROM members").fetchone()[0] > 0
        or db.execute("SELECT COUNT(*) FROM events").fetchone()[0] > 0
        or db.execute("SELECT COUNT(*) FROM settings").fetchone()[0] > 0
    )
    if has_data:
        return

    src = sqlite3.connect("players.db")
    src.row_factory = sqlite3.Row
    try:
        for r in src.execute("SELECT ign, power, clazz, level, discord_id, ntk_partner, updated_at FROM members"):
            db.execute(
                """
                INSERT INTO members (ign, power, clazz, level, discord_id, ntk_partner, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    power=VALUES(power), clazz=VALUES(clazz), level=VALUES(level),
                    discord_id=VALUES(discord_id), ntk_partner=VALUES(ntk_partner), updated_at=VALUES(updated_at)
                """,
                (r["ign"], r["power"], r["clazz"], r["level"], r["discord_id"], r["ntk_partner"], r["updated_at"]),
            )
        for r in src.execute("SELECT id, title, start_ts, duration, capacity, channel_id, message_id, started, closed, reminded FROM events"):
            db.execute(
                """
                INSERT IGNORE INTO events (id, title, start_ts, duration, capacity, channel_id, message_id, started, closed, reminded)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (r["id"], r["title"], r["start_ts"], r["duration"], r["capacity"], r["channel_id"], r["message_id"], r["started"], r["closed"], r["reminded"]),
            )
        for r in src.execute("SELECT event_id, discord_id, status, note, updated_at, mode FROM rsvp"):
            db.execute(
                """
                INSERT IGNORE INTO rsvp (event_id, discord_id, status, note, updated_at, mode)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (r["event_id"], r["discord_id"], r["status"], r["note"], r["updated_at"], r["mode"]),
            )
        for r in src.execute("SELECT `key`, `value` FROM settings"):
            db.execute(
                "INSERT IGNORE INTO settings (`key`, `value`) VALUES (?, ?)",
                (r["key"], r["value"]),
            )
        for r in src.execute("SELECT id, discord_id, ign, clazz, power, level, created_at FROM pending_requests"):
            db.execute(
                """
                INSERT IGNORE INTO pending_requests (id, discord_id, ign, clazz, power, level, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (r["id"], r["discord_id"], r["ign"], r["clazz"], r["power"], r["level"], r["created_at"]),
            )
        for r in src.execute("SELECT discord_id, username, display_name, updated_at FROM discord_names"):
            db.execute(
                """
                INSERT IGNORE INTO discord_names (discord_id, username, display_name, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (r["discord_id"], r["username"], r["display_name"], r["updated_at"]),
            )
        for r in src.execute("SELECT id, event_id, event_title, drawn_at, drawn_by, num_cards, categories, pool, winners FROM lottery_draws"):
            ev_id = r["event_id"] if r["event_id"] and r["event_id"] > 0 else None
            db.execute(
                """
                INSERT IGNORE INTO lottery_draws (id, event_id, event_title, drawn_at, drawn_by, num_cards, categories, pool, winners)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (r["id"], ev_id, r["event_title"], r["drawn_at"], r["drawn_by"], r["num_cards"], r["categories"], r["pool"], r["winners"]),
            )
        for r in src.execute("SELECT id, title, note, start_ts, end_ts, done, cancelled, extended, tag_role_id, channel_id, message_id, last_render, created_by FROM maintenance"):
            db.execute(
                """
                INSERT IGNORE INTO maintenance (id, title, note, start_ts, end_ts, done, cancelled, extended, tag_role_id, channel_id, message_id, last_render, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (r["id"], r["title"], r["note"], r["start_ts"], r["end_ts"], r["done"], r["cancelled"], r["extended"], r["tag_role_id"], r["channel_id"], r["message_id"], r["last_render"], r["created_by"]),
            )
        db.commit()
        set_setting("migrated_from_sqlite", "1")
        print("[DB] Đã tự động migrate dữ liệu từ players.db sang JawsDB Maria.")
    finally:
        src.close()


_auto_migrate_sqlite_to_mysql()



def get_member_rank(ign: str) -> tuple[int, int]:
    """Lấy thứ hạng lực chiến của nhân vật trong toàn bang."""
    rows = db.execute("SELECT ign FROM members ORDER BY power DESC, ign ASC").fetchall()
    total = len(rows)
    for i, r in enumerate(rows, start=1):
        if r["ign"].lower() == ign.lower():
            return i, total
    return 0, total


# =====================================================
#   ROLE MÔN PHÁI (tự tạo role & tự đổi khi đổi phái)
# =====================================================
def get_sect_role_map() -> dict:
    try:
        data = json.loads(get_setting("sect_roles", "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def sect_roles_enabled() -> bool:
    return get_setting("sect_roles_enabled", "0") == "1"


def _role_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(text))


def sect_of_role_name(name: str):
    """'🩸 Huyết Hà', 'Huyết Hà |', 'HH', 'huyet ha' -> 'Huyết Hà'. Không khớp -> None."""
    key = _role_key(name)
    if not key:
        return None
    for sect, (short, *_r) in SECT_INFO.items():
        if key == _role_key(sect) or key == short.lower():
            return sect
    return None


def get_main_guild():
    gid = os.getenv("GUILD_ID")
    if gid:
        g = bot.get_guild(int(gid))
        if g:
            return g
    return bot.guilds[0] if len(bot.guilds) == 1 else None


async def ensure_sect_roles(guild: discord.Guild) -> tuple[list, list, list]:
    """Tạo role cho mọi môn phái còn thiếu (dùng lại role trùng tên nếu đã có). Trả về (mới tạo, đã có, lỗi)."""
    mapping = get_sect_role_map()
    created, existing, failed = [], [], []
    for sect, (short, icon, _role, color, _ansi) in SECT_INFO.items():
        role = guild.get_role(int(mapping[sect])) if mapping.get(sect) else None
        if not role:
            # Dùng lại role server đã có cho phái này (vd '🩸 Huyết Hà', 'HH'), không tạo trùng
            same = [r for r in guild.roles if not r.managed and sect_of_role_name(r.name) == sect]
            role = discord.utils.get(same, name=sect) or (same[0] if same else None)
        if role:
            existing.append(sect)
        else:
            try:
                role = await guild.create_role(
                    name=sect,
                    colour=discord.Colour(color),
                    mentionable=True,
                    reason="Tạo role môn phái tự động",
                )
                created.append(sect)
            except discord.HTTPException:
                failed.append(sect)
                continue
        mapping[sect] = str(role.id)
    set_setting("sect_roles", json.dumps(mapping, ensure_ascii=False))
    set_setting("sect_roles_enabled", "1")
    return created, existing, failed


def main_sect_of(user_id: int):
    row = db.execute(
        "SELECT clazz FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (user_id,)
    ).fetchone()
    return normalize_sect(row["clazz"]) if row else None


async def sync_sect_role(guild: discord.Guild, user_id: int) -> str:
    """Gắn đúng 1 role môn phái theo nhân vật chính (lực chiến cao nhất), gỡ các role phái khác.
    Trả về: 'ok', 'same', 'skip', 'fail'."""
    if not guild or not sect_roles_enabled():
        return "skip"
    mapping = get_sect_role_map()
    sect_roles = {sect: guild.get_role(int(rid)) for sect, rid in mapping.items() if rid}
    sect_roles = {s: r for s, r in sect_roles.items() if r}
    if not sect_roles:
        return "skip"
    try:
        member = guild.get_member(user_id) or await guild.fetch_member(user_id)
    except discord.HTTPException:
        return "skip"

    want = sect_roles.get(main_sect_of(user_id))
    managed_ids = {r.id for r in sect_roles.values()}
    to_remove = [
        r for r in member.roles
        if r != want and not r.managed and (r.id in managed_ids or sect_of_role_name(r.name))
    ]
    to_add = [want] if want and want not in member.roles else []
    if not to_remove and not to_add:
        return "same"
    try:
        if to_remove:
            await member.remove_roles(*to_remove, reason="Đổi môn phái")
        if to_add:
            await member.add_roles(*to_add, reason="Đồng bộ role môn phái")
        return "ok"
    except discord.HTTPException:
        return "fail"


async def sync_all_sect_roles(guild: discord.Guild) -> dict:
    result = {"ok": 0, "same": 0, "skip": 0, "fail": 0}
    if not guild or not sect_roles_enabled():
        return result
    ids = [r[0] for r in db.execute("SELECT DISTINCT discord_id FROM members WHERE discord_id IS NOT NULL")]
    for uid in ids:
        result[await sync_sect_role(guild, uid)] += 1
    return result


def sect_options(current: str = None) -> list:
    return [
        discord.SelectOption(
            label=sect, value=sect, emoji=icon, description=f"{short} · {role}",
            default=(sect == normalize_sect(current or "")),
        )
        for sect, (short, icon, role, _c, _a) in SECT_INFO.items()
    ][:25]


async def apply_sect_change(interaction: discord.Interaction, ign: str, new_sect: str) -> str:
    row = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
    if not row:
        return "❌ Nhân vật không còn tồn tại."
    if row["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild:
        return "⚠️ Bạn chỉ đổi được môn phái của nhân vật của chính mình."
    old = normalize_sect(row["clazz"])
    db.execute("UPDATE members SET clazz = ?, updated_at = ? WHERE ign = ?", (new_sect, now(), row["ign"]))
    db.commit()
    _s, icon, role_name, _c, _a = get_sect(new_sect)
    msg = f"✅ **{row['ign']}**: `{old}` ➜ {icon} **{new_sect}** (*{role_name}*)"
    if row["discord_id"]:
        res = await sync_sect_role(interaction.guild or get_main_guild(), row["discord_id"])
        if res == "ok":
            msg += "\n🎭 Đã đổi role môn phái trên Discord."
        elif res == "fail":
            msg += "\n⚠️ Chưa đổi được role: hãy kéo role của Bot lên cao hơn các role môn phái."
    msg += "\n-# Lần nhập danh sách bang tiếp theo sẽ lấy môn phái theo file trong game."
    return msg


class SectPickerView(discord.ui.LayoutView):
    def __init__(self, ign: str, current: str):
        super().__init__(timeout=300)
        self.ign = ign
        box = discord.ui.Container(accent_colour=discord.Colour(get_sect(current)[3]))
        box.add_item(
            discord.ui.TextDisplay(
                f"## 🔄 Đổi Môn Phái\n**{ign}** đang là `{normalize_sect(current)}`.\n"
                "Chọn môn phái mới bên dưới, bot sẽ tự đổi role môn phái cho bạn."
            )
        )
        sel = discord.ui.Select(placeholder="🎭 Chọn môn phái mới...", options=sect_options(current))

        async def on_pick(interaction: discord.Interaction):
            await interaction.response.defer()
            msg = await apply_sect_change(interaction, self.ign, sel.values[0])
            fresh = db.execute("SELECT * FROM members WHERE ign = ?", (self.ign,)).fetchone()
            if fresh:
                await interaction.edit_original_response(
                    view=ProfileLayout(fresh, header_title="🔄 Đã Đổi Môn Phái", extra_notes=[msg])
                )
            else:
                await interaction.followup.send(msg, ephemeral=True)

        sel.callback = on_pick
        row = discord.ui.ActionRow()
        row.add_item(sel)
        box.add_item(row)
        self.add_item(box)


async def grant_member_role_and_nick(guild: discord.Guild, user_id: int, ign: str = None) -> list[str]:
    """Tự động cấp Role Thành Viên Bang (và gỡ Role Khách nếu có) khi báo danh thành công."""
    notes = []
    if not guild:
        return notes
    member = guild.get_member(user_id)
    if not member:
        try:
            member = await guild.fetch_member(user_id)
        except discord.HTTPException:
            return notes

    member_role_id = get_setting("member_role_id", "")
    guest_role_id = get_setting("guest_role_id", "")

    if member_role_id:
        role = guild.get_role(int(member_role_id))
        if role and role not in member.roles:
            try:
                await member.add_roles(role, reason=f"Báo danh nhân vật bang: {ign}")
                notes.append(f"🎖️ Đã cấp role <@&{role.id}>")
            except discord.HTTPException:
                notes.append(f"⚠️ Chưa cấp được role <@&{role.id}> (Hãy kéo Role của Bot lên cao hơn)")

    if guest_role_id:
        g_role = guild.get_role(int(guest_role_id))
        if g_role and g_role in member.roles:
            try:
                await member.remove_roles(g_role, reason="Đã trở thành thành viên chính thức của bang")
            except discord.HTTPException:
                pass

    if ign and get_setting("auto_nickname", "1") == "1":
        try:
            if member.display_name != ign:
                await member.edit(nick=ign[:32], reason="Đồng bộ tên nhân vật trong bang")
                notes.append(f"🏷️ Đã đổi biệt danh thành **{ign}**")
        except discord.HTTPException:
            pass

    if await sync_sect_role(guild, user_id) == "ok":
        notes.append(f"🎭 Đã gắn role môn phái **{main_sect_of(user_id)}**")

    return notes


# =====================================================
#     HÀM XỬ LÝ NHẬP CSV DÙNG CHUNG (/nhap & DM)
# =====================================================
def process_csv_import(raw_text: str, xoa_nguoi_da_roi: bool = True) -> dict:
    raw = raw_text.replace(";", ",").replace("\t", ",")
    before_rows = db.execute("SELECT ign, power, clazz FROM members").fetchall()
    before_count = len(before_rows)

    added_names = []
    updated_count = 0
    seen = set()

    for cols in csv.reader(io.StringIO(raw)):
        cols = [c.strip() for c in cols]
        if len(cols) == 1 and "," in cols[0]:
            cols = [c.strip() for c in next(csv.reader([cols[0]]))]
        if not cols or not cols[0]:
            continue
        ten = " ".join(cols[0].split())
        power = to_int(cols[1]) if len(cols) > 1 else 0
        clazz = normalize_sect(cols[2]) if len(cols) > 2 and cols[2] else "?"
        level = to_int(cols[3], 1) if len(cols) > 3 else 1

        if len(cols) > 1 and cols[1] and not re.search(r"\d", cols[1]):
            continue

        exists = db.execute("SELECT 1 FROM members WHERE ign = ?", (ten,)).fetchone()
        if not exists:
            # Cùng một người nhưng khác dấu / hoa thường / khoảng trắng (vd 'Lăng' ↔ 'Lãng'):
            # đổi tên theo file game, GIỮ liên kết Discord & Nhất Tuyến Khiên
            key = fold(ten).replace(" ", "")
            hits = [
                r["ign"] for r in db.execute("SELECT ign FROM members").fetchall()
                if fold(r["ign"]).replace(" ", "") == key and r["ign"].lower() not in seen
            ]
            if len(hits) == 1:
                db.execute("UPDATE members SET ign = ? WHERE ign = ?", (ten, hits[0]))
                db.execute("UPDATE members SET ntk_partner = ? WHERE ntk_partner = ?", (ten, hits[0]))
                exists = True
        seen.add(ten.lower())
        if db.is_mysql:
            db.execute(
                """
                INSERT INTO members (ign, power, clazz, level, discord_id, updated_at)
                VALUES (?, ?, ?, ?, NULL, ?)
                ON DUPLICATE KEY UPDATE
                    power=VALUES(power), clazz=VALUES(clazz),
                    level=VALUES(level), updated_at=VALUES(updated_at)
                """,
                (ten, power, clazz, level, now()),
            )
        else:
            db.execute(
                """
                INSERT INTO members (ign, power, clazz, level, discord_id, updated_at)
                VALUES (?, ?, ?, ?, NULL, ?)
                ON CONFLICT(ign) DO UPDATE SET
                    power=excluded.power, clazz=excluded.clazz,
                    level=excluded.level, updated_at=excluded.updated_at
                """,
                (ten, power, clazz, level, now()),
            )
        if exists:
            updated_count += 1
        else:
            added_names.append(f"{ten} ({clazz})")
    db.commit()

    removed_names = []
    left_links = []  # người rời bang đã liên kết Discord
    safety_blocked = False

    if xoa_nguoi_da_roi and seen:
        current = db.execute("SELECT ign, clazz, discord_id FROM members").fetchall()
        missing = [
            r for r in current if " ".join(r["ign"].split()).lower() not in seen
        ]
        if before_count > 0 and len(seen) < before_count * 0.5:
            safety_blocked = True
        elif missing:
            for r in missing:
                removed_names.append(f"{r['ign']} ({r['clazz']})")
                if r["discord_id"]:
                    left_links.append({"ign": r["ign"], "discord_id": r["discord_id"]})
                db.execute("DELETE FROM members WHERE ign = ?", (r["ign"],))
            db.execute(
                "DELETE FROM rsvp WHERE discord_id NOT IN (SELECT discord_id FROM members WHERE discord_id IS NOT NULL)"
            )
            db.commit()
            # Chỉ chờ hạ quyền những người KHÔNG còn nhân vật nào khác trong bang (vd: có nick phụ)
            still_linked = {
                r[0]
                for r in db.execute("SELECT DISTINCT discord_id FROM members WHERE discord_id IS NOT NULL")
            }
            add_pending_demotions([l for l in left_links if l["discord_id"] not in still_linked])

    diff_data = {
        "sync_time": now(),
        "sync_ts": int(time.time()),
        "added": added_names,
        "removed": removed_names,
        "updated": updated_count,
        "total_in_file": len(seen),
        "safety_blocked": safety_blocked,
    }
    set_setting("latest_csv_diff", json.dumps(diff_data, ensure_ascii=False))
    return diff_data


def build_import_result_layout(diff: dict, title: str = "## 📥 Nhập Danh Sách Bang Thành Công") -> discord.ui.LayoutView:
    box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
    box.add_item(discord.ui.TextDisplay(title))
    box.add_item(
        discord.ui.TextDisplay(
            f"✨ **Thành viên mới:** `{len(diff['added'])}` người\n"
            f"🔄 **Cập nhật chỉ số:** `{diff['updated']}` người\n"
            f"🚪 **Đã rời bang:** `{len(diff['removed'])}` người\n"
            f"👥 **Tổng quân số trong file:** `{diff['total_in_file']}` người"
        )
    )

    if diff["added"]:
        shown_add = ", ".join(diff["added"][:20])
        more_add = f" … (+{len(diff['added']) - 20})" if len(diff["added"]) > 20 else ""
        box.add_item(discord.ui.Separator())
        box.add_item(discord.ui.TextDisplay(f"🆕 **Gia nhập bang:** {shown_add}{more_add}"))

    if diff["safety_blocked"]:
        box.add_item(discord.ui.Separator())
        box.add_item(
            discord.ui.TextDisplay(
                "⚠️ **Chốt an toàn:** File có ít hơn 50% quân số hiện tại nên bot **không tự động xóa** để tránh xóa nhầm."
            )
        )
    elif diff["removed"]:
        shown_rem = ", ".join(diff["removed"][:20])
        more_rem = f" … (+{len(diff['removed']) - 20})" if len(diff["removed"]) > 20 else ""
        box.add_item(discord.ui.Separator())
        box.add_item(discord.ui.TextDisplay(f"🚪 **Đã xóa người rời bang:** {shown_rem}{more_rem}"))

    box.add_item(
        discord.ui.TextDisplay(
            f"-# 🕒 Đồng bộ lúc {diff['sync_time']} · Dữ liệu đã sẵn sàng cho bản tin sáng Thứ 2"
        )
    )
    pend = effective_pending()
    if pend:
        box.add_item(discord.ui.Separator())
        box.add_item(
            discord.ui.TextDisplay(
                f"👥 **{len(pend)}** người đã rời bang vẫn còn role thành viên trên Discord. "
                "Bấm nút bên dưới để xem và hạ quyền (gỡ role bang, cấp role **Kẻ lạ mặt**)."
            )
        )
        btn_demote = discord.ui.Button(
            label=f"Hạ quyền {len(pend)} người rời bang", emoji="🚪", style=discord.ButtonStyle.danger
        )

        async def open_demote(inter: discord.Interaction):
            await inter.response.send_message(view=DemoteLayout(), ephemeral=True)

        btn_demote.callback = open_demote
        demote_row = discord.ui.ActionRow()
        demote_row.add_item(btn_demote)
        box.add_item(demote_row)

    view = discord.ui.LayoutView(timeout=300)
    view.add_item(box)
    return view


# =====================================================
#   HẠ QUYỀN NGƯỜI ĐÃ RỜI BANG (gỡ role bang → role Kẻ lạ mặt)
# =====================================================
def get_pending_demotions() -> list:
    try:
        data = json.loads(get_setting("pending_demotions", "[]") or "[]")
    except json.JSONDecodeError:
        return []
    return [d for d in data if isinstance(d, dict) and d.get("discord_id")]


def set_pending_demotions(items: list):
    set_setting("pending_demotions", json.dumps(items, ensure_ascii=False))


def add_pending_demotions(new_items: list):
    cur = {d["discord_id"]: d for d in get_pending_demotions()}
    for d in new_items:
        cur[d["discord_id"]] = d
    set_pending_demotions(list(cur.values()))


def effective_pending() -> list:
    """Bỏ những người vừa được gán lại nhân vật khác (vd: chỉ đổi tên trong game)."""
    linked = {
        r[0]
        for r in db.execute("SELECT DISTINCT discord_id FROM members WHERE discord_id IS NOT NULL")
    }
    return [d for d in get_pending_demotions() if d["discord_id"] not in linked]


def resolve_guild(interaction: discord.Interaction):
    if interaction.guild:
        return interaction.guild
    gid = os.getenv("GUILD_ID")
    if gid:
        return bot.get_guild(int(gid))
    return bot.guilds[0] if len(bot.guilds) == 1 else None


async def is_guild_admin(guild: discord.Guild, user_id: int) -> bool:
    if get_setting("admin_id", "") == str(user_id):
        return True
    try:
        m = guild.get_member(user_id) or await guild.fetch_member(user_id)
    except discord.HTTPException:
        return False
    return m.guild_permissions.manage_guild


def simple_layout(text: str, color: int = 0x95A5A6, timeout: int = 300) -> discord.ui.LayoutView:
    box = discord.ui.Container(accent_colour=discord.Colour(color))
    box.add_item(discord.ui.TextDisplay(text))
    view = discord.ui.LayoutView(timeout=timeout)
    view.add_item(box)
    return view


# =====================================================
#   TRA USERNAME / ID DISCORD (có lưu đệm để khỏi hỏi lại)
# =====================================================
NAME_CACHE_TTL = 3 * 24 * 3600  # làm mới username sau 3 ngày (người dùng có thể đổi tên)


def get_discord_names(ids) -> dict:
    """Trả về {discord_id: (username, tên hiển thị)} từ bộ nhớ đệm."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = db.execute(
        f"SELECT discord_id, username, display_name FROM discord_names WHERE discord_id IN ({marks})",
        ids,
    ).fetchall()
    return {r["discord_id"]: (r["username"], r["display_name"]) for r in rows}


def uncached_discord_ids(ids) -> list:
    ids = [int(i) for i in ids if i]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    cutoff = int(time.time()) - NAME_CACHE_TTL
    fresh = {
        r[0]
        for r in db.execute(
            f"SELECT discord_id FROM discord_names WHERE updated_at >= ? AND discord_id IN ({marks})",
            [cutoff, *ids],
        )
    }
    return [i for i in ids if i not in fresh]


async def ensure_discord_names(ids):
    """Hỏi Discord username của những ID chưa có trong bộ nhớ đệm."""
    missing = uncached_discord_ids(ids)
    if not missing:
        return

    async def fetch(i):
        try:
            u = await bot.fetch_user(i)
            return i, u.name, (u.global_name or u.name)
        except discord.HTTPException:
            return i, "", ""  # tài khoản đã xóa / không tra được: nhớ luôn để khỏi hỏi lại liên tục

    results = await asyncio.gather(*(fetch(i) for i in missing))
    ts = int(time.time())
    for i, name, disp in results:
        if db.is_mysql:
            db.execute(
                """
                INSERT INTO discord_names (discord_id, username, display_name, updated_at)
                VALUES (?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    username = VALUES(username),
                    display_name = VALUES(display_name),
                    updated_at = VALUES(updated_at)
                """,
                (i, name, disp, ts),
            )
        else:
            db.execute(
                """
                INSERT INTO discord_names (discord_id, username, display_name, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(discord_id) DO UPDATE SET
                    username = excluded.username,
                    display_name = excluded.display_name,
                    updated_at = excluded.updated_at
                """,
                (i, name, disp, ts),
            )
    db.commit()


class DemoteLayout(discord.ui.LayoutView):
    """Xem danh sách người rời bang, chọn người giữ lại, rồi xác nhận hạ quyền."""

    def __init__(self, keep=None):
        super().__init__(timeout=900)
        self.keep = set(keep or [])
        self.keep_select = None
        self.role_select = None
        self.build()

    def build(self):
        self.clear_items()
        all_pend = effective_pending()
        pend = all_pend[:25]
        stranger_id = get_setting("stranger_role_id", "")
        member_id = get_setting("member_role_id", "")

        box = discord.ui.Container(accent_colour=discord.Colour(0xE74C3C))
        box.add_item(discord.ui.TextDisplay("## 🚪 Hạ Quyền Người Đã Rời Bang"))

        if not pend:
            box.add_item(discord.ui.TextDisplay("✅ Không còn ai cần xử lý."))
            self.add_item(box)
            return

        lines = []
        for p in pend:
            tag = " — 🛡️ **giữ lại**" if p["discord_id"] in self.keep else ""
            lines.append(f"• <@{p['discord_id']}> · {p['ign']}{tag}")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        if len(all_pend) > 25:
            box.add_item(
                discord.ui.TextDisplay(f"-# Đang hiện 25/{len(all_pend)} người, xử lý xong sẽ hiện tiếp.")
            )
        box.add_item(discord.ui.Separator())

        role_line = (
            f"🎭 **Sẽ cấp role:** <@&{stranger_id}>"
            if stranger_id
            else "⚠️ **Chưa chọn role Kẻ lạ mặt**, hãy chọn ở ô bên dưới."
        )
        member_line = (
            f"🎖️ **Sẽ gỡ role:** <@&{member_id}>"
            if member_id
            else "ℹ️ Chưa cài role thành viên bang nên bot chỉ cấp role Kẻ lạ mặt."
        )
        box.add_item(
            discord.ui.TextDisplay(
                f"{role_line}\n{member_line}\n"
                "-# Người đã rời bang theo list mới nhưng chỉ ĐỔI TÊN nhân vật thì hãy chọn **giữ lại** "
                "rồi dùng `/gan_nhanvat` để gán tên mới cho họ."
            )
        )

        self.keep_select = discord.ui.Select(
            placeholder="🛡️ Chọn người KHÔNG hạ quyền (nếu có)",
            min_values=0,
            max_values=len(pend),
            options=[
                discord.SelectOption(
                    label=p["ign"][:100],
                    value=str(p["discord_id"]),
                    default=(p["discord_id"] in self.keep),
                )
                for p in pend
            ],
        )
        self.keep_select.callback = self.on_keep
        row1 = discord.ui.ActionRow()
        row1.add_item(self.keep_select)
        box.add_item(row1)

        self.role_select = discord.ui.RoleSelect(
            placeholder="🎭 Chọn role Kẻ lạ mặt (chọn 1 lần là bot nhớ)", min_values=1, max_values=1
        )
        self.role_select.callback = self.on_role
        row2 = discord.ui.ActionRow()
        row2.add_item(self.role_select)
        box.add_item(row2)

        n = len([p for p in pend if p["discord_id"] not in self.keep])
        btn_ok = discord.ui.Button(
            label=f"Xác nhận hạ quyền {n} người",
            emoji="✅",
            style=discord.ButtonStyle.danger,
            disabled=(not stranger_id or n == 0),
        )
        btn_ok.callback = self.on_confirm
        btn_later = discord.ui.Button(label="Để sau", style=discord.ButtonStyle.secondary)
        btn_later.callback = self.on_later
        row3 = discord.ui.ActionRow()
        row3.add_item(btn_ok)
        row3.add_item(btn_later)
        box.add_item(row3)

        self.add_item(box)

    async def on_keep(self, interaction: discord.Interaction):
        self.keep = {int(v) for v in self.keep_select.values}
        self.build()
        await interaction.response.edit_message(view=self)

    async def on_role(self, interaction: discord.Interaction):
        role = self.role_select.values[0]
        set_setting("stranger_role_id", str(role.id))
        self.build()
        await interaction.response.edit_message(view=self)

    async def on_later(self, interaction: discord.Interaction):
        await interaction.response.edit_message(
            view=simple_layout("⏳ Đã để sau. Khi cần, gõ `/xu_ly_roi_bang` để xử lý tiếp.")
        )

    async def on_confirm(self, interaction: discord.Interaction):
        guild = resolve_guild(interaction)
        if not guild:
            await interaction.response.send_message("❌ Không xác định được server.", ephemeral=True)
            return
        if not await is_guild_admin(guild, interaction.user.id):
            await interaction.response.send_message("🔒 Chỉ Quản trị viên mới được hạ quyền.", ephemeral=True)
            return
        stranger_id = get_setting("stranger_role_id", "")
        stranger = guild.get_role(int(stranger_id)) if stranger_id else None
        if not stranger:
            await interaction.response.send_message(
                "⚠️ Role Kẻ lạ mặt chưa được chọn hoặc không còn tồn tại.", ephemeral=True
            )
            return

        await interaction.response.defer()
        member_id = get_setting("member_role_id", "")
        member_role = guild.get_role(int(member_id)) if member_id else None

        done, kept, gone, failed, remaining = [], [], [], [], []
        for p in effective_pending():
            did = p["discord_id"]
            if did in self.keep:
                kept.append(p)  # admin đã quyết định giữ -> bỏ khỏi hàng chờ
                continue
            try:
                m = await guild.fetch_member(did)
            except discord.NotFound:
                gone.append(p)  # đã tự rời server
                continue
            except discord.HTTPException:
                failed.append(p)
                remaining.append(p)
                continue
            try:
                if member_role and member_role in m.roles:
                    await m.remove_roles(member_role, reason="Đã rời bang (theo danh sách mới)")
                if stranger not in m.roles:
                    await m.add_roles(stranger, reason="Đã rời bang (theo danh sách mới)")
                if m.nick and fold(m.nick) == fold(p["ign"]):
                    await m.edit(nick=None, reason="Đã rời bang, trả lại biệt danh")
                done.append(p)
            except discord.HTTPException:
                failed.append(p)
                remaining.append(p)

        set_pending_demotions(remaining)

        parts = [f"## ✅ Đã Hạ Quyền {len(done)} Người"]
        if done:
            parts.append(", ".join(f"<@{p['discord_id']}>" for p in done[:30]))
        if kept:
            parts.append(f"🛡️ **Giữ lại:** {', '.join(p['ign'] for p in kept[:20])}")
        if gone:
            parts.append(f"🚶 **Đã tự rời server:** {len(gone)} người")
        if failed:
            parts.append(
                f"⚠️ **Lỗi {len(failed)} người:** hãy kéo role của Bot lên cao hơn các role này "
                "và cấp quyền *Manage Roles*, rồi gõ `/xu_ly_roi_bang` để thử lại."
            )
        await interaction.edit_original_response(view=simple_layout("\n".join(parts), 0x2ECC71))


# =====================================================
#     THẺ HỒ SƠ (COMPONENTS V2) & MODAL SỬA CHỈ SỐ
# =====================================================
class UpdateStatsModal(discord.ui.Modal):
    def __init__(self, ign: str, current_power: int, current_level: int, event_id: int = None):
        super().__init__(title=f"Cập nhật chỉ số: {ign[:22]}")
        self.ign = ign
        self.event_id = event_id

        self.power_input = discord.ui.TextInput(
            label="Lực chiến mới (Có thể gõ 165000 hoặc 165,000)",
            placeholder="Ví dụ: 165000",
            default=str(current_power),
            min_length=1,
            max_length=12,
            required=True,
        )
        self.level_input = discord.ui.TextInput(
            label="Cấp độ nhân vật (Level)",
            placeholder="Ví dụ: 69",
            default=str(current_level),
            min_length=1,
            max_length=4,
            required=True,
        )
        self.add_item(self.power_input)
        self.add_item(self.level_input)

    async def on_submit(self, interaction: discord.Interaction):
        new_power = to_int(self.power_input.value, -1)
        new_level = to_int(self.level_input.value, -1)
        if new_power < 0 or new_level <= 0:
            await interaction.response.send_message("❌ Số liệu nhập vào không hợp lệ!", ephemeral=True)
            return

        db.execute(
            "UPDATE members SET power = ?, level = ?, updated_at = ? WHERE ign = ?",
            (new_power, new_level, now(), self.ign),
        )
        db.commit()

        row = db.execute("SELECT * FROM members WHERE ign = ?", (self.ign,)).fetchone()
        profile_view = ProfileLayout(row, header_title="✅ Đã Cập Nhật Chỉ Số Thành Công")

        if self.event_id:
            await interaction.response.edit_message(view=EventLayout(self.event_id))
            await interaction.followup.send(view=profile_view, ephemeral=True)
        else:
            await interaction.response.edit_message(view=profile_view)


class ProfileLayout(discord.ui.LayoutView):
    """Thẻ Hồ Sơ Nhân Vật thiết kế bằng Components V2 hiện đại."""

    def __init__(self, row: sqlite3.Row, header_title: str = "🎴 Hồ Sơ Bang Chúng", extra_notes: list[str] = None):
        super().__init__(timeout=300)
        ign = row["ign"]
        short, icon, role_name, color, _ = get_sect(row["clazz"])
        rank, total = get_member_rank(ign)
        who = f"<@{row['discord_id']}>" if row["discord_id"] else "⚪ *Chưa liên kết Discord*"
        ntk = f"🧶 **{row['ntk_partner']}**" if row["ntk_partner"] else "*Chưa gắn*"

        box = discord.ui.Container(accent_colour=discord.Colour(color))
        box.add_item(discord.ui.TextDisplay(f"## {header_title}\n### {icon} {ign}  ·  `{row['clazz']}` (*{role_name}*)"))
        box.add_item(discord.ui.Separator())

        stats_text = (
            f"⚔️ **Lực chiến:** `{row['power']:,}`\n"
            f"🏆 **Xếp hạng bang:** `#{rank} / {total}`\n"
            f"🆙 **Cấp độ:** `Lv.{row['level']}`\n"
            f"🧶 **Nhất Tuyến Khiên:** {ntk}\n"
            f"👤 **Discord:** {who}"
        )
        if extra_notes:
            stats_text += "\n" + "\n".join(extra_notes)

        btn_edit = discord.ui.Button(
            label="Sửa Lực Chiến",
            emoji="⚡",
            style=discord.ButtonStyle.primary,
        )

        async def on_edit(interaction: discord.Interaction):
            fresh = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
            if not fresh:
                await interaction.response.send_message("❌ Nhân vật không còn tồn tại.", ephemeral=True)
                return
            if fresh["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild:
                await interaction.response.send_message(
                    "⚠️ Bạn chỉ có thể chỉnh sửa chỉ số nhân vật của chính mình.", ephemeral=True
                )
                return
            await interaction.response.send_modal(
                UpdateStatsModal(fresh["ign"], fresh["power"], fresh["level"])
            )

        btn_edit.callback = on_edit
        box.add_item(discord.ui.Section(discord.ui.TextDisplay(stats_text), accessory=btn_edit))

        btn_sect = discord.ui.Button(label="Đổi môn phái", emoji="🔄", style=discord.ButtonStyle.secondary)

        async def on_sect(interaction: discord.Interaction):
            fresh = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
            if not fresh:
                await interaction.response.send_message("❌ Nhân vật không còn tồn tại.", ephemeral=True)
                return
            if fresh["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild:
                await interaction.response.send_message(
                    "⚠️ Bạn chỉ đổi được môn phái của nhân vật của chính mình.", ephemeral=True
                )
                return
            await interaction.response.send_message(
                view=SectPickerView(fresh["ign"], fresh["clazz"]), ephemeral=True
            )

        btn_sect.callback = on_sect
        sect_row = discord.ui.ActionRow()
        sect_row.add_item(btn_sect)
        box.add_item(sect_row)
        box.add_item(discord.ui.TextDisplay(f"-# 🕒 Cập nhật lần cuối: {row['updated_at']} · Nghịch Thủy Hàn"))
        self.add_item(box)


# =====================================================
#   UI CHỌN TÊN NHÂN VẬT & NHẤT TUYẾN KHIÊN TRỰC TIẾP
#   (Hiển thị tới 75 tên cùng lúc qua 3 thanh chọn A-Z)
# =====================================================
class SearchNameModal(discord.ui.Modal):
    """Modal tìm kiếm nhanh tên nhân vật ngay trong giao diện."""

    def __init__(self, picker_view: "InteractiveMemberPicker", is_initial: bool = False):
        if picker_view.mode == "ntk":
            title = "🧶 Tìm tên Nhất Tuyến Khiên"
            placeholder = "VD: Quốc, Miêu... (bỏ trống để xem toàn bộ A-Z)"
        else:
            title = "🔍 Tìm tên nhân vật báo danh"
            placeholder = "VD: Quốc, Miêu, Tố Vấn... (bỏ trống để xem tất cả)"
        super().__init__(title=title)
        self.picker_view = picker_view
        self.is_initial = is_initial
        self.query_input = discord.ui.TextInput(
            label="Nhập vài chữ trong tên nhân vật",
            placeholder=placeholder,
            default=picker_view.search_query,
            required=False,
            max_length=40,
        )
        self.add_item(self.query_input)

    async def on_submit(self, interaction: discord.Interaction):
        query = self.query_input.value.strip()
        self.picker_view.search_query = query
        self.picker_view.page = 0

        if query:
            rows = self.picker_view.get_filtered_rows()
            key = fold(query)
            exact = [r for r in rows if fold(r["ign"]) == key]
            if len(exact) == 1:
                await self.picker_view.apply_selection(
                    interaction, exact[0]["ign"], send_new=self.is_initial
                )
                return

        self.picker_view.build_ui()
        if self.is_initial:
            await interaction.response.send_message(view=self.picker_view, ephemeral=True)
        else:
            await interaction.response.edit_message(view=self.picker_view)


class RequestJoinModal(discord.ui.Modal):
    """Modal cho người mới vào bang chưa có tên trong file CSV gửi yêu cầu chờ Quản lý duyệt."""

    def __init__(self, event_id: int = None):
        super().__init__(title="📝 Xin vào bang (Chờ Quản lý duyệt)")
        self.event_id = event_id
        self.ign_input = discord.ui.TextInput(
            label="Tên nhân vật chính xác trong game",
            placeholder="Nhập đúng tên nhân vật của bạn...",
            min_length=2,
            max_length=32,
            required=True,
        )
        self.clazz_input = discord.ui.TextInput(
            label="Môn phái",
            placeholder="VD: Tố Vấn, Thiết Y, Huyết Hà, Thần Tương, Cửu Linh...",
            min_length=2,
            max_length=20,
            required=True,
        )
        self.power_input = discord.ui.TextInput(
            label="Lực chiến hiện tại",
            placeholder="VD: 155000",
            required=True,
            max_length=10,
        )
        self.add_item(self.ign_input)
        self.add_item(self.clazz_input)
        self.add_item(self.power_input)

    async def on_submit(self, interaction: discord.Interaction):
        ign = " ".join(self.ign_input.value.split())
        clazz = normalize_sect(self.clazz_input.value)
        power = to_int(self.power_input.value, 0)

        existing = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
        if existing and not existing["discord_id"]:
            db.execute(
                "UPDATE members SET discord_id = ?, power = ?, updated_at = ? WHERE ign = ?",
                (interaction.user.id, power or existing["power"], now(), existing["ign"]),
            )
            db.commit()
            notes = await grant_member_role_and_nick(interaction.guild, interaction.user.id, existing["ign"])
            updated = db.execute("SELECT * FROM members WHERE ign = ?", (existing["ign"],)).fetchone()
            await interaction.response.edit_message(
                view=ProfileLayout(updated, header_title="✅ Đã Tìm Thấy & Vào Bang Ngay!", extra_notes=notes)
            )
            return

        cur = db.execute(
            "INSERT INTO pending_requests (discord_id, ign, clazz, power, level, created_at) VALUES (?, ?, ?, ?, 69, ?)",
            (interaction.user.id, ign, clazz, power, now()),
        )
        db.commit()
        req_id = cur.lastrowid

        approval_view = AdminApprovalLayout(req_id, interaction.guild.id if interaction.guild else 0)
        sent_to_admin = False

        approve_chan_id = get_setting("approve_channel_id", "") or get_setting("announce_channel_id", "")
        if approve_chan_id:
            try:
                ch = bot.get_channel(int(approve_chan_id)) or await bot.fetch_channel(int(approve_chan_id))
                await ch.send(view=approval_view)
                sent_to_admin = True
            except discord.HTTPException:
                pass

        admin_id = get_setting("admin_id", "")
        if admin_id and not sent_to_admin:
            try:
                adm = bot.get_user(int(admin_id)) or await bot.fetch_user(int(admin_id))
                await adm.send(view=approval_view)
                sent_to_admin = True
            except discord.HTTPException:
                pass

        box = discord.ui.Container(accent_colour=discord.Colour(0xF39C12))
        box.add_item(
            discord.ui.TextDisplay(
                "## ⏳ Đã Gửi Yêu Cầu Chờ Quản Lý Duyệt\n"
                f"Nhân vật **{ign}** (`{clazz}` · ⚔️ `{power:,}`) chưa có trong danh sách CSV hiện tại.\n"
                "Hệ thống đã gửi thông báo cho **Ban Quản Lý** duyệt. Ngay khi được duyệt, bạn sẽ tự động được cấp Role thành viên bang!"
            )
        )
        view = discord.ui.LayoutView(timeout=180)
        view.add_item(box)
        await interaction.response.edit_message(view=view)


class AdminApprovalLayout(discord.ui.LayoutView):
    """Bảng để Quản lý bấm Duyệt hoặc Từ chối khi có thành viên mới chưa có tên trong CSV."""

    def __init__(self, req_id: int, guild_id: int):
        super().__init__(timeout=None)
        req = db.execute("SELECT * FROM pending_requests WHERE id = ?", (req_id,)).fetchone()
        if not req:
            return
        _, icon, _, _, _ = get_sect(req["clazz"])
        box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
        box.add_item(
            discord.ui.TextDisplay(
                f"## 📩 Yêu Cầu Xin Vào Bang Mới (#{req_id})\n"
                f"👤 **Tài khoản Discord:** <@{req['discord_id']}>\n"
                f"🎴 **Tên nhân vật:** {icon} **{req['ign']}**\n"
                f"🎭 **Môn phái:** `{req['clazz']}`   ·   ⚔️ **Lực chiến:** `{req['power']:,}`\n"
                f"🕒 **Gửi lúc:** `{req['created_at']}`"
            )
        )
        box.add_item(discord.ui.Separator())

        row = discord.ui.ActionRow()
        btn_ok = discord.ui.Button(
            label="Duyệt vào bang & Cấp Role",
            emoji="✅",
            style=discord.ButtonStyle.success,
            custom_id=f"req_ok:{req_id}:{guild_id}",
        )
        btn_no = discord.ui.Button(
            label="Từ chối",
            emoji="❌",
            style=discord.ButtonStyle.danger,
            custom_id=f"req_no:{req_id}:{guild_id}",
        )

        async def on_ok(inter: discord.Interaction):
            await handle_approval_action(inter, req_id, guild_id, approve=True)

        async def on_no(inter: discord.Interaction):
            await handle_approval_action(inter, req_id, guild_id, approve=False)

        btn_ok.callback = on_ok
        btn_no.callback = on_no
        row.add_item(btn_ok)
        row.add_item(btn_no)
        box.add_item(row)
        self.add_item(box)


async def handle_approval_action(interaction: discord.Interaction, req_id: int, guild_id: int, approve: bool):
    if interaction.guild and not interaction.permissions.manage_guild:
        await interaction.response.send_message("🔒 Chỉ Quản lý bang mới có quyền duyệt!", ephemeral=True)
        return

    req = db.execute("SELECT * FROM pending_requests WHERE id = ?", (req_id,)).fetchone()
    if not req:
        await interaction.response.send_message("⚠️ Yêu cầu này đã được xử lý trước đó.", ephemeral=True)
        return

    db.execute("DELETE FROM pending_requests WHERE id = ?", (req_id,))
    db.commit()

    guild = interaction.guild or (bot.get_guild(guild_id) if guild_id else None)

    if approve:
        if db.is_mysql:
            db.execute(
                """
                INSERT INTO members (ign, power, clazz, level, discord_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    power=VALUES(power), clazz=VALUES(clazz),
                    discord_id=VALUES(discord_id), updated_at=VALUES(updated_at)
                """,
                (req["ign"], req["power"], req["clazz"], req["level"], req["discord_id"], now()),
            )
        else:
            db.execute(
                """
                INSERT INTO members (ign, power, clazz, level, discord_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(ign) DO UPDATE SET
                    power=excluded.power, clazz=excluded.clazz,
                    discord_id=excluded.discord_id, updated_at=excluded.updated_at
                """,
                (req["ign"], req["power"], req["clazz"], req["level"], req["discord_id"], now()),
            )
        db.commit()
        notes = await grant_member_role_and_nick(guild, req["discord_id"], req["ign"])

        box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
        box.add_item(
            discord.ui.TextDisplay(
                f"## ✅ Đã Duyệt Thành Viên Vào Bang (#{req_id})\n"
                f"🎴 Nhân vật **{req['ign']}** (`{req['clazz']}`) đã được gắn cho <@{req['discord_id']}>.\n"
                f"👮 **Người duyệt:** <@{interaction.user.id}>\n"
                + ("\n".join(notes) if notes else "")
            )
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(box)
        await interaction.response.edit_message(view=view)

        try:
            u = bot.get_user(req["discord_id"]) or await bot.fetch_user(req["discord_id"])
            await u.send(
                f"🎉 Yêu cầu vào bang của nhân vật **{req['ign']}** đã được Quản lý duyệt! Bạn đã được cấp Role thành viên bang."
            )
        except discord.HTTPException:
            pass
    else:
        box = discord.ui.Container(accent_colour=discord.Colour(0xE74C3C))
        box.add_item(
            discord.ui.TextDisplay(
                f"## ❌ Đã Từ Chối Yêu Cầu (#{req_id})\n"
                f"Đã từ chối yêu cầu nhân vật **{req['ign']}** của <@{req['discord_id']}>.\n"
                f"👮 **Người xử lý:** <@{interaction.user.id}>"
            )
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(box)
        await interaction.response.edit_message(view=view)


class InteractiveMemberPicker(discord.ui.LayoutView):
    """
    Giao diện chọn tên nhân vật trực tiếp trên UI (Không cần dùng lệnh):
    - Bấm nút trên bảng sẽ mở thẳng ô tìm kiếm; gõ đúng tên thì xác nhận ngay,
      khớp 1 kết quả thì hiện nút xác nhận 1 chạm, nhiều kết quả thì hiện danh sách đã lọc.
    - Bỏ trống ô tìm kiếm để xem toàn bộ danh sách chia theo vần A-Z (tối đa 75 người/trang).
    - mode = "baodanh": Chọn nhân vật của mình -> Vào bang & cấp Role ngay.
    - mode = "ntk": Chọn tên người có Nhất Tuyến Khiên cùng với mình -> Tích dấu ghép cặp.
    """

    def __init__(
        self,
        user_id: int,
        mode: str = "baodanh",
        event_id: int = None,
        auto_rsvp_status: str = None,
        build_immediately: bool = True,
    ):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.mode = mode  # "baodanh" hoặc "ntk"
        self.event_id = event_id
        self.auto_rsvp_status = auto_rsvp_status
        self.search_query = ""
        self.page = 0
        self.only_unclaimed = False  # chế độ tìm kiếm: hiện cả tên đã có chủ (có gắn nhãn)
        if build_immediately:
            self.build_ui()

    def get_filtered_rows(self) -> list[sqlite3.Row]:
        key = fold(self.search_query)
        rows = db.execute("SELECT * FROM members ORDER BY ign ASC").fetchall()
        out = []
        for r in rows:
            if self.mode == "baodanh" and self.only_unclaimed and r["discord_id"] and r["discord_id"] != self.user_id:
                continue
            if self.mode == "ntk" and r["discord_id"] == self.user_id:
                continue
            if key and key not in fold(r["ign"]) and key not in fold(r["clazz"]):
                continue
            out.append(r)
        if key:
            def _rank(r):
                f_ign = fold(r["ign"])
                if f_ign == key:
                    tier = 0
                elif f_ign.startswith(key):
                    tier = 1
                elif f" {key}" in f" {f_ign}":
                    tier = 2
                elif key in f_ign:
                    tier = 3
                else:
                    tier = 4
                return (tier, f_ign)
            out.sort(key=_rank)
        else:
            # Sắp xếp chuẩn theo bảng chữ cái tiếng Việt (bỏ dấu) để dễ tìm theo vần A-Z
            out.sort(key=lambda r: fold(r["ign"]))
        return out

    def build_ui(self):
        self.clear_items()
        rows = self.get_filtered_rows()
        per_page = 25 if self.search_query else 75  # lọc = 1 thanh chọn (25), xem tất cả = 3 thanh chọn (75)
        total_pages = max(1, -(-len(rows) // per_page))
        self.page = max(0, min(self.page, total_pages - 1))
        page_rows = rows[self.page * per_page : (self.page + 1) * per_page]

        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1",
            (self.user_id,),
        ).fetchone()

        if self.mode == "ntk":
            color = 0xFF6B81
            cur_ntk = f"🧶 **{me['ntk_partner']}**" if (me and me["ntk_partner"]) else "*Chưa chọn ai*"
            title = "## 🧶 Chọn Thành Viên Có Nhất Tuyến Khiên Cùng Với Bạn"
            desc = (
                f"🎴 **Nhân vật của bạn:** **{me['ign'] if me else 'Chưa báo danh'}**  ·  "
                f"**Đang nối dây với:** {cur_ntk}\n"
                "👉 Chọn tên người có **Nhất Tuyến Khiên** với bạn ở bên dưới, hoặc bấm **🔍 Tìm lại** để lọc nhanh theo tên.\n"
                "-# Khi chia Tổ Đội Bang Chiến, hệ thống sẽ ưu tiên xếp 2 người có Nhất Tuyến Khiên vào chung 1 đội."
            )
        else:
            color = 0x5865F2
            cur_char = f"**{me['ign']}** (`{me['clazz']}`)" if me else "*Chưa báo danh*"
            title = "## ⚔️ Chọn Nhân Vật Của Bạn Trong Danh Sách Bang"
            desc = (
                f"👤 **Nhân vật hiện tại:** {cur_char}\n"
                "👉 Chọn đúng nhân vật của bạn ở bên dưới để **vào bang & nhận Role ngay**, hoặc bấm **🔍 Tìm lại** để gõ tên khác.\n"
                "-# Nếu tên bạn chưa có trong danh sách, hãy bấm nút **📝 Tên chưa có trong list (Chờ duyệt)** ở dưới."
            )

        if self.search_query:
            desc += f"\n🔎 **Kết quả cho từ khóa:** `{self.search_query}` (**{len(rows)}** kết quả)"

        box = discord.ui.Container(accent_colour=discord.Colour(color))
        box.add_item(discord.ui.TextDisplay(f"{title}\n{desc}"))
        box.add_item(discord.ui.Separator())

        # Khớp đúng 1 nhân vật khi tìm kiếm -> hiện nút xác nhận 1 chạm thay vì phải mở dropdown
        if self.search_query and len(rows) == 1:
            r = rows[0]
            _, icon, _, _, _ = get_sect(r["clazz"])
            if self.mode == "ntk":
                ntk_note = f" · 🧶 Đang nối: `{r['ntk_partner']}`" if r["ntk_partner"] else ""
                box.add_item(
                    discord.ui.TextDisplay(
                        f"🎯 **Tìm thấy 1 nhân vật khớp:**\n"
                        f"{icon} **{r['ign']}** · `{r['clazz']}` · ⚔️ **{r['power']:,}**{ntk_note}"
                    )
                )
                confirm_btn = discord.ui.Button(
                    label=f"Chọn Nhất Tuyến Khiên: {r['ign']}"[:80],
                    emoji="🧶",
                    style=discord.ButtonStyle.success,
                )
            else:
                is_mine = (r["discord_id"] == self.user_id)
                owner_note = (
                    " *(Nhân vật hiện tại của bạn)*"
                    if is_mine
                    else (f" *(Đã được <@{r['discord_id']}> nhận)*" if r["discord_id"] else " *(Sẵn sàng nhận ngay)*")
                )
                box.add_item(
                    discord.ui.TextDisplay(
                        f"🎯 **Tìm thấy 1 nhân vật khớp:**\n"
                        f"{icon} **{r['ign']}** · `{r['clazz']}` · ⚔️ **{r['power']:,}** · Lv.{r['level']}{owner_note}"
                    )
                )
                confirm_btn = discord.ui.Button(
                    label=f"Xác nhận chọn: {r['ign']}"[:80],
                    emoji="✅",
                    style=discord.ButtonStyle.success,
                )

            target_ign = r["ign"]

            async def _quick_confirm(interaction: discord.Interaction):
                await self.apply_selection(interaction, target_ign, send_new=False)

            confirm_btn.callback = _quick_confirm
            quick_row = discord.ui.ActionRow()
            quick_row.add_item(confirm_btn)
            box.add_item(quick_row)
        # Chia page_rows (tối đa 75 người) thành 3 thanh Dropdown (mỗi thanh 25 người)
        elif page_rows:
            sub_chunks = [page_rows[i : i + 25] for i in range(0, len(page_rows), 25)]
            for idx, chunk in enumerate(sub_chunks, start=1):
                first_name = chunk[0]["ign"]
                last_name = chunk[-1]["ign"]
                options = []
                for r in chunk:
                    _, icon, _, _, _ = get_sect(r["clazz"])
                    if self.mode == "ntk":
                        is_current = bool(me and me["ntk_partner"] and me["ntk_partner"].lower() == r["ign"].lower())
                        ntk_tag = f" [Đang nối: {r['ntk_partner']}]" if r["ntk_partner"] else ""
                        options.append(
                            discord.SelectOption(
                                label=f"{r['ign']} · {r['clazz']}"[:100],
                                description=f"⚔️ Lực chiến: {r['power']:,}{ntk_tag}"[:100],
                                emoji="🧶" if is_current else icon,
                                value=r["ign"][:100],
                                default=is_current,
                            )
                        )
                    else:
                        is_mine = (r["discord_id"] == self.user_id)
                        tag = " (Nhân vật của bạn)" if is_mine else (" (Đã có chủ)" if r["discord_id"] else "")
                        options.append(
                            discord.SelectOption(
                                label=f"{r['ign']} · {r['clazz']}{tag}"[:100],
                                description=f"⚔️ Lực chiến: {r['power']:,} · Lv.{r['level']}"[:100],
                                emoji="✅" if is_mine else icon,
                                value=r["ign"][:100],
                                default=is_mine,
                            )
                        )

                if not self.search_query:
                    prefix = "🧶" if self.mode == "ntk" else "📋"
                    placeholder = f"{prefix} Danh sách {idx}: [{first_name[:18]}] ➔ [{last_name[:18]}] ({len(chunk)} người)"
                else:
                    page_note = f" · Trang {self.page + 1}/{total_pages}" if total_pages > 1 else ""
                    placeholder = f"👇 Chọn đúng tên nhân vật ({len(rows)} kết quả{page_note})"
                select_menu = discord.ui.Select(placeholder=placeholder[:100], options=options)
                select_menu.callback = self.on_select_member
                sel_row = discord.ui.ActionRow()
                sel_row.add_item(select_menu)
                box.add_item(sel_row)
        elif self.search_query:
            box.add_item(
                discord.ui.TextDisplay(
                    "⚠️ *Không tìm thấy nhân vật nào khớp. Hãy bấm **🔍 Tìm lại** để gõ ít chữ hơn hoặc bỏ dấu"
                    + ("" if self.mode == "ntk" else ", hoặc bấm **📝 Tên chưa có trong list** nếu bạn mới vào bang")
                    + ".*"
                )
            )
        else:
            box.add_item(
                discord.ui.TextDisplay("📭 *Danh sách bang hiện chưa có nhân vật nào.*")
            )

        # Hàng nút công cụ & tìm kiếm (ActionRow cuối)
        ctrl_row = discord.ui.ActionRow()
        sec = discord.ButtonStyle.secondary

        btn_search = discord.ui.Button(
            label="Tìm lại" if self.search_query else "Tìm tên nhanh",
            emoji="🔍",
            style=discord.ButtonStyle.primary,
        )
        btn_search.callback = self.open_search
        ctrl_row.add_item(btn_search)

        if total_pages > 1:
            btn_prev = discord.ui.Button(emoji="◀️", style=sec, disabled=(self.page == 0))
            btn_next = discord.ui.Button(emoji="▶️", style=sec, disabled=(self.page >= total_pages - 1))
            btn_prev.callback = self.go_prev
            btn_next.callback = self.go_next
            ctrl_row.add_item(btn_prev)
            ctrl_row.add_item(btn_next)

        if self.mode == "baodanh":
            btn_request = discord.ui.Button(
                label="Tên chưa có trong list (Chờ duyệt)",
                emoji="📝",
                style=sec,
            )
            btn_request.callback = self.open_request_modal
            ctrl_row.add_item(btn_request)

            if me and len(ctrl_row.children) < 5:
                btn_unclaim = discord.ui.Button(
                    label="Hủy báo danh",
                    emoji="↩️",
                    style=discord.ButtonStyle.danger,
                )
                btn_unclaim.callback = self.on_unclaim
                ctrl_row.add_item(btn_unclaim)
        else:
            if me and me["ntk_partner"]:
                btn_clear_ntk = discord.ui.Button(
                    label=f"Gỡ Nhất Tuyến Khiên ({me['ntk_partner'][:14]})",
                    emoji="❌",
                    style=discord.ButtonStyle.danger,
                )
                btn_clear_ntk.callback = self.on_clear_ntk
                ctrl_row.add_item(btn_clear_ntk)

        box.add_item(ctrl_row)
        self.add_item(box)

    async def go_prev(self, interaction: discord.Interaction):
        self.page -= 1
        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def go_next(self, interaction: discord.Interaction):
        self.page += 1
        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def toggle_unclaimed(self, interaction: discord.Interaction):
        self.only_unclaimed = not self.only_unclaimed
        self.page = 0
        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def open_search(self, interaction: discord.Interaction):
        await interaction.response.send_modal(SearchNameModal(self, is_initial=False))

    async def open_request_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(RequestJoinModal(event_id=self.event_id))

    async def on_unclaim(self, interaction: discord.Interaction):
        db.execute("UPDATE members SET discord_id = NULL WHERE discord_id = ?", (self.user_id,))
        db.commit()
        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def on_clear_ntk(self, interaction: discord.Interaction):
        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1",
            (self.user_id,),
        ).fetchone()
        if me:
            old_partner = me["ntk_partner"]
            db.execute("UPDATE members SET ntk_partner = NULL WHERE ign = ?", (me["ign"],))
            if old_partner:
                db.execute(
                    "UPDATE members SET ntk_partner = NULL WHERE ign = ? AND ntk_partner = ?",
                    (old_partner, me["ign"]),
                )
            db.commit()

        if self.event_id:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
            if ev:
                await refresh_message(ev)

        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def on_select_member(self, interaction: discord.Interaction):
        selected_ign = interaction.data["values"][0]
        await self.apply_selection(interaction, selected_ign, send_new=False)

    async def apply_selection(self, interaction: discord.Interaction, selected_ign: str, send_new: bool = False):
        target = db.execute("SELECT * FROM members WHERE ign = ?", (selected_ign,)).fetchone()
        if not target:
            await interaction.response.send_message("❌ Nhân vật không còn tồn tại.", ephemeral=True)
            return

        # CHẾ ĐỘ 1: CHỌN NGƯỜI CÓ NHẤT TUYẾN KHIÊN CÙNG VỚI MÌNH
        if self.mode == "ntk":
            me = db.execute(
                "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1",
                (self.user_id,),
            ).fetchone()
            if not me:
                await interaction.response.send_message(
                    "⚠️ Bạn cần chọn nhân vật của mình trước khi gắn Nhất Tuyến Khiên!", ephemeral=True
                )
                return

            if send_new:
                await interaction.response.defer(ephemeral=True, thinking=True)
            else:
                await interaction.response.defer(thinking=False)

            if me["ntk_partner"]:
                db.execute(
                    "UPDATE members SET ntk_partner = NULL WHERE ign = ? AND ntk_partner = ?",
                    (me["ntk_partner"], me["ign"]),
                )

            db.execute("UPDATE members SET ntk_partner = ? WHERE ign = ?", (target["ign"], me["ign"]))
            db.execute("UPDATE members SET ntk_partner = ? WHERE ign = ?", (me["ign"], target["ign"]))
            db.commit()

            if self.event_id:
                ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
                if ev:
                    await refresh_message(ev)

            updated_me = db.execute("SELECT * FROM members WHERE ign = ?", (me["ign"],)).fetchone()
            extra = [
                f"✅ Đã tích dấu **Nhất Tuyến Khiên** giữa **{me['ign']}** 🧶 **{target['ign']}**!",
                "-# Khi chia đội Bang Chiến, hệ thống sẽ ưu tiên xếp 2 bạn vào chung 1 Tổ Đội.",
            ]
            result_view = ProfileLayout(updated_me, header_title="🧶 Đã Chọn Tích Nhất Tuyến Khiên!", extra_notes=extra)
            if send_new:
                await interaction.followup.send(view=result_view, ephemeral=True)
            else:
                await interaction.edit_original_response(view=result_view)
            return

        # CHẾ ĐỘ 2: BÁO DANH NHÂN VẬT & CẤP ROLE VÀO BANG
        if target["discord_id"] and target["discord_id"] != self.user_id and not interaction.permissions.manage_guild:
            await interaction.response.send_message(
                f"⚠️ Nhân vật **{target['ign']}** đã được <@{target['discord_id']}> chọn trước đó!",
                ephemeral=True,
            )
            return

        if send_new:
            await interaction.response.defer(ephemeral=True, thinking=True)
        else:
            await interaction.response.defer(thinking=False)

        db.execute("UPDATE members SET discord_id = NULL WHERE discord_id = ? AND ign != ?", (self.user_id, target["ign"]))
        db.execute(
            "UPDATE members SET discord_id = ?, updated_at = ? WHERE ign = ?",
            (self.user_id, now(), target["ign"]),
        )
        db.commit()

        notes = await grant_member_role_and_nick(interaction.guild, self.user_id, target["ign"])

        if self.event_id and self.auto_rsvp_status:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
            if ev and not ev["closed"]:
                yes_count = db.execute(
                    "SELECT COUNT(*) FROM rsvp WHERE event_id = ? AND status = 'yes'", (self.event_id,)
                ).fetchone()[0]
                status_to_set = self.auto_rsvp_status
                mode_to_set = ""
                if status_to_set in ("pvp", "pve"):  # bấm PVP/PVE khi chưa báo danh = tham gia + chọn vai trò
                    mode_to_set, status_to_set = status_to_set, "yes"
                if status_to_set == "yes" and yes_count >= ev["capacity"]:
                    status_to_set = "late"
                if db.is_mysql:
                    db.execute(
                        """
                        INSERT INTO rsvp (event_id, discord_id, status, mode, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON DUPLICATE KEY UPDATE
                            status = VALUES(status), mode = VALUES(mode), updated_at = VALUES(updated_at)
                        """,
                        (self.event_id, self.user_id, status_to_set, mode_to_set, int(time.time())),
                    )
                else:
                    db.execute(
                        """
                        INSERT INTO rsvp (event_id, discord_id, status, mode, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(event_id, discord_id) DO UPDATE SET
                            status = excluded.status, mode = excluded.mode, updated_at = excluded.updated_at
                        """,
                        (self.event_id, self.user_id, status_to_set, mode_to_set, int(time.time())),
                    )
                db.commit()
                notes.append(f"⚔️ Đã tự động tích dấu **{status_to_set.upper()}** cho sự kiện **{ev['title']}**!")
                await refresh_message(ev)
        elif self.event_id:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
            if ev:
                await refresh_message(ev)

        updated_row = db.execute("SELECT * FROM members WHERE ign = ?", (target["ign"],)).fetchone()
        result_view = ProfileLayout(updated_row, header_title="✅ Báo Danh & Nhận Role Thành Công!", extra_notes=notes)
        if send_new:
            await interaction.followup.send(view=result_view, ephemeral=True)
        else:
            await interaction.edit_original_response(view=result_view)


# =====================================================
#   BẢNG CHÀO MỪNG & CẤP ROLE TỰ ĐỘNG (GIỐNG ẢNH 1)
# =====================================================
class WelcomeGuildLayout(discord.ui.LayoutView):
    """
    Bảng chào mừng thành viên mới giống hệt ảnh mẫu:
    - Khung 1: Chào mừng đến Bang -> Nút '⚔️ Thành viên bang ...' (mở UI chọn tên nhân vật trong danh sách game).
    - Khung 2: Nếu không phải thành viên bang -> Nút '🥷 Bạn bè tới chơi' (hoặc thả reaction 🥷 bên dưới) để nhận Role Khách.
    """

    def __init__(self, bang_name: str = None):
        super().__init__(timeout=None)
        if not bang_name:
            bang_name = get_setting("guild_bang_name", "Huyết Long Pan")

        box1 = discord.ui.Container(accent_colour=discord.Colour(0x5865F2))
        box1.add_item(
            discord.ui.TextDisplay(
                f"## 👋 Chào mừng đến {bang_name}!\n"
                "Bấm nút bên dưới để xin vào bang."
            )
        )
        btn_member = discord.ui.Button(
            label=f"Thành viên bang {bang_name}"[:80],
            emoji="⚔️",
            style=discord.ButtonStyle.primary,
            custom_id="welcome:member_pick",
        )
        btn_member.callback = self.on_member_click
        row1 = discord.ui.ActionRow()
        row1.add_item(btn_member)
        box1.add_item(row1)
        box1.add_item(
            discord.ui.TextDisplay(
                "-# Chọn đúng nhân vật có trong danh sách game là vào bang ngay; tên không có trong danh sách thì chờ quản lý duyệt."
            )
        )
        self.add_item(box1)

        box2 = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
        box2.add_item(
            discord.ui.TextDisplay(
                f"**Nếu bạn không là thành viên bang {bang_name} hãy click vào icon bên dưới nhé:**\n"
                "🥷 - **Bạn bè tới chơi**"
            )
        )
        btn_guest = discord.ui.Button(
            label="Bạn bè tới chơi",
            emoji="🥷",
            style=discord.ButtonStyle.secondary,
            custom_id="welcome:guest_role",
        )
        btn_guest.callback = self.on_guest_click
        row2 = discord.ui.ActionRow()
        row2.add_item(btn_guest)
        box2.add_item(row2)
        self.add_item(box2)

    async def on_member_click(self, interaction: discord.Interaction):
        total = db.execute("SELECT COUNT(*) FROM members").fetchone()[0]
        if total == 0:
            await interaction.response.send_modal(RequestJoinModal())
            return
        picker = InteractiveMemberPicker(interaction.user.id, mode="baodanh", build_immediately=False)
        await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))

    async def on_guest_click(self, interaction: discord.Interaction):
        guest_role_id = get_setting("guest_role_id", "")
        if not guest_role_id or not interaction.guild:
            await interaction.response.send_message(
                "⚠️ Quản trị viên chưa cài đặt Role **Bạn bè tới chơi**. Hãy nhờ Admin dùng lệnh `/bang_chaomung` nhé!",
                ephemeral=True,
            )
            return

        role = interaction.guild.get_role(int(guest_role_id))
        if not role:
            await interaction.response.send_message("❌ Role Bạn bè không còn tồn tại trên Server.", ephemeral=True)
            return

        member = interaction.user
        try:
            if role in member.roles:
                await member.remove_roles(role, reason="Hủy chọn Bạn bè tới chơi")
                await interaction.response.send_message(
                    f"↩️ Đã gỡ role <@&{role.id}>.", ephemeral=True
                )
            else:
                await member.add_roles(role, reason="Chọn Bạn bè tới chơi")
                await interaction.response.send_message(
                    f"🥷 Chào mừng bạn tới chơi! Bạn đã được cấp role <@&{role.id}>.",
                    ephemeral=True,
                )
        except discord.HTTPException:
            await interaction.response.send_message(
                "⚠️ Bot không đủ quyền cấp Role này (Hãy nhờ Admin kéo Role của Bot lên cao hơn Role Bạn bè trong cài đặt Server).",
                ephemeral=True,
            )


@app_commands.command(
    name="bang_chaomung",
    description="(Admin) Đăng bảng Chào mừng & Tự động cấp Role Thành viên bang / Bạn bè tới chơi",
)
@app_commands.describe(
    ten_bang="Tên bang hội hiển thị trên bảng (VD: Huyết Long Pan)",
    role_thanh_vien="Role sẽ tự động cấp khi chọn đúng tên nhân vật trong bang",
    role_ban_be="Role sẽ tự động cấp khi bấm nút hoặc thả icon '🥷 Bạn bè tới chơi'",
    kenh_duyet="Kênh nhận thông báo khi có người mới chưa có tên trong CSV xin vào bang",
    doi_biet_danh="Tự động đổi biệt danh Discord của thành viên theo tên nhân vật trong game",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def bang_chaomung(
    interaction: discord.Interaction,
    ten_bang: str = "Huyết Long Pan",
    role_thanh_vien: discord.Role = None,
    role_ban_be: discord.Role = None,
    kenh_duyet: discord.TextChannel = None,
    doi_biet_danh: bool = True,
):
    set_setting("guild_bang_name", ten_bang.strip())
    if role_thanh_vien:
        set_setting("member_role_id", str(role_thanh_vien.id))
    if role_ban_be:
        set_setting("guest_role_id", str(role_ban_be.id))
    if kenh_duyet:
        set_setting("approve_channel_id", str(kenh_duyet.id))
    set_setting("auto_nickname", "1" if doi_biet_danh else "0")

    await interaction.response.send_message(view=WelcomeGuildLayout(ten_bang.strip()))
    msg = await interaction.original_response()
    set_setting("welcome_message_id", str(msg.id))
    try:
        await msg.add_reaction("🥷")
    except discord.HTTPException:
        pass


# =====================================================
#                    KHỞI TẠO BOT
# =====================================================
class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.tree.add_command(bang_chaomung)

        guild_id = os.getenv("GUILD_ID")
        if guild_id:
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
        else:
            synced = await self.tree.sync()
        self.tree._synced_cache = synced
        print(f"✅ Đã đồng bộ {len(synced)} lệnh lên Discord: " + ", ".join(sorted(c.name for c in synced)))

        self.add_view(WelcomeGuildLayout())

        rows = db.execute(
            "SELECT id, message_id, closed FROM events WHERE message_id IS NOT NULL "
            "AND start_ts >= ?",
            (int(time.time()) - 60 * 86400,),
        ).fetchall()
        for r in rows:
            self.add_view(EventLayout(r["id"], disabled=bool(r["closed"])))

        if not event_ticker.is_running():
            event_ticker.start()
        if not maintenance_ticker.is_running():
            maintenance_ticker.start()


bot = Bot()


@bot.event
async def on_ready():
    print(f"✅ Đã đăng nhập thành công: {bot.user}")
    log.info("Bot online: %s", bot.user)
    try:
        await bot.change_presence(
            status=discord.Status.online,
            activity=discord.Game(name="⚔️ Bang Chiến · /huongdan"),
        )
    except discord.HTTPException:
        pass
    global _SYNCED_ON_BOOT
    if _SYNCED_ON_BOOT:
        _SYNCED_ON_BOOT = False
        for ev in db.execute("SELECT * FROM events WHERE closed = 0 AND message_id IS NOT NULL").fetchall():
            await refresh_message(ev)


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    """Hỗ trợ cấp Role 'Bạn bè tới chơi' khi người dùng click vào reaction 🥷 bên dưới bảng chào mừng."""
    if payload.user_id == bot.user.id or not payload.guild_id:
        return
    welcome_msg_id = get_setting("welcome_message_id", "")
    if not welcome_msg_id or str(payload.message_id) != welcome_msg_id:
        return
    if str(payload.emoji) != "🥷":
        return

    guest_role_id = get_setting("guest_role_id", "")
    if not guest_role_id:
        return
    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return
    role = guild.get_role(int(guest_role_id))
    member = payload.member or guild.get_member(payload.user_id)
    if role and member and role not in member.roles:
        try:
            await member.add_roles(role, reason="Click reaction 🥷 Bạn bè tới chơi")
        except discord.HTTPException:
            pass


@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    """Tự động gỡ Role 'Bạn bè tới chơi' khi người dùng bỏ reaction 🥷."""
    if payload.user_id == bot.user.id or not payload.guild_id:
        return
    welcome_msg_id = get_setting("welcome_message_id", "")
    if not welcome_msg_id or str(payload.message_id) != welcome_msg_id:
        return
    if str(payload.emoji) != "🥷":
        return

    guest_role_id = get_setting("guest_role_id", "")
    if not guest_role_id:
        return
    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return
    role = guild.get_role(int(guest_role_id))
    member = guild.get_member(payload.user_id)
    if not member:
        try:
            member = await guild.fetch_member(payload.user_id)
        except discord.HTTPException:
            return
    if role and member and role in member.roles:
        try:
            await member.remove_roles(role, reason="Bỏ reaction 🥷 Bạn bè tới chơi")
        except discord.HTTPException:
            pass


@bot.event
async def on_message(message: discord.Message):
    """Cho phép Admin kéo thả trực tiếp file .csv vào tin nhắn riêng (DM) với Bot."""
    if message.author.bot or message.guild is not None:
        return

    csv_attachments = [
        att for att in message.attachments if att.filename.lower().endswith(".csv")
    ]
    if not csv_attachments:
        return

    admin_id_str = get_setting("admin_id", "")
    is_authorized = (admin_id_str and str(message.author.id) == admin_id_str)
    if not is_authorized:
        for g in bot.guilds:
            member = g.get_member(message.author.id)
            if member and member.guild_permissions.manage_guild:
                is_authorized = True
                break

    if not is_authorized:
        await message.channel.send(
            "🔒 Bạn không có quyền Quản trị viên để cập nhật danh sách bang qua DM."
        )
        return

    att = csv_attachments[0]
    if att.size > 1_000_000:
        await message.channel.send("❌ File CSV quá lớn (tối đa 1MB).")
        return

    raw = (await att.read()).decode("utf-8-sig", errors="replace")
    diff = process_csv_import(raw, xoa_nguoi_da_roi=True)
    await sync_all_sect_roles(get_main_guild())

    view = build_import_result_layout(
        diff,
        title="## ✅ Đã Nhận File CSV Tuần Mới Qua DM!",
    )

    btn_publish_now = discord.ui.Button(
        label="Đăng Báo Cáo Đầu Tuần Ngay",
        emoji="📢",
        style=discord.ButtonStyle.primary,
    )

    async def on_publish_now(inter: discord.Interaction):
        await inter.response.defer(ephemeral=True)
        ok, info = await send_monday_weekly_report(force_create_event=True)
        if ok:
            await inter.followup.send(f"🎉 {info}", ephemeral=True)
        else:
            await inter.followup.send(f"⚠️ {info}", ephemeral=True)

    btn_publish_now.callback = on_publish_now
    action_row = discord.ui.ActionRow()
    action_row.add_item(btn_publish_now)
    view.children[0].add_item(discord.ui.Separator())
    view.children[0].add_item(action_row)

    await message.channel.send(view=view)


# =====================================================
#        AUTOCOMPLETE & LỆNH BÁO DANH / TRA CỨU
# =====================================================
def member_choices(current: str, only_free: bool = False, owner_id: int = None):
    key = fold(current)
    rows = db.execute("SELECT * FROM members ORDER BY power DESC, ign ASC").fetchall()
    out = []
    for r in rows:
        if owner_id is not None and r["discord_id"] != owner_id:
            continue
        if only_free and r["discord_id"]:
            continue
        if key and key not in fold(r["ign"]) and key not in fold(r["clazz"]):
            continue
        out.append(r)
    return out


def format_autocomplete_label(r: sqlite3.Row) -> str:
    status_icon = "🔒" if r["discord_id"] else "🟢"
    status_txt = "Đã nhận" if r["discord_id"] else "Trống"
    label = f"{status_icon} [{r['clazz']}] {r['ign']} — ⚔️ {r['power']:,} ({status_txt})"
    return label[:100]


@bot.tree.command(
    name="baodanh",
    description="Báo danh: Mở giao diện chọn tên nhân vật hoặc gõ tên trực tiếp",
)
@app_commands.describe(
    ten="(Không bắt buộc) Bỏ trống để mở bảng chọn tên trực tiếp, hoặc gõ vài chữ để chọn",
    luc_chien="(Tuỳ chọn) Cập nhật luôn lực chiến mới nhất của bạn",
)
async def baodanh(
    interaction: discord.Interaction,
    ten: str = None,
    luc_chien: app_commands.Range[int, 0] = None,
):
    if not ten:
        picker = InteractiveMemberPicker(interaction.user.id, mode="baodanh", build_immediately=False)
        await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
        return

    ten = " ".join(ten.split())
    rows = db.execute("SELECT * FROM members").fetchall()
    if not rows:
        await interaction.response.send_message(
            "📭 Danh sách bang hiện đang trống. Hãy nhờ Quản trị viên dùng lệnh `/nhap` trước nhé!",
            ephemeral=True,
        )
        return

    matches = [r for r in rows if r["ign"].lower() == ten.lower()]
    if not matches:
        matches = [r for r in rows if fold(r["ign"]) == fold(ten)]

    if len(matches) != 1:
        picker = InteractiveMemberPicker(interaction.user.id, mode="baodanh", build_immediately=False)
        picker.search_query = ten
        picker.build_ui()
        await interaction.response.send_message(view=picker, ephemeral=True)
        return

    row = matches[0]
    uid = interaction.user.id

    if (
        row["discord_id"]
        and row["discord_id"] != uid
        and not interaction.permissions.manage_guild
    ):
        await interaction.response.send_message(
            f"⚠️ Nhân vật **{row['ign']}** đã được <@{row['discord_id']}> báo danh trước đó.\n"
            "Nếu đây là nhân vật của bạn hoặc bị nhận nhầm, vui lòng báo Quản trị viên xử lý.",
            ephemeral=True,
        )
        return

    already = row["discord_id"] == uid
    power = luc_chien if luc_chien is not None else row["power"]
    db.execute("UPDATE members SET discord_id = NULL WHERE discord_id = ? AND ign != ?", (uid, row["ign"]))
    db.execute(
        "UPDATE members SET discord_id = ?, power = ?, updated_at = ? WHERE ign = ?",
        (uid, power, now(), row["ign"]),
    )
    db.commit()

    notes = await grant_member_role_and_nick(interaction.guild, uid, row["ign"])
    updated_row = db.execute("SELECT * FROM members WHERE ign = ?", (row["ign"],)).fetchone()
    header = "🔄 Cập Nhật Báo Danh" if already else "✅ Báo Danh Thành Công"
    await interaction.response.send_message(
        view=ProfileLayout(updated_row, header_title=header, extra_notes=notes),
        ephemeral=True,
    )


@baodanh.autocomplete("ten")
async def baodanh_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    rows.sort(key=lambda r: (r["discord_id"] is not None, -r["power"], r["ign"]))
    return [
        app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100])
        for r in rows[:25]
    ]


@bot.tree.command(name="huybaodanh", description="Hủy liên kết nhân vật của bạn (khi chọn nhầm tên)")
@app_commands.describe(ten="Chọn nhân vật bạn muốn hủy báo danh")
async def huybaodanh(interaction: discord.Interaction, ten: str):
    ten = " ".join(ten.split())
    row = db.execute("SELECT * FROM members WHERE ign = ?", (ten,)).fetchone()
    if not row or (
        row["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild
    ):
        await interaction.response.send_message(
            "❌ Bạn chưa báo danh nhân vật này (hoặc tên không chính xác).", ephemeral=True
        )
        return

    db.execute("UPDATE members SET discord_id = NULL WHERE ign = ?", (row["ign"],))
    db.commit()
    await interaction.response.send_message(
        f"↩️ Đã hủy liên kết Discord khỏi nhân vật **{row['ign']}** (`{row['clazz']}`).",
        ephemeral=True,
    )


@huybaodanh.autocomplete("ten")
async def huybaodanh_autocomplete(interaction: discord.Interaction, current: str):
    if interaction.permissions.manage_guild:
        rows = [r for r in member_choices(current) if r["discord_id"]]
    else:
        rows = member_choices(current, owner_id=interaction.user.id)
    return [
        app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100])
        for r in rows[:25]
    ]


@bot.tree.command(name="tracuu", description="Xem thẻ hồ sơ chi tiết và thứ hạng của thành viên trong bang")
@app_commands.describe(ten="Gõ tên nhân vật hoặc môn phái cần tra cứu")
async def tracuu(interaction: discord.Interaction, ten: str):
    key = fold(ten)
    all_rows = db.execute("SELECT * FROM members ORDER BY power DESC").fetchall()
    rows = [r for r in all_rows if r["ign"].lower() == ten.lower()]
    if not rows:
        rows = [r for r in all_rows if key in fold(r["ign"]) or key in fold(r["clazz"])][:10]

    if not rows:
        await interaction.response.send_message("🔍 Không tìm thấy thành viên nào khớp với từ khóa.", ephemeral=True)
        return

    if len(rows) == 1:
        await interaction.response.send_message(
            view=ProfileLayout(rows[0]),
            ephemeral=True,
        )
        return

    box = discord.ui.Container(accent_colour=discord.Colour(0x3498DB))
    box.add_item(discord.ui.TextDisplay(f"## 🔎 Kết Quả Tra Cứu: \"{ten}\" ({len(rows)} người)"))
    box.add_item(discord.ui.Separator())
    lines = []
    for r in rows:
        _, icon, _, _, _ = get_sect(r["clazz"])
        rank, _ = get_member_rank(r["ign"])
        who = f"<@{r['discord_id']}>" if r["discord_id"] else "*Chưa báo danh*"
        ntk = f" · 🧶 `{r['ntk_partner']}`" if r["ntk_partner"] else ""
        lines.append(
            f"{rank_badge(rank)} {icon} **{r['ign']}** · `{r['clazz']}` (Lv.{r['level']}) · ⚔️ **{r['power']:,}**{ntk} — {who}"
        )
    box.add_item(discord.ui.TextDisplay("\n".join(lines)))
    view = discord.ui.LayoutView(timeout=180)
    view.add_item(box)
    await interaction.response.send_message(view=view, ephemeral=True)


@tracuu.autocomplete("ten")
async def tracuu_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    return [
        app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100])
        for r in rows[:25]
    ]


# =====================================================
#     DANH SÁCH BANG (COMPONENTS V2 + BẢNG MÀU ANSI)
# =====================================================
PAGE_SIZE = 15
SORTS = {
    "power": ("⚔️ Lực chiến (Cao → Thấp)", "power", "DESC"),
    "level": ("🆙 Cấp độ (Cao → Thấp)", "level", "DESC"),
    "clazz": ("🎭 Môn phái (A → Z)", "clazz", "ASC"),
    "ign":   ("🔤 Tên nhân vật (A → Z)", "ign", "ASC"),
}


def query_members(sort: str, clazz: str, filter_mode: str):
    conds, params = [], []
    if clazz:
        conds.append("clazz = ?")
        params.append(clazz)
    if filter_mode == "pending":
        conds.append("discord_id IS NULL")
    elif filter_mode == "done":
        conds.append("discord_id IS NOT NULL")

    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    _, col, order = SORTS[sort]
    return db.execute(
        f"SELECT * FROM members {where} ORDER BY {col} {order}, power DESC, ign ASC",
        params,
    ).fetchall()


class ListLayout(discord.ui.LayoutView):
    """Giao diện /danhsach thế hệ mới sử dụng Components V2 + Bảng Màu ANSI & Thẻ Chi Tiết."""

    def __init__(
        self,
        owner_id: int,
        filter_mode: str = "all",
        style_mode: str = "ansi",
        sort: str = "power",
        clazz: str = None,
        page: int = 0,
    ):
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.filter_mode = filter_mode
        self.style_mode = style_mode
        self.sort = sort
        self.clazz = clazz
        self.page = page
        self.message = None
        self.build_ui()

    def build_ui(self):
        self.clear_items()
        rows = query_members(self.sort, self.clazz, self.filter_mode)
        self.pages = max(1, -(-len(rows) // PAGE_SIZE))
        self.page = max(0, min(self.page, self.pages - 1))
        chunk = rows[self.page * PAGE_SIZE : (self.page + 1) * PAGE_SIZE]

        stats = db.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN discord_id IS NOT NULL THEN 1 ELSE 0 END) AS done,
                   AVG(power) AS avg_power
            FROM members
            """
        ).fetchone()
        total = int(stats["total"] or 0)
        done = int(stats["done"] or 0)
        avg_power = int(stats["avg_power"] or 0)

        sect_counts = {}
        for r in rows:
            sect_counts[r["clazz"]] = sect_counts.get(r["clazz"], 0) + 1
        sect_summary = "  ".join(
            f"{get_sect(k)[1]} **{short_class(k)}** `{v}`"
            for k, v in sorted(sect_counts.items(), key=lambda x: -x[1])
        )

        titles = {
            "all": "🏯 Danh Sách Thành Viên Bang",
            "done": "✅ Thành Viên Đã Báo Danh",
            "pending": "⏳ Thành Viên Chưa Báo Danh",
        }
        colors = {"all": 0x2ECC71, "done": 0x3498DB, "pending": 0xE67E22}
        title = titles.get(self.filter_mode, "🏯 Danh Sách Bang")
        if self.clazz:
            title += f" · {get_sect(self.clazz)[1]} {self.clazz}"

        box = discord.ui.Container(accent_colour=discord.Colour(colors.get(self.filter_mode, 0x2ECC71)))

        header_text = (
            f"## {title}\n"
            f"📊 **Tiến độ báo danh:** **{done}/{total}** {progress_bar(done, total, 10)}\n"
            f"⚔️ **Lực chiến TB toàn bang:** `{avg_power:,}`"
        )
        if sect_summary:
            header_text += f"\n🎭 **Phân bố phái ({len(rows)}):** {sect_summary}"

        next_view = {
            "ansi": ("Xem Username & ID Discord", "👤", discord.ButtonStyle.success),
            "discord": ("Xem Thẻ Chi Tiết", "🪪", discord.ButtonStyle.success),
            "card": ("Xem Bảng Màu", "📊", discord.ButtonStyle.primary),
        }
        nb_label, nb_emoji, nb_style = next_view.get(self.style_mode, next_view["ansi"])
        btn_toggle_style = discord.ui.Button(label=nb_label, emoji=nb_emoji, style=nb_style)
        btn_toggle_style.callback = self.on_toggle_style
        box.add_item(discord.ui.Section(discord.ui.TextDisplay(header_text), accessory=btn_toggle_style))
        box.add_item(discord.ui.Separator())

        names = get_discord_names([r["discord_id"] for r in chunk if r["discord_id"]])

        if not chunk:
            body = "*Không có thành viên nào trong danh mục này.*"
        elif self.style_mode == "discord":
            R = "\u001b[0m"
            BOLD = "\u001b[1;37m"
            GRAY = "\u001b[0;30m"
            GREEN = "\u001b[1;32m"
            GOLD = "\u001b[1;33m"
            CYAN = "\u001b[1;36m"
            WHITE = "\u001b[0;37m"

            header = f"{BOLD}{'#':>2}   {'Tên Nhân Vật':<13} {'Username Discord':<17} {'ID Discord':<19}{R}"
            sep = f"{GRAY}{'─' * 56}{R}"
            lines = [header, sep]
            for i, r in enumerate(chunk, start=self.page * PAGE_SIZE + 1):
                dot = f"{GREEN}●{R}" if r["discord_id"] else f"{GRAY}○{R}"
                rk_col = GOLD if i <= 3 else WHITE
                if r["discord_id"]:
                    uname = (names.get(r["discord_id"]) or ("", ""))[0]
                    uname_txt = f"@{uname}" if uname else "(không tra được)"
                    id_txt = str(r["discord_id"])
                else:
                    uname_txt, id_txt = "— chưa báo danh", "—"
                lines.append(
                    f"{rk_col}{i:>2}{R} {dot} {BOLD}{fit(r['ign'], 13):<13}{R} "
                    f"{CYAN}{fit(uname_txt, 17):<17}{R} {WHITE}{id_txt:<19}{R}"
                )
            body = (
                "-# 👤 Username & ID Discord đã liên kết với từng nhân vật *(bôi đen ID để copy · bảng rộng, trên điện thoại có thể kéo ngang)*\n"
                "```ansi\n" + "\n".join(lines) + "\n```"
            )
        elif self.style_mode == "card":
            lines = []
            for i, r in enumerate(chunk, start=self.page * PAGE_SIZE + 1):
                _, icon, _, _, _ = get_sect(r["clazz"])
                if r["discord_id"]:
                    uname = (names.get(r["discord_id"]) or ("", ""))[0]
                    who = f"<@{r['discord_id']}>" + (f" `@{uname}`" if uname else "")
                else:
                    who = "`Chưa báo danh`"
                ntk = f" · 🧶 `{r['ntk_partner']}`" if r["ntk_partner"] else ""
                lines.append(
                    f"{rank_badge(i)} {icon} **{r['ign']}** · `{r['clazz']}` · ⚔️ **{r['power']:,}**{ntk} — {who}"
                )
            body = "\n".join(lines)
        else:
            R = "\u001b[0m"
            BOLD = "\u001b[1;37m"
            GRAY = "\u001b[0;30m"
            GREEN = "\u001b[1;32m"
            GOLD = "\u001b[1;33m"
            CYAN = "\u001b[1;36m"

            header = f"{BOLD}{'#':>2}   {'Tên Nhân Vật':<15} {'Môn Phái':<10} {'Lực Chiến':>9}{R}"
            sep = f"{GRAY}{'─' * 43}{R}"
            lines = [header, sep]
            for i, r in enumerate(chunk, start=self.page * PAGE_SIZE + 1):
                dot = f"{GREEN}●{R}" if r["discord_id"] else f"{GRAY}○{R}"
                rk_col = GOLD if i <= 3 else "\u001b[0;37m"
                _, _, _, _, sect_ansi = get_sect(r["clazz"])
                pwr_str = f"{r['power']:,}"
                lines.append(
                    f"{rk_col}{i:>2}{R} {dot} {BOLD}{fit(r['ign'], 15):<15}{R} "
                    f"{sect_ansi}{fit(r['clazz'], 10):<10}{R} {CYAN}{pwr_str:>9}{R}"
                )
            body = (
                "-# 🟢 `●` Đã báo danh   ⚫ `○` Chưa báo danh   *(Bấm nút ở góc phải để xem **username & ID Discord** hoặc thẻ chi tiết)*\n"
                "```ansi\n" + "\n".join(lines) + "\n```"
            )

        box.add_item(discord.ui.TextDisplay(body))
        box.add_item(discord.ui.Separator())

        nav_row = discord.ui.ActionRow()
        sec = discord.ButtonStyle.secondary

        btn_first = discord.ui.Button(emoji="⏮️", style=sec, disabled=(self.page == 0))
        btn_prev = discord.ui.Button(emoji="◀️", style=sec, disabled=(self.page == 0))
        btn_page = discord.ui.Button(
            label=f"Trang {self.page + 1}/{self.pages}",
            style=discord.ButtonStyle.primary,
            disabled=True,
        )
        btn_next = discord.ui.Button(emoji="▶️", style=sec, disabled=(self.page >= self.pages - 1))

        filter_labels = {
            "all": ("Lọc: Tất cả", discord.ButtonStyle.secondary),
            "pending": ("Lọc: Chưa báo danh", discord.ButtonStyle.danger),
            "done": ("Lọc: Đã báo danh", discord.ButtonStyle.success),
        }
        f_label, f_style = filter_labels[self.filter_mode]
        btn_filter = discord.ui.Button(label=f_label, emoji="🔍", style=f_style)

        btn_first.callback = self.go_first
        btn_prev.callback = self.go_prev
        btn_next.callback = self.go_next
        btn_filter.callback = self.cycle_filter

        for b in (btn_first, btn_prev, btn_page, btn_next, btn_filter):
            nav_row.add_item(b)
        box.add_item(nav_row)

        sort_row = discord.ui.ActionRow()
        self.sort_select = discord.ui.Select(
            placeholder="Sắp xếp theo...",
            options=[
                discord.SelectOption(label=v[0], value=k, default=(k == self.sort))
                for k, v in SORTS.items()
            ],
        )
        self.sort_select.callback = self.on_sort
        sort_row.add_item(self.sort_select)
        box.add_item(sort_row)

        class_row = discord.ui.ActionRow()
        classes = [r[0] for r in db.execute("SELECT DISTINCT clazz FROM members ORDER BY clazz")]
        class_opts = [
            discord.SelectOption(
                label="Tất cả môn phái", emoji="🏯", value="__all__", default=(self.clazz is None)
            )
        ]
        for c in classes[:24]:
            _, icon, role, _, _ = get_sect(c)
            class_opts.append(
                discord.SelectOption(
                    label=f"{c} ({role})", emoji=icon, value=c, default=(c == self.clazz)
                )
            )
        self.class_select = discord.ui.Select(
            placeholder="Lọc theo môn phái...", options=class_opts
        )
        self.class_select.callback = self.on_class
        class_row.add_item(self.class_select)
        box.add_item(class_row)

        box.add_item(
            discord.ui.TextDisplay(
                f"-# Hiển thị {len(chunk)}/{len(rows)} thành viên · {SORTS[self.sort][0]}"
            )
        )
        self.add_item(box)

    def page_discord_ids(self):
        rows = query_members(self.sort, self.clazz, self.filter_mode)
        pages = max(1, -(-len(rows) // PAGE_SIZE))
        page = max(0, min(self.page, pages - 1))
        chunk = rows[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        return [r["discord_id"] for r in chunk if r["discord_id"]]

    async def refresh(self, interaction: discord.Interaction):
        missing = []
        if self.style_mode in ("discord", "card"):
            missing = uncached_discord_ids(self.page_discord_ids())
        if missing:
            # Phải hỏi Discord username của vài người: báo "đang xử lý" trước rồi mới cập nhật
            await interaction.response.defer()
            await ensure_discord_names(missing)
            self.build_ui()
            await interaction.edit_original_response(view=self)
        else:
            self.build_ui()
            await interaction.response.edit_message(view=self)

    async def go_first(self, interaction: discord.Interaction):
        self.page = 0
        await self.refresh(interaction)

    async def go_prev(self, interaction: discord.Interaction):
        self.page -= 1
        await self.refresh(interaction)

    async def go_next(self, interaction: discord.Interaction):
        self.page += 1
        await self.refresh(interaction)

    async def on_toggle_style(self, interaction: discord.Interaction):
        order = ["ansi", "discord", "card"]
        self.style_mode = order[(order.index(self.style_mode) + 1) % len(order)] if self.style_mode in order else "ansi"
        await self.refresh(interaction)

    async def cycle_filter(self, interaction: discord.Interaction):
        order = ["all", "pending", "done"]
        self.filter_mode = order[(order.index(self.filter_mode) + 1) % len(order)]
        self.page = 0
        await self.refresh(interaction)

    async def on_sort(self, interaction: discord.Interaction):
        self.sort = self.sort_select.values[0]
        self.page = 0
        await self.refresh(interaction)

    async def on_class(self, interaction: discord.Interaction):
        v = self.class_select.values[0]
        self.clazz = None if v == "__all__" else v
        self.page = 0
        await self.refresh(interaction)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "💡 Bảng này của người khác mở. Bạn hãy gõ `/danhsach` để tự xem và lọc nhé!",
                ephemeral=True,
            )
            return False
        return True


@bot.tree.command(name="danhsach", description="Xem danh sách bang (Bảng màu ANSI / Thẻ chi tiết, lọc phái)")
async def danhsach(interaction: discord.Interaction):
    if db.execute("SELECT COUNT(*) FROM members").fetchone()[0] == 0:
        await interaction.response.send_message("📭 Danh sách bang đang trống.", ephemeral=True)
        return
    view = ListLayout(interaction.user.id, filter_mode="all")
    await interaction.response.send_message(view=view, ephemeral=True)
    view.message = await interaction.original_response()


@bot.tree.command(name="chuabaodanh", description="Xem danh sách những thành viên chưa báo danh Discord")
async def chuabaodanh(interaction: discord.Interaction):
    pending = db.execute("SELECT COUNT(*) FROM members WHERE discord_id IS NULL").fetchone()[0]
    if pending == 0:
        await interaction.response.send_message(
            "🎉 Tuyệt vời! 100% thành viên trong bang đều đã báo danh Discord!", ephemeral=True
        )
        return
    view = ListLayout(interaction.user.id, filter_mode="pending")
    await interaction.response.send_message(view=view, ephemeral=True)
    view.message = await interaction.original_response()


# =====================================================
#        QUẢN TRỊ VIÊN: /nhap, /xuat_csv, /xoa, /gan
# =====================================================
@bot.tree.command(name="nhap", description="(Admin) Nhập hoặc cập nhật danh sách bang từ file CSV")
@app_commands.describe(
    file="File CSV gồm các cột: ten, luc_chien, mon_phai, cap_do",
    xoa_nguoi_da_roi="Bật = Xóa những người không còn trong file CSV (đã rời bang)",
)
@app_commands.default_permissions(manage_guild=True)
async def nhap(
    interaction: discord.Interaction,
    file: discord.Attachment,
    xoa_nguoi_da_roi: bool = True,
):
    if file.size > 1_000_000:
        await interaction.response.send_message("❌ File quá lớn (tối đa 1MB).", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    raw = (await file.read()).decode("utf-8-sig", errors="replace")
    diff = process_csv_import(raw, xoa_nguoi_da_roi=xoa_nguoi_da_roi)
    await sync_all_sect_roles(interaction.guild)
    view = build_import_result_layout(diff)
    await interaction.followup.send(view=view, ephemeral=True)


@bot.tree.command(name="xuat_csv", description="(Admin) Xuất danh sách thành viên bang hiện tại ra file CSV")
@app_commands.default_permissions(manage_guild=True)
async def xuat_csv(interaction: discord.Interaction):
    rows = db.execute("SELECT * FROM members ORDER BY power DESC, ign ASC").fetchall()
    if not rows:
        await interaction.response.send_message("📭 Danh sách bang đang trống.", ephemeral=True)
        return

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ten", "luc_chien", "mon_phai", "cap_do", "discord_id", "nhat_tuyen_khien", "cap_nhat"])
    for r in rows:
        writer.writerow([
            r["ign"], r["power"], r["clazz"], r["level"],
            r["discord_id"] or "", r["ntk_partner"] or "", r["updated_at"]
        ])

    data = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
    filename = f"danh_sach_bang_{datetime.now(VN).strftime('%d_%m_%Y')}.csv"
    await interaction.response.send_message(
        content=f"📤 Đã xuất danh sách **{len(rows)}** thành viên bang:",
        file=discord.File(data, filename=filename),
        ephemeral=True,
    )


@bot.tree.command(name="gan_nhanvat", description="(Admin) Gán trực tiếp nhân vật cho một thành viên Discord")
@app_commands.describe(
    ten="Chọn tên nhân vật trong bang",
    thanh_vien="Chọn tài khoản Discord của thành viên",
)
@app_commands.default_permissions(manage_guild=True)
async def gan_nhanvat(interaction: discord.Interaction, ten: str, thanh_vien: discord.Member):
    row = db.execute("SELECT * FROM members WHERE ign = ?", (ten.strip(),)).fetchone()
    if not row:
        await interaction.response.send_message("❌ Không tìm thấy tên nhân vật này.", ephemeral=True)
        return
    db.execute(
        "UPDATE members SET discord_id = ?, updated_at = ? WHERE ign = ?",
        (thanh_vien.id, now(), row["ign"]),
    )
    db.commit()
    notes = await grant_member_role_and_nick(interaction.guild, thanh_vien.id, row["ign"])
    updated = db.execute("SELECT * FROM members WHERE ign = ?", (row["ign"],)).fetchone()
    await interaction.response.send_message(
        view=ProfileLayout(updated, header_title="🔗 Admin Đã Liên Kết Nhân Vật", extra_notes=notes),
        ephemeral=True,
    )


@gan_nhanvat.autocomplete("ten")
async def gan_nhanvat_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    return [
        app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100])
        for r in rows[:25]
    ]


@bot.tree.command(name="xoa", description="(Admin) Xóa một nhân vật khỏi danh sách bang")
@app_commands.describe(ten="Chọn tên nhân vật cần xóa")
@app_commands.default_permissions(manage_guild=True)
async def xoa(interaction: discord.Interaction, ten: str):
    cur = db.execute("DELETE FROM members WHERE ign = ?", (ten.strip(),))
    db.execute(
        "DELETE FROM rsvp WHERE discord_id NOT IN (SELECT discord_id FROM members WHERE discord_id IS NOT NULL)"
    )
    db.commit()
    msg = f"🗑️ Đã xóa **{ten}** khỏi danh sách bang." if cur.rowcount else "❌ Không tìm thấy tên nhân vật này."
    await interaction.response.send_message(msg, ephemeral=True)


@xoa.autocomplete("ten")
async def xoa_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    return [
        app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100])
        for r in rows[:25]
    ]


# =====================================================
#   TỰ ĐỘNG HÓA CUỐI TUẦN: DM ĐÒI FILE CN & BÁO CÁO T2
# =====================================================
async def send_sunday_dm_prompt() -> tuple[bool, str]:
    admin_id_str = get_setting("admin_id", "")
    if not admin_id_str:
        return False, "Chưa cấu hình Admin nhận DM. Hãy dùng lệnh `/cauhinh_tudong` trước."

    try:
        user = bot.get_user(int(admin_id_str)) or await bot.fetch_user(int(admin_id_str))
    except discord.HTTPException:
        return False, f"Không thể tìm thấy tài khoản Admin ID `{admin_id_str}`."

    stats = db.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN discord_id IS NOT NULL THEN 1 ELSE 0 END) AS done
        FROM members
        """
    ).fetchone()
    total = stats["total"] or 0
    done = stats["done"] or 0

    box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
    box.add_item(
        discord.ui.TextDisplay(
            "## 🔔 Chủ Nhật Rồi! Cho Mình Xin File Danh Sách Bang Nhé!\n"
            f"Chào Quản trị viên <@{user.id}>, đã đến giờ chốt sổ quân số cuối tuần để chuẩn bị cho **Sáng Thứ 2**."
        )
    )
    box.add_item(discord.ui.Separator())
    box.add_item(
        discord.ui.TextDisplay(
            f"📊 **Quân số hiện tại trong Bot:** `{total}` thành viên (`{done}/{total}` đã báo danh Discord)\n\n"
            "### 📥 Cách gửi danh sách mới siêu tốc:\n"
            "👉 Bạn chỉ cần **kéo thả trực tiếp file `.csv` danh sách bang vào thẳng khung chat DM này**.\n"
            "👉 Bot sẽ tự động:\n"
            "• Thêm thành viên mới vào bang & cập nhật lực chiến.\n"
            "• Tự động lọc và xóa những người đã rời bang.\n"
            "• Chuẩn bị sẵn **Báo cáo quân số đầu tuần** + **Mở bảng điểm danh Bang Chiến Thứ 7** vào sáng mai (Thứ 2)!"
        )
    )

    btn_export = discord.ui.Button(
        label="Tải File CSV Hiện Tại Để Đối Chiếu",
        emoji="📤",
        style=discord.ButtonStyle.secondary,
    )

    async def on_export_dm(inter: discord.Interaction):
        rows = db.execute("SELECT * FROM members ORDER BY power DESC, ign ASC").fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["ten", "luc_chien", "mon_phai", "cap_do"])
        for r in rows:
            writer.writerow([r["ign"], r["power"], r["clazz"], r["level"]])
        data = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
        await inter.response.send_message(
            content="📤 Đây là file CSV quân số hiện tại trong bot:",
            file=discord.File(data, filename="danh_sach_hien_tai.csv"),
            ephemeral=True,
        )

    btn_export.callback = on_export_dm
    row_act = discord.ui.ActionRow()
    row_act.add_item(btn_export)
    box.add_item(discord.ui.Separator())
    box.add_item(row_act)

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)

    try:
        await user.send(view=view)
        return True, f"Đã gửi tin nhắn DM đòi file CSV tới <@{user.id}>."
    except discord.Forbidden:
        return False, "Không thể gửi DM cho bạn (Hãy bật cho phép nhận tin nhắn từ thành viên cùng Server)."


async def send_monday_weekly_report(force_create_event: bool = False) -> tuple[bool, str]:
    chan_id_str = get_setting("announce_channel_id", "")
    if not chan_id_str:
        return False, "Chưa cài đặt kênh thông báo Thứ 2. Hãy chạy `/cauhinh_tudong` trước."

    try:
        channel = bot.get_channel(int(chan_id_str)) or await bot.fetch_channel(int(chan_id_str))
    except discord.HTTPException:
        return False, f"Không tìm thấy kênh thông báo ID `{chan_id_str}`."

    stats = db.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN discord_id IS NOT NULL THEN 1 ELSE 0 END) AS done,
               AVG(power) AS avg_power
        FROM members
        """
    ).fetchone()
    total = int(stats["total"] or 0)
    done = int(stats["done"] or 0)
    avg_power = int(stats["avg_power"] or 0)

    top3 = db.execute("SELECT ign, clazz, power FROM members ORDER BY power DESC LIMIT 3").fetchall()
    unlinked = db.execute(
        "SELECT ign, clazz FROM members WHERE discord_id IS NULL ORDER BY power DESC"
    ).fetchall()

    raw_diff = get_setting("latest_csv_diff", "")
    diff = json.loads(raw_diff) if raw_diff else None

    now_vn = datetime.now(VN)
    box = discord.ui.Container(accent_colour=discord.Colour(0x3498DB))
    box.add_item(
        discord.ui.TextDisplay(
            f"## 🏯 Điểm Danh Quân Số Đầu Tuần ({now_vn.strftime('%d/%m/%Y')})\n"
            f"Chúc toàn thể huynh đệ bang hội một tuần mới bứt phá lực chiến và sẵn sàng cho **Bang Chiến Thứ 7**!"
        )
    )
    box.add_item(discord.ui.Separator())

    overview = (
        f"👥 **Quân số hiện tại:** **{total}** thành viên\n"
        f"✅ **Đã liên kết Discord:** **{done}/{total}** {progress_bar(done, total, 10)}\n"
        f"⚔️ **Lực chiến trung bình:** `{avg_power:,}`"
    )
    if top3:
        top_str = "  ·  ".join(
            f"{rank_badge(i)} **{r['ign']}** (`{r['power']:,}`)"
            for i, r in enumerate(top3, start=1)
        )
        overview += f"\n🏆 **Top Lực Chiến:** {top_str}"
    box.add_item(discord.ui.TextDisplay(overview))

    if diff and (int(time.time()) - diff.get("sync_ts", 0) <= 3 * 86400):
        box.add_item(discord.ui.Separator())
        added_txt = ", ".join(diff["added"][:15]) if diff["added"] else "*Không có*"
        removed_txt = ", ".join(diff["removed"][:15]) if diff["removed"] else "*Không có*"
        box.add_item(
            discord.ui.TextDisplay(
                f"### 🔄 Biến Động Nhân Sự Tuần Này *(Cập nhật: {diff['sync_time']})*\n"
                f"🆕 **Thành viên mới ({len(diff['added'])}):** {added_txt}\n"
                f"🚪 **Đã rời bang ({len(diff['removed'])}):** {removed_txt}"
            )
        )

    if unlinked:
        box.add_item(discord.ui.Separator())
        unlinked_names = ", ".join(f"**{r['ign']}**" for r in unlinked[:20])
        more_ul = f" … (+{len(unlinked) - 20} người)" if len(unlinked) > 20 else ""
        box.add_item(
            discord.ui.TextDisplay(
                f"⚠️ **Còn {len(unlinked)} thành viên chưa báo danh Discord:**\n"
                f"{unlinked_names}{more_ul}\n"
                "-# Hãy bấm nút **🪪 Báo danh** ngay trên bảng Bang Chiến bên dưới để chọn nhân vật!"
            )
        )

    report_view = discord.ui.LayoutView(timeout=None)
    report_view.add_item(box)
    await channel.send(view=report_view)

    auto_ev = get_setting("auto_create_event", "1") == "1" or force_create_event
    created_ev_info = ""
    if auto_ev:
        sat_dt = next_saturday_20h()
        sat_ts = int(sat_dt.timestamp())
        existing = db.execute(
            "SELECT id FROM events WHERE closed = 0 AND ABS(start_ts - ?) < 86400",
            (sat_ts,),
        ).fetchone()
        if not existing:
            ev_title = f"Bang Chiến Thứ 7 ({sat_dt.strftime('%d/%m')})"
            cur = db.execute(
                "INSERT INTO events (title, start_ts, duration, capacity) VALUES (?, ?, 60, 60)",
                (ev_title, sat_ts),
            )
            db.commit()
            eid = cur.lastrowid
            ev_msg = await channel.send(view=EventLayout(eid))
            db.execute(
                "UPDATE events SET channel_id = ?, message_id = ? WHERE id = ?",
                (channel.id, ev_msg.id, eid),
            )
            db.commit()
            bot.add_view(EventLayout(eid), message_id=ev_msg.id)
            created_ev_info = f" & Tự động mở bảng **{ev_title} (#{eid})**"

    return True, f"Đã đăng Báo cáo quân số đầu tuần lên <#{channel.id}>{created_ev_info}!"


@bot.tree.command(
    name="cauhinh_tudong",
    description="(Admin) Cài đặt tự động DM đòi file tối Chủ Nhật & Đăng báo cáo sáng Thứ 2",
)
@app_commands.describe(
    kenh_thong_bao="Kênh sẽ tự động đăng báo cáo quân số & bảng Bang Chiến vào sáng Thứ 2",
    admin_nhan_dm="Người sẽ được Bot nhắn tin DM đòi file CSV vào tối Chủ Nhật (Mặc định: Bạn)",
    gio_dm_chu_nhat="Giờ Bot nhắn DM tối Chủ Nhật theo giờ VN (Mặc định: 21:00)",
    gio_bao_cao_thu_2="Giờ Bot đăng thông báo sáng Thứ 2 theo giờ VN (Mặc định: 08:00)",
    tu_mo_bang_chien="Tự động mở luôn bảng tích dấu Bang Chiến Thứ 7 vào sáng Thứ 2",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def cauhinh_tudong(
    interaction: discord.Interaction,
    kenh_thong_bao: discord.TextChannel,
    admin_nhan_dm: discord.Member = None,
    gio_dm_chu_nhat: str = "21:00",
    gio_bao_cao_thu_2: str = "08:00",
    tu_mo_bang_chien: bool = True,
):
    target_admin = admin_nhan_dm or interaction.user
    try:
        datetime.strptime(gio_dm_chu_nhat.strip(), "%H:%M")
        datetime.strptime(gio_bao_cao_thu_2.strip(), "%H:%M")
    except ValueError:
        await interaction.response.send_message(
            "❌ Định dạng giờ không hợp lệ! Hãy nhập kiểu `HH:MM` (VD: `21:00` hoặc `08:00`).",
            ephemeral=True,
        )
        return

    set_setting("announce_channel_id", str(kenh_thong_bao.id))
    set_setting("admin_id", str(target_admin.id))
    set_setting("dm_hour_sun", gio_dm_chu_nhat.strip())
    set_setting("report_hour_mon", gio_bao_cao_thu_2.strip())
    set_setting("auto_create_event", "1" if tu_mo_bang_chien else "0")

    box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
    box.add_item(discord.ui.TextDisplay("## ⚙️ Đã Lưu Cấu Hình Tự Động Hàng Tuần"))
    box.add_item(discord.ui.Separator())
    box.add_item(
        discord.ui.TextDisplay(
            f"👤 **Admin nhận DM đòi file CSV:** <@{target_admin.id}>\n"
            f"🕘 **Giờ DM tối Chủ Nhật:** `{gio_dm_chu_nhat.strip()}` hàng tuần\n"
            f"📢 **Kênh đăng báo cáo sáng Thứ 2:** <#{kenh_thong_bao.id}>\n"
            f"🕗 **Giờ đăng báo cáo sáng Thứ 2:** `{gio_bao_cao_thu_2.strip()}` hàng tuần\n"
            f"⚔️ **Tự động mở Bang Chiến Thứ 7:** `{'Bật' if tu_mo_bang_chien else 'Tắt'}`\n\n"
            "-# 💡 Mẹo: Bạn có thể gõ `/test_tudong` để thử nghiệm ngay việc Bot nhắn DM hoặc đăng báo cáo!"
        )
    )
    view = discord.ui.LayoutView(timeout=180)
    view.add_item(box)
    await interaction.response.send_message(view=view, ephemeral=True)


@bot.tree.command(
    name="test_tudong",
    description="(Admin) Chạy thử ngay tính năng Bot DM đòi file CSV hoặc Đăng báo cáo Thứ 2",
)
@app_commands.describe(che_do="Chọn tính năng bạn muốn chạy thử ngay lập tức")
@app_commands.choices(
    che_do=[
        app_commands.Choice(name="🔔 Thử Bot nhắn DM đòi file CSV (Giống tối Chủ Nhật)", value="dm"),
        app_commands.Choice(name="📢 Thử đăng Báo cáo Quân số & Mở Bang Chiến (Giống sáng Thứ 2)", value="report"),
    ]
)
@app_commands.default_permissions(manage_guild=True)
async def test_tudong(interaction: discord.Interaction, che_do: app_commands.Choice[str]):
    await interaction.response.defer(ephemeral=True)
    if che_do.value == "dm":
        if not get_setting("admin_id"):
            set_setting("admin_id", str(interaction.user.id))
        ok, msg = await send_sunday_dm_prompt()
    else:
        if not get_setting("announce_channel_id") and interaction.channel:
            set_setting("announce_channel_id", str(interaction.channel.id))
        ok, msg = await send_monday_weekly_report(force_create_event=True)

    prefix = "✅" if ok else "⚠️"
    await interaction.followup.send(f"{prefix} {msg}", ephemeral=True)


# =====================================================
#      SỰ KIỆN BANG CHIẾN THỨ 7 & NHẤT TUYẾN KHIÊN
# =====================================================
def next_saturday_20h() -> datetime:
    now_vn = datetime.now(VN)
    days_ahead = (5 - now_vn.weekday()) % 7
    target = (now_vn + timedelta(days=days_ahead)).replace(
        hour=20, minute=0, second=0, microsecond=0
    )
    if target <= now_vn:
        target += timedelta(days=7)
    return target


def detailed_rsvp_list(event_id: int, status: str) -> list[sqlite3.Row]:
    if status == "pending":
        return db.execute(
            """
            SELECT ign, clazz, power, level, discord_id, ntk_partner FROM members
            WHERE discord_id IS NULL
               OR discord_id NOT IN (SELECT discord_id FROM rsvp WHERE event_id = ?)
            ORDER BY power DESC, ign ASC
            """,
            (event_id,),
        ).fetchall()
    return db.execute(
        """
        SELECT m.ign, m.clazz, m.power, m.level, m.discord_id, m.ntk_partner, r.note, r.mode
        FROM rsvp r
        JOIN (
            SELECT m1.discord_id, m1.ign, m1.clazz, m1.level, m1.ntk_partner, m1.power
            FROM members m1
            WHERE m1.discord_id IS NOT NULL
              AND m1.ign = (
                SELECT m2.ign FROM members m2
                WHERE m2.discord_id = m1.discord_id
                ORDER BY m2.power DESC, m2.ign ASC
                LIMIT 1
              )
        ) m ON m.discord_id = r.discord_id
        WHERE r.event_id = ? AND r.status = ?
        ORDER BY m.power DESC, m.ign ASC
        """,
        (event_id, status),
    ).fetchall()


def get_attending_ntk_pairs(yes_rows: list[sqlite3.Row]) -> list[tuple[sqlite3.Row, sqlite3.Row]]:
    """Tìm các cặp có Nhất Tuyến Khiên cùng bấm Tham gia Bang Chiến."""
    by_ign = {r["ign"].lower(): r for r in yes_rows}
    visited = set()
    pairs = []
    for r in yes_rows:
        ign_low = r["ign"].lower()
        if ign_low in visited or not r["ntk_partner"]:
            continue
        p_low = r["ntk_partner"].lower()
        if p_low in by_ign and p_low != ign_low and p_low not in visited:
            partner_row = by_ign[p_low]
            visited.add(ign_low)
            visited.add(p_low)
            pairs.append((r, partner_row))
    return pairs


def build_auto_squads(attending_rows: list[sqlite3.Row], squad_size: int = 6) -> list[list[sqlite3.Row]]:
    """
    Thuật toán chia Tổ Đội 6 người thông minh cho Nghịch Thủy Hàn:
    1. Ưu tiên xếp các cặp có Nhất Tuyến Khiên đi cùng nhau vào chung 1 Tổ Đội.
    2. Cân bằng mỗi đội có Chống chịu (Thiết Y/Thương Lan) + Trị liệu (Tố Vấn/Triều Quang) + Sát thương.
    """
    if not attending_rows:
        return []
    num_squads = max(1, -(-len(attending_rows) // squad_size))
    squads = [[] for _ in range(num_squads)]
    placed_igns = set()

    ntk_pairs = get_attending_ntk_pairs(attending_rows)
    for idx, (p1, p2) in enumerate(ntk_pairs):
        for sq_i in range(num_squads):
            sq = squads[(idx + sq_i) % num_squads]
            if len(sq) <= squad_size - 2:
                sq.append(p1)
                sq.append(p2)
                placed_igns.add(p1["ign"].lower())
                placed_igns.add(p2["ign"].lower())
                break

    remaining = [r for r in attending_rows if r["ign"].lower() not in placed_igns]
    tanks = [r for r in remaining if get_sect(r["clazz"])[2] == "Chống chịu"]
    healers = [r for r in remaining if get_sect(r["clazz"])[2] == "Trị liệu"]
    dps = [r for r in remaining if get_sect(r["clazz"])[2] not in ("Chống chịu", "Trị liệu")]

    for p in tanks:
        target_sq = min(
            [sq for sq in squads if len(sq) < squad_size],
            key=lambda s: (sum(1 for m in s if get_sect(m["clazz"])[2] == "Chống chịu"), len(s)),
            default=None,
        )
        if target_sq is not None:
            target_sq.append(p)

    for p in healers:
        target_sq = min(
            [sq for sq in squads if len(sq) < squad_size],
            key=lambda s: (sum(1 for m in s if get_sect(m["clazz"])[2] == "Trị liệu"), len(s)),
            default=None,
        )
        if target_sq is not None:
            target_sq.append(p)

    for p in dps:
        for sq in squads:
            if len(sq) < squad_size:
                sq.append(p)
                break

    return [sq for sq in squads if sq]


def event_stats(event_id: int) -> dict:
    ev = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    ts = int(time.time())
    start = ev["start_ts"]
    end = start + ev["duration"] * 60

    if ev["closed"] or ts >= end:
        status, color = "⚫ **ĐÃ KẾT THÚC**", 0x95A5A6
    elif ts >= start:
        status, color = "🔴 **ĐANG KHAI CHIẾN!**", 0xE74C3C
    else:
        status, color = "🟢 **ĐANG MỞ ĐIỂM DANH**", 0x2ECC71

    yes_rows = detailed_rsvp_list(event_id, "yes")
    late_rows = detailed_rsvp_list(event_id, "late")
    no_rows = detailed_rsvp_list(event_id, "no")
    pend_rows = detailed_rsvp_list(event_id, "pending")

    yes = len(yes_rows)
    late = len(late_rows)
    going = list(yes_rows) + list(late_rows)
    pvp = sum(1 for r in going if r["mode"] == "pvp")
    pve = sum(1 for r in going if r["mode"] == "pve")
    no_mode = len(going) - pvp - pve
    no = len(no_rows)
    pending = len(pend_rows)

    avg_pwr = round(sum(r["power"] for r in yes_rows) / yes) if yes else 0

    class_counts = {}
    role_counts = {"Chống chịu": 0, "Trị liệu": 0, "Sát thương": 0}
    for r in yes_rows:
        c = normalize_sect(r["clazz"])
        class_counts[c] = class_counts.get(c, 0) + 1
        role_name = get_sect(c)[2]
        if role_name in role_counts:
            role_counts[role_name] += 1

    when = f"{status}\n🗓️ **Thời gian:** <t:{start}:F> – <t:{end}:t>"
    if ts < start:
        when += f"  *(Khai chiến <t:{start}:R>)*"

    sect_parts = []
    for clazz_name, count in sorted(class_counts.items(), key=lambda x: -x[1]):
        short, icon, _, _, _ = get_sect(clazz_name)
        sect_parts.append(f"{icon} **{short}** `{count}`")

    lineup_summary = (
        f"🛡️ **Chống chịu:** `{role_counts['Chống chịu']}`  ·  "
        f"🌸 **Trị liệu:** `{role_counts['Trị liệu']}`  ·  "
        f"🔥 **Sát thương:** `{role_counts['Sát thương']}`  ·  "
        f"⚔️ **LC Trung bình:** `{avg_pwr:,}`"
    )
    if sect_parts:
        lineup_summary += "\n" + "   ".join(sect_parts)
    else:
        lineup_summary += "\n*Chưa có thành viên nào tích dấu Tham gia.*"

    ntk_pairs = get_attending_ntk_pairs(yes_rows)
    total_ntk_in_guild = db.execute(
        "SELECT COUNT(*) FROM members WHERE ntk_partner IS NOT NULL AND ntk_partner != ''"
    ).fetchone()[0] // 2

    if ntk_pairs:
        pair_strs = [f"**{a['ign']}** 🧶 **{b['ign']}**" for a, b in ntk_pairs[:6]]
        more_p = f" *(+{len(ntk_pairs) - 6} cặp)*" if len(ntk_pairs) > 6 else ""
        ntk_line = (
            f"🧶 **Nhất Tuyến Khiên đi cùng ({len(ntk_pairs)} cặp):** "
            + "  ·  ".join(pair_strs)
            + more_p
        )
    else:
        ntk_line = (
            f"🧶 **Nhất Tuyến Khiên:** `{total_ntk_in_guild}` cặp đã đăng ký "
            "*(Ấn vào nút **Nhất Tuyến Khiên** bên phải để chọn tên người có Nhất Tuyến Khiên cùng với mình)*"
        )

    return {
        "title": ev["title"],
        "color": color,
        "when": when,
        "yes_line": f"### ✅ Tham gia: **{yes}/{ev['capacity']}**",
        "mode_line": (
            "### 🎯 Bạn đánh PVP hay PVE?\n"
            f"⚔️ **PVP** `{pvp}`   ·   🏯 **PVE (Đẩy trụ)** `{pve}`   ·   ❔ Chưa chọn `{no_mode}`"
        ),
        "late_line": f"🕒 **Đi trễ / Dự bị:** `{late}` người   *(Sẵn sàng vào thay khi thiếu người)*",
        "no_line": f"❌ **Báo vắng:** `{no}` người   ·   ⏳ **Chưa tích dấu:** `{pending}` người",
        "ntk_line": ntk_line,
        "lineup": lineup_summary,
    }


def format_roster(rows: list[sqlite3.Row], limit: int = 900) -> str:
    if not rows:
        return "*Chưa có ai*"
    out = []
    cur_len = 0
    for i, r in enumerate(rows, start=1):
        _, icon, _, _, _ = get_sect(r["clazz"])
        ntk = f" 🧶`{r['ntk_partner']}`" if r["ntk_partner"] else ""
        line = f"`{i:>2}.` {icon} **{r['ign']}** (`{r['power'] // 1000}k`){ntk}"
        if cur_len + len(line) + 2 > limit:
            out.append(f"*… và +{len(rows) - i + 1} thành viên khác*")
            break
        out.append(line)
        cur_len += len(line) + 2
    return "\n".join(out)


ROSTER_MAX_LINES = 40  # tối đa số dòng mỗi trang (cho dễ đọc)
ROSTER_PAGE_BUDGET = 2800  # số ký tự tối đa cho phần danh sách mỗi trang (Discord giới hạn ~4000 cho cả tin nhắn)


def roster_line(i: int, r, mark_unlinked: bool = False) -> str:
    _, icon, _, _, _ = get_sect(r["clazz"])
    ntk = f" 🧶`{r['ntk_partner']}`" if r["ntk_partner"] else ""
    flag = " ⚪" if (mark_unlinked and not r["discord_id"]) else ""
    mode = r["mode"] if "mode" in r.keys() else ""
    mode_tag = {"pvp": " ⚔️`PVP`", "pve": " 🏯`PVE`"}.get(mode, "")
    return f"`{i:>2}.` {icon} **{r['ign']}** (`{r['power'] // 1000}k`){mode_tag}{ntk}{flag}"


def paginate_roster(rows, budget: int = ROSTER_PAGE_BUDGET, mark_unlinked: bool = False) -> list:
    """Chia danh sách thành các trang theo số ký tự, KHÔNG bỏ sót ai. Số thứ tự chạy liên tục giữa các trang."""
    pages, cur, size = [], [], 0
    for i, r in enumerate(rows, start=1):
        line = roster_line(i, r, mark_unlinked)
        if cur and (size + len(line) + 1 > budget or len(cur) >= ROSTER_MAX_LINES):
            pages.append(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        pages.append(cur)
    return pages or [[]]


class RosterLayout(discord.ui.LayoutView):
    """Danh sách quân số đầy đủ, có tab (Tham gia / Dự bị / Vắng / Chưa tích dấu) và chuyển trang."""

    TABS = [
        ("yes", "Tham gia", "✅", "Tham Gia Chính Thức"),
        ("late", "Dự bị", "🕒", "Đi Trễ / Dự Bị"),
        ("no", "Vắng", "❌", "Báo Vắng"),
        ("pending", "Chưa tích dấu", "⏳", "Chưa Tích Dấu"),
    ]

    def __init__(self, event_id: int, tab: str = "yes", page: int = 0):
        super().__init__(timeout=600)
        self.event_id, self.tab, self.page = event_id, tab, page
        self.build()

    def build(self):
        self.clear_items()
        ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
        box = discord.ui.Container(accent_colour=discord.Colour(0x3498DB))
        if not ev:
            box.add_item(discord.ui.TextDisplay("❌ Sự kiện không còn tồn tại."))
            self.add_item(box)
            return

        data = {k: detailed_rsvp_list(self.event_id, k) for k, _, _, _ in self.TABS}
        rows = data[self.tab]
        pages = paginate_roster(rows, mark_unlinked=(self.tab == "pending"))
        self.page = max(0, min(self.page, len(pages) - 1))

        box.add_item(discord.ui.TextDisplay(f"## 📋 Quân Số Bang Chiến — {ev['title']}"))

        tab_row = discord.ui.ActionRow()
        for key, label, emoji, _full in self.TABS:
            count = f"{len(data[key])}/{ev['capacity']}" if key == "yes" else str(len(data[key]))
            btn = discord.ui.Button(
                label=f"{label} ({count})",
                emoji=emoji,
                style=discord.ButtonStyle.primary if key == self.tab else discord.ButtonStyle.secondary,
            )
            btn.callback = self.make_tab(key)
            tab_row.add_item(btn)
        box.add_item(tab_row)
        box.add_item(discord.ui.Separator())

        _k, _l, emoji, full = next(t for t in self.TABS if t[0] == self.tab)
        head = f"### {emoji} {full} · {len(rows)} người"
        if len(pages) > 1:
            head += f" · trang {self.page + 1}/{len(pages)}"
        body = "\n".join(pages[self.page]) or "*Chưa có ai*"
        box.add_item(discord.ui.TextDisplay(f"{head}\n{body}"))
        if self.tab == "pending":
            box.add_item(discord.ui.TextDisplay("-# ⚪ = chưa báo danh Discord (bot chưa tag nhắc nhở được)"))

        if len(pages) > 1:
            sec = discord.ButtonStyle.secondary
            nav = discord.ui.ActionRow()
            first = discord.ui.Button(emoji="⏮️", style=sec, disabled=(self.page == 0))
            prev = discord.ui.Button(emoji="◀️", style=sec, disabled=(self.page == 0))
            ind = discord.ui.Button(label=f"{self.page + 1}/{len(pages)}", style=discord.ButtonStyle.primary, disabled=True)
            nxt = discord.ui.Button(emoji="▶️", style=sec, disabled=(self.page >= len(pages) - 1))
            last = discord.ui.Button(emoji="⏭️", style=sec, disabled=(self.page >= len(pages) - 1))
            first.callback = self.make_goto(lambda: 0)
            prev.callback = self.make_goto(lambda: self.page - 1)
            nxt.callback = self.make_goto(lambda: self.page + 1)
            last.callback = self.make_goto(lambda: len(pages) - 1)
            for b in (first, prev, ind, nxt, last):
                nav.add_item(b)
            box.add_item(nav)
        self.add_item(box)

    def make_tab(self, key: str):
        async def cb(interaction: discord.Interaction):
            self.tab, self.page = key, 0
            self.build()
            await interaction.response.edit_message(view=self)

        return cb

    def make_goto(self, target):
        async def cb(interaction: discord.Interaction):
            self.page = target()
            self.build()
            await interaction.response.edit_message(view=self)

        return cb


PING_CHUNK = 45       # số người tag tối đa trong mỗi tin nhắn (để không vượt 2000 ký tự)
PING_COOLDOWN = 600   # giây: chống bấm liên tục làm phiền mọi người (10 phút)


def build_ping_messages(title: str, start_ts: int, jump_url: str, mentions: list, unlinked_count: int) -> list:
    """Chia danh sách tag thành các tin nhắn gửi ra kênh. Tin đầu có tiêu đề, tin cuối có lời nhắc."""
    chunks = [mentions[i : i + PING_CHUNK] for i in range(0, len(mentions), PING_CHUNK)]
    msgs = []
    for i, chunk in enumerate(chunks):
        text = ""
        if i == 0:
            text += f"🔔 **NHẮC NHỞ TÍCH DẤU · {title}**\n"
        text += " ".join(chunk)
        if i == len(chunks) - 1:
            text += (
                f"\n\n📌 Bang chiến bắt đầu <t:{start_ts}:R>. "
                f"Mọi người bấm **Tham gia** hoặc **Vắng** trên bảng sự kiện nhé 👉 {jump_url}"
            )
            if unlinked_count:
                text += (
                    f"\n-# Còn {unlinked_count} nhân vật chưa báo danh Discord nên bot chưa tag được, "
                    "hãy bấm **Báo danh** trên bảng sự kiện."
                )
        msgs.append(text)
    return msgs


async def handle_click(interaction: discord.Interaction, event_id: int, key: str):
    ev = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not ev:
        await interaction.response.send_message("❌ Sự kiện không còn tồn tại.", ephemeral=True)
        return
    uid = interaction.user.id

    # NÚT BÁO DANH TRỰC TIẾP TRÊN BẢNG BANG CHIẾN
    if key == "baodanh_ui":
        picker = InteractiveMemberPicker(uid, mode="baodanh", event_id=event_id, build_immediately=False)
        await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
        return

    # NÚT CHỌN NHẤT TUYẾN KHIÊN TRỰC TIẾP TRÊN BẢNG BANG CHIẾN
    if key == "ntk_ui":
        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (uid,)
        ).fetchone()
        if not me:
            picker = InteractiveMemberPicker(uid, mode="baodanh", event_id=event_id, build_immediately=False)
            await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
            return
        ntk_picker = InteractiveMemberPicker(uid, mode="ntk", event_id=event_id, build_immediately=False)
        await interaction.response.send_modal(SearchNameModal(ntk_picker, is_initial=True))
        return

    if key == "list":
        await interaction.response.send_message(view=RosterLayout(event_id), ephemeral=True)
        return

    if key == "squads":
        yes_rows = detailed_rsvp_list(event_id, "yes")
        late_rows = detailed_rsvp_list(event_id, "late")
        if not yes_rows:
            await interaction.response.send_message(
                "📭 Chưa có thành viên nào bấm **Tham gia** để xếp đội hình.", ephemeral=True
            )
            return

        squads = build_auto_squads(yes_rows, squad_size=6)
        box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
        box.add_item(
            discord.ui.TextDisplay(
                f"## ⚔️ Gợi Ý Chia Đội Hình — {ev['title']}\n"
                f"-# Ưu tiên xếp các cặp có 🧶 Nhất Tuyến Khiên chung 1 đội & cân bằng Thiết Y + Tố Vấn + Sát thương"
            )
        )
        box.add_item(discord.ui.Separator())

        squad_texts = []
        for idx, sq in enumerate(squads, start=1):
            avg_sq = round(sum(p["power"] for p in sq) / len(sq))
            sq_igns = {p["ign"].lower() for p in sq}
            members_str = " · ".join(
                f"{get_sect(p['clazz'])[1]} **{p['ign']}**"
                + ("🧶" if p["ntk_partner"] and p["ntk_partner"].lower() in sq_igns else "")
                + f" (`{p['power'] // 1000}k`)"
                for p in sq
            )
            squad_texts.append(f"**🚩 Tổ Đội {idx}** *(TB: {avg_sq:,})*\n{members_str}")

        box.add_item(discord.ui.TextDisplay("\n\n".join(squad_texts[:10])))

        btn_csv = discord.ui.Button(
            label="Tải File CSV Chia Đội", emoji="📥", style=discord.ButtonStyle.success
        )

        async def export_squads_csv(inter: discord.Interaction):
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["To_Doi", "Vi_Tri", "Ten_Nhan_Vat", "Mon_Phai", "Vai_Tro", "Luc_Chien", "Nhat_Tuyen_Khien", "Trang_Thai"])
            for s_idx, sq in enumerate(squads, start=1):
                for m_idx, p in enumerate(sq, start=1):
                    writer.writerow([
                        f"Đội {s_idx}", m_idx, p["ign"], p["clazz"],
                        get_sect(p["clazz"])[2], p["power"], p["ntk_partner"] or "", "Chính thức"
                    ])
            for p in late_rows:
                writer.writerow([
                    "Dự bị / Đi trễ", "-", p["ign"], p["clazz"],
                    get_sect(p["clazz"])[2], p["power"], p["ntk_partner"] or "", "Dự bị"
                ])

            data = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
            await inter.response.send_message(
                content=f"📥 File chia đội hình **{ev['title']}**:",
                file=discord.File(data, filename=f"chia_doi_bang_chien_{event_id}.csv"),
                ephemeral=True,
            )

        btn_csv.callback = export_squads_csv
        row_act = discord.ui.ActionRow()
        row_act.add_item(btn_csv)
        box.add_item(discord.ui.Separator())
        box.add_item(row_act)

        view = discord.ui.LayoutView(timeout=180)
        view.add_item(box)
        await interaction.response.send_message(view=view, ephemeral=True)
        return

    if key == "mine":
        row = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (uid,)
        ).fetchone()
        if not row:
            picker = InteractiveMemberPicker(uid, mode="baodanh", event_id=event_id, build_immediately=False)
            await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
            return
        await interaction.response.send_message(
            view=ProfileLayout(row), ephemeral=True
        )
        return

    if key == "ping":
        if not interaction.permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 Chỉ Quản trị viên mới sử dụng được tính năng nhắc nhở này.", ephemeral=True
            )
            return
        if ev["closed"] or int(time.time()) >= ev["start_ts"] + ev["duration"] * 60:
            await interaction.response.send_message(
                "🔒 Sự kiện này đã kết thúc, không cần nhắc nữa.", ephemeral=True
            )
            return

        last = int(get_setting(f"ping_last_{event_id}", "0") or 0)
        wait = PING_COOLDOWN - (int(time.time()) - last)
        if wait > 0:
            await interaction.response.send_message(
                f"⏳ Bot vừa tag nhắc nhở <t:{last}:R>. Để tránh làm phiền mọi người, "
                f"hãy chờ thêm khoảng **{wait // 60 + 1} phút** rồi bấm lại.",
                ephemeral=True,
            )
            return

        pend_rows = detailed_rsvp_list(event_id, "pending")
        # Mỗi người chỉ tag 1 lần dù có nhiều nhân vật
        mentions = list(dict.fromkeys(f"<@{r['discord_id']}>" for r in pend_rows if r["discord_id"]))
        unlinked = [r["ign"] for r in pend_rows if not r["discord_id"]]
        if not mentions:
            await interaction.response.send_message(
                "ℹ️ Không có ai để tag: những người chưa tích dấu đều chưa báo danh Discord "
                "(hoặc tất cả đã tích dấu rồi).",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        msgs = build_ping_messages(
            ev["title"], ev["start_ts"], interaction.message.jump_url, mentions, len(unlinked)
        )
        allowed = discord.AllowedMentions(users=True, roles=False, everyone=False)
        sent = 0
        try:
            for i, text in enumerate(msgs):
                await interaction.channel.send(
                    text,
                    allowed_mentions=allowed,
                    reference=interaction.message if i == 0 else None,
                    mention_author=False,
                )
                sent += 1
        except discord.HTTPException:
            pass
        if sent:
            set_setting(f"ping_last_{event_id}", str(int(time.time())))

        box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71 if sent == len(msgs) else 0xE74C3C))
        if sent == len(msgs):
            box.add_item(discord.ui.TextDisplay(f"## ✅ Bot đã tag nhắc nhở {len(mentions)} người"))
        else:
            box.add_item(
                discord.ui.TextDisplay(
                    "## ⚠️ Bot chưa gửi được hết tin nhắn\n"
                    "Hãy kiểm tra bot có quyền **Gửi tin nhắn** và **Gắn thẻ** trong kênh này."
                )
            )
        if unlinked:
            box.add_item(discord.ui.Separator())
            box.add_item(
                discord.ui.TextDisplay(
                    f"⚪ **Chưa báo danh Discord, bot chưa tag được ({len(unlinked)}):** "
                    + ", ".join(unlinked[:35])
                )
            )
        view = discord.ui.LayoutView(timeout=180)
        view.add_item(box)
        await interaction.followup.send(view=view, ephemeral=True)
        return

    if ev["closed"] or int(time.time()) >= ev["start_ts"] + ev["duration"] * 60:
        await interaction.response.send_message("🔒 Sự kiện Bang Chiến này đã kết thúc.", ephemeral=True)
        return

    member = db.execute(
        "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (uid,)
    ).fetchone()
    if not member:
        picker = InteractiveMemberPicker(
            uid, mode="baodanh", event_id=event_id, auto_rsvp_status=key, build_immediately=False
        )
        await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
        return

    if key in ("pvp", "pve"):
        cur = db.execute(
            "SELECT status, mode FROM rsvp WHERE event_id = ? AND discord_id = ?", (event_id, uid)
        ).fetchone()
        label = "⚔️ PVP" if key == "pvp" else "🏯 PVE (Đẩy trụ)"
        if cur and cur["status"] in ("yes", "late"):
            new_mode = "" if cur["mode"] == key else key
            db.execute(
                "UPDATE rsvp SET mode = ?, updated_at = ? WHERE event_id = ? AND discord_id = ?",
                (new_mode, int(time.time()), event_id, uid),
            )
            msg = f"✅ Bạn đã chọn **{label}**." if new_mode else f"↩️ Đã bỏ chọn **{label}**."
        else:
            # Chưa tham gia (hoặc đang báo vắng): chọn vai trò = tự động tham gia luôn
            yes_count = db.execute(
                "SELECT COUNT(*) FROM rsvp WHERE event_id = ? AND status = 'yes'", (event_id,)
            ).fetchone()[0]
            status = "yes" if yes_count < ev["capacity"] else "late"
            if db.is_mysql:
                db.execute(
                    """
                    INSERT INTO rsvp (event_id, discord_id, status, mode, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON DUPLICATE KEY UPDATE
                        status = VALUES(status), mode = VALUES(mode), updated_at = VALUES(updated_at)
                    """,
                    (event_id, uid, status, key, int(time.time())),
                )
            else:
                db.execute(
                    """
                    INSERT INTO rsvp (event_id, discord_id, status, mode, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(event_id, discord_id) DO UPDATE SET
                        status = excluded.status, mode = excluded.mode, updated_at = excluded.updated_at
                    """,
                    (event_id, uid, status, key, int(time.time())),
                )
            msg = f"✅ Bạn đã chọn **{label}** và được ghi danh **" + (
                "Tham gia**." if status == "yes" else "Đi trễ / Dự bị** (đội chính đã đủ người)."
            )
        db.commit()
        await interaction.response.edit_message(view=EventLayout(event_id))
        await interaction.followup.send(msg, ephemeral=True)
        return

    old = db.execute(
        "SELECT status FROM rsvp WHERE event_id = ? AND discord_id = ?", (event_id, uid)
    ).fetchone()

    if old and old["status"] == key:
        # Không hủy bằng cách bấm lại: muốn đổi thì bấm nút trạng thái khác
        hint = {
            "yes": "✅ Bạn **đã Tham gia** rồi. Nếu không đi được, hãy bấm **❌ Báo vắng**.",
            "late": "🕒 Bạn **đã đăng ký Đi trễ / Dự bị** rồi. Muốn đổi, hãy bấm **✅ Tham gia** hoặc **❌ Báo vắng**.",
            "no": "❌ Bạn **đã Báo vắng** rồi. Nếu đi được, hãy bấm **✅ Tham gia**.",
        }.get(key, "Bạn đã chọn trạng thái này rồi.")
        await interaction.response.send_message(hint, ephemeral=True)
        return
    else:
        if key == "yes":
            yes_count = db.execute(
                "SELECT COUNT(*) FROM rsvp WHERE event_id = ? AND status = 'yes'", (event_id,)
            ).fetchone()[0]
            if yes_count >= ev["capacity"]:
                await interaction.response.send_message(
                    f"⚠️ Đội hình chính thức đã đủ **{ev['capacity']}/{ev['capacity']}** người! "
                    "Bạn hãy bấm nút **🕒 Đi trễ / Dự bị** để vào danh sách chờ nhé.",
                    ephemeral=True,
                )
                return
        if db.is_mysql:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, updated_at)
                VALUES (?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    status = VALUES(status),
                    updated_at = VALUES(updated_at)
                """,
                (event_id, uid, key, int(time.time())),
            )
        else:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(event_id, discord_id) DO UPDATE SET
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (event_id, uid, key, int(time.time())),
            )
    db.commit()
    await interaction.response.edit_message(view=EventLayout(event_id))


def make_button(event_id: int, key: str, label: str, style: discord.ButtonStyle, emoji: str, disabled: bool = False):
    btn = discord.ui.Button(
        label=label,
        style=style,
        emoji=emoji,
        custom_id=f"ev:{event_id}:{key}",
        disabled=disabled,
    )

    async def callback(interaction: discord.Interaction):
        await handle_click(interaction, event_id, key)

    btn.callback = callback
    return btn


class EventLayout(discord.ui.LayoutView):
    """
    Bảng Trung Tâm Bang Chiến Thứ 7 (Components V2):
    - Tích hợp dòng chọn 🧶 Nhất Tuyến Khiên trực tiếp.
    - Tích hợp nút 🪪 Báo danh nhân vật ngay trên bảng.
    """

    def __init__(self, event_id: int, disabled: bool = False):
        super().__init__(timeout=None)
        s = event_stats(event_id)

        box = discord.ui.Container(accent_colour=discord.Colour(s["color"]))
        box.add_item(discord.ui.TextDisplay(f"## ⚔️ {s['title']}"))
        box.add_item(discord.ui.TextDisplay(s["when"]))
        box.add_item(discord.ui.Separator())

        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(s["yes_line"]),
                accessory=make_button(
                    event_id, "yes", "Tham gia", discord.ButtonStyle.success, "✅", disabled
                ),
            )
        )
        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(s["late_line"]),
                accessory=make_button(
                    event_id, "late", "Đi trễ / Dự bị", discord.ButtonStyle.primary, "🕒", disabled
                ),
            )
        )
        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay("-# Không đi được thì bấm **Báo vắng** để quản lý nắm quân số nhé."),
                accessory=make_button(
                    event_id, "no", "Báo vắng", discord.ButtonStyle.danger, "❌", disabled
                ),
            )
        )
        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay("-# Có 🧶 Nhất Tuyến Khiên? Chọn tên người đi cùng để được xếp chung đội."),
                accessory=make_button(
                    event_id, "ntk_ui", "Nhất Tuyến Khiên", discord.ButtonStyle.secondary, "🧶", disabled
                ),
            )
        )
        box.add_item(discord.ui.Separator())

        # Chọn vai trò PVP / PVE (đẩy trụ)
        box.add_item(discord.ui.TextDisplay(s["mode_line"]))
        mode_row = discord.ui.ActionRow()
        mode_row.add_item(make_button(event_id, "pvp", "PVP", discord.ButtonStyle.danger, "⚔️", disabled))
        mode_row.add_item(make_button(event_id, "pve", "PVE (Đẩy trụ)", discord.ButtonStyle.success, "🏯", disabled))
        box.add_item(mode_row)
        box.add_item(discord.ui.Separator())

        # Hàng nút công cụ
        row = discord.ui.ActionRow()
        row.add_item(make_button(event_id, "baodanh_ui", "Báo danh", discord.ButtonStyle.secondary, "🪪"))
        row.add_item(make_button(event_id, "list", "Danh sách quân số", discord.ButtonStyle.primary, "📋"))
        row.add_item(make_button(event_id, "ping", "Tag nhắc nhở", discord.ButtonStyle.secondary, "🔔"))
        box.add_item(row)

        box.add_item(
            discord.ui.TextDisplay(
                f"-# 🆔 Sự kiện #{event_id} · Nghịch Thủy Hàn Bang Chiến · Đổi ý thì bấm Tham gia ⇄ Báo vắng"
            )
        )
        self.add_item(box)


async def refresh_message(ev, closed: bool = False):
    try:
        channel = bot.get_channel(ev["channel_id"]) or await bot.fetch_channel(ev["channel_id"])
        msg = channel.get_partial_message(ev["message_id"])
        await msg.edit(view=EventLayout(ev["id"], disabled=closed))
    except discord.HTTPException:
        pass


@tasks.loop(seconds=60)
async def event_ticker():
    ts = int(time.time())
    rows = db.execute(
        "SELECT * FROM events WHERE closed = 0 AND message_id IS NOT NULL"
    ).fetchall()
    for ev in rows:
        start = ev["start_ts"]
        end = start + ev["duration"] * 60

        if ts >= end:
            db.execute("UPDATE events SET closed = 1, started = 1 WHERE id = ?", (ev["id"],))
            db.commit()
            await refresh_message(ev, closed=True)
        elif ts >= start and not ev["started"]:
            db.execute("UPDATE events SET started = 1 WHERE id = ?", (ev["id"],))
            db.commit()
            await refresh_message(ev)
        elif 0 < (start - ts) <= 1800 and not ev["reminded"]:
            db.execute("UPDATE events SET reminded = 1 WHERE id = ?", (ev["id"],))
            db.commit()
            await refresh_message(ev)

    now_vn = datetime.now(VN)
    iso_year, iso_week, iso_weekday = now_vn.isocalendar()
    week_key = f"{iso_year}-W{iso_week:02d}"
    cur_hm = now_vn.strftime("%H:%M")

    sun_target = get_setting("dm_hour_sun", "21:00")
    if iso_weekday == 7 and cur_hm >= sun_target:
        if get_setting("last_sun_dm_week", "") != week_key:
            ok, _ = await send_sunday_dm_prompt()
            if ok:
                await send_backup_to_admin()
                set_setting("last_sun_dm_week", week_key)

    # Mỗi ngày (từ 05:00) tự quét & sửa role môn phái cho mọi người đã báo danh
    today = now_vn.strftime("%Y-%m-%d")
    if sect_roles_enabled() and cur_hm >= "05:00" and get_setting("last_sect_sync_day", "") != today:
        set_setting("last_sect_sync_day", today)
        await sync_all_sect_roles(get_main_guild())

    # Bot tắt tối Chủ Nhật -> sang Thứ 2 tự gửi bù DM xin file (chỉ 1 lần)
    if iso_weekday == 1:
        prev_year, prev_week, _ = (now_vn - timedelta(days=1)).isocalendar()
        prev_key = f"{prev_year}-W{prev_week:02d}"
        if get_setting("last_sun_dm_week", "") != prev_key:
            ok, _ = await send_sunday_dm_prompt()
            if ok:
                await send_backup_to_admin()
                set_setting("last_sun_dm_week", prev_key)

    mon_target = get_setting("report_hour_mon", "08:00")
    if iso_weekday == 1 and cur_hm >= mon_target:
        if get_setting("last_mon_report_week", "") != week_key:
            ok, _ = await send_monday_weekly_report()
            if ok:
                set_setting("last_mon_report_week", week_key)


@bot.tree.command(
    name="sukien",
    description="(Admin) Tạo bảng điểm danh Bang Chiến (Mặc định tự chọn 20:00 Thứ 7 tới)",
)
@app_commands.describe(
    ten="Tên sự kiện (Bỏ trống = Tự đặt 'Bang Chiến Thứ 7 (dd/mm)')",
    ngay="Ngày diễn ra: dd/mm/yyyy hoặc dd/mm (Bỏ trống = Tự lấy Thứ 7 gần nhất)",
    gio="Giờ bắt đầu theo giờ VN (Mặc định: 20:00)",
    si_so="Số slot chính thức tối đa (Mặc định: 60)",
    thoi_luong="Thời lượng tính bằng phút (Mặc định: 60)",
    sao_chep_tu="Sao chép danh sách đã báo danh (Tham gia/Dự bị/Vắng/PVP/PVE) từ bảng cũ",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def sukien(
    interaction: discord.Interaction,
    ten: str = None,
    ngay: str = None,
    gio: str = "20:00",
    si_so: app_commands.Range[int, 1, 500] = 60,
    thoi_luong: app_commands.Range[int, 1, 600] = 60,
    sao_chep_tu: int = None,
):
    src_rsvps = []
    if sao_chep_tu is not None:
        src_ev = db.execute("SELECT id FROM events WHERE id = ?", (sao_chep_tu,)).fetchone()
        if not src_ev:
            await interaction.response.send_message(
                "❌ Không tìm thấy sự kiện nguồn để sao chép.", ephemeral=True
            )
            return
        src_rsvps = db.execute(
            "SELECT discord_id, status, note, updated_at, mode FROM rsvp WHERE event_id = ?",
            (sao_chep_tu,),
        ).fetchall()

    default_sat = next_saturday_20h()
    try:
        if ngay:
            try:
                d = datetime.strptime(ngay.strip(), "%d/%m/%Y")
            except ValueError:
                d = datetime.strptime(ngay.strip(), "%d/%m").replace(year=datetime.now(VN).year)
        else:
            d = default_sat

        t = datetime.strptime(gio.strip(), "%H:%M")
        start = d.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0, tzinfo=VN)
    except ValueError:
        await interaction.response.send_message(
            "❌ Sai định dạng thời gian! Ví dụ ngày: `31/10/2026` hoặc `31/10`, giờ: `20:00`.",
            ephemeral=True,
        )
        return

    if not ten:
        ten = f"Bang Chiến Thứ 7 ({start.strftime('%d/%m')})"

    cur = db.execute(
        "INSERT INTO events (title, start_ts, duration, capacity) VALUES (?, ?, ?, ?)",
        (ten, int(start.timestamp()), thoi_luong, si_so),
    )
    eid = cur.lastrowid
    for r in src_rsvps:
        db.execute(
            "INSERT INTO rsvp (event_id, discord_id, status, note, updated_at, mode) VALUES (?, ?, ?, ?, ?, ?)",
            (eid, r["discord_id"], r["status"], r["note"], r["updated_at"], r["mode"]),
        )
    db.commit()

    await interaction.response.send_message(view=EventLayout(eid))
    msg = await interaction.original_response()
    db.execute(
        "UPDATE events SET channel_id = ?, message_id = ? WHERE id = ?",
        (msg.channel.id, msg.id, eid),
    )
    db.commit()
    bot.add_view(EventLayout(eid), message_id=msg.id)


def _event_autocomplete_choices(current: str) -> list[app_commands.Choice[int]]:
    rows = db.execute(
        """
        SELECT e.id, e.title, e.start_ts, e.closed, COUNT(r.discord_id) AS cnt
        FROM events e
        LEFT JOIN rsvp r ON r.event_id = e.id
        GROUP BY e.id, e.title, e.start_ts, e.closed
        ORDER BY e.start_ts DESC, e.id DESC
        LIMIT 25
        """
    ).fetchall()
    out = []
    for r in rows:
        d = datetime.fromtimestamp(r["start_ts"], VN).strftime("%d/%m")
        flag = "🔒" if r["closed"] else "🟢"
        label = f"{flag} #{r['id']} · {r['title']} · {d} ({r['cnt']} lượt)"
        if current and current.lower() not in label.lower():
            continue
        out.append(app_commands.Choice(name=label[:100], value=r["id"]))
    return out


@sukien.autocomplete("sao_chep_tu")
async def sukien_copy_autocomplete(interaction: discord.Interaction, current: str):
    return _event_autocomplete_choices(current)


@bot.tree.command(
    name="danglai_sukien",
    description="(Admin) Đăng lại bảng Bang Chiến thành tin nhắn mới nhưng vẫn giữ nguyên người đã báo danh",
)
@app_commands.describe(
    su_kien="Chọn bảng sự kiện cần đăng lại (Bỏ trống = bảng mới nhất đang mở)",
    xoa_bang_cu="Tự động xóa tin nhắn bảng cũ sau khi đăng bảng mới (Mặc định: Có)",
    ten="Đổi tên sự kiện (Bỏ trống = giữ nguyên)",
    ngay="Đổi ngày: dd/mm/yyyy hoặc dd/mm (Bỏ trống = giữ nguyên)",
    gio="Đổi giờ bắt đầu HH:MM (Bỏ trống = giữ nguyên)",
    si_so="Đổi số slot chính thức (Bỏ trống = giữ nguyên)",
    thoi_luong="Đổi thời lượng phút (Bỏ trống = giữ nguyên)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def danglai_sukien(
    interaction: discord.Interaction,
    su_kien: int = None,
    xoa_bang_cu: bool = True,
    ten: str = None,
    ngay: str = None,
    gio: str = None,
    si_so: app_commands.Range[int, 1, 500] = None,
    thoi_luong: app_commands.Range[int, 1, 600] = None,
):
    if su_kien is None:
        ev = db.execute(
            "SELECT * FROM events ORDER BY closed ASC, start_ts DESC, id DESC LIMIT 1"
        ).fetchone()
    else:
        ev = db.execute("SELECT * FROM events WHERE id = ?", (su_kien,)).fetchone()
    if not ev:
        await interaction.response.send_message("❌ Không tìm thấy sự kiện để đăng lại.", ephemeral=True)
        return

    old_dt = datetime.fromtimestamp(ev["start_ts"], VN)
    try:
        if ngay:
            try:
                d = datetime.strptime(ngay.strip(), "%d/%m/%Y").date()
            except ValueError:
                d = datetime.strptime(ngay.strip(), "%d/%m").replace(year=old_dt.year).date()
        else:
            d = old_dt.date()
        t = datetime.strptime(gio.strip(), "%H:%M").time() if gio else old_dt.time()
        new_start_ts = int(datetime.combine(d, t, tzinfo=VN).timestamp())
    except ValueError:
        await interaction.response.send_message(
            "❌ Sai định dạng thời gian! Ví dụ ngày: `05/12/2026` hoặc `05/12`, giờ: `20:00`.",
            ephemeral=True,
        )
        return

    eid = ev["id"]
    new_title = ten.strip() if ten else ev["title"]
    new_duration = thoi_luong if thoi_luong is not None else ev["duration"]
    new_capacity = si_so if si_so is not None else ev["capacity"]

    db.execute(
        "UPDATE events SET title = ?, start_ts = ?, duration = ?, capacity = ? WHERE id = ?",
        (new_title, new_start_ts, new_duration, new_capacity, eid),
    )
    db.commit()

    old_channel_id = ev["channel_id"]
    old_message_id = ev["message_id"]
    disabled = bool(ev["closed"])

    await interaction.response.send_message(view=EventLayout(eid, disabled=disabled))
    msg = await interaction.original_response()
    db.execute(
        "UPDATE events SET channel_id = ?, message_id = ? WHERE id = ?",
        (msg.channel.id, msg.id, eid),
    )
    db.commit()
    bot.add_view(EventLayout(eid, disabled=disabled), message_id=msg.id)

    if xoa_bang_cu and old_channel_id and old_message_id and old_message_id != msg.id:
        try:
            old_ch = bot.get_channel(old_channel_id) or await bot.fetch_channel(old_channel_id)
            await old_ch.get_partial_message(old_message_id).delete()
        except (discord.HTTPException, AttributeError):
            pass


@danglai_sukien.autocomplete("su_kien")
async def danglai_sukien_autocomplete(interaction: discord.Interaction, current: str):
    return _event_autocomplete_choices(current)


@bot.tree.command(name="huysukien", description="(Admin) Hủy và xóa một bảng sự kiện Bang Chiến")
@app_commands.describe(id="Nhập mã ID sự kiện (hiển thị ở dòng cuối bảng sự kiện)")
@app_commands.default_permissions(manage_guild=True)
async def huysukien(interaction: discord.Interaction, id: int):
    ev = db.execute("SELECT * FROM events WHERE id = ?", (id,)).fetchone()
    if not ev:
        await interaction.response.send_message("❌ Không tìm thấy sự kiện với mã ID này.", ephemeral=True)
        return
    db.execute("DELETE FROM rsvp WHERE event_id = ?", (id,))
    db.execute("DELETE FROM events WHERE id = ?", (id,))
    db.commit()
    try:
        channel = bot.get_channel(ev["channel_id"]) or await bot.fetch_channel(ev["channel_id"])
        await channel.get_partial_message(ev["message_id"]).delete()
    except (discord.HTTPException, AttributeError):
        pass
    await interaction.response.send_message(
        f"🗑️ Đã hủy và xóa sự kiện **#{id} ({ev['title']})**.", ephemeral=True
    )


@bot.tree.command(
    name="xu_ly_roi_bang",
    description="(Admin) Xem & hạ quyền người đã rời bang (gỡ role bang, cấp role Kẻ lạ mặt)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def xu_ly_roi_bang(interaction: discord.Interaction):
    if not effective_pending():
        await interaction.response.send_message(
            "✅ Không có ai đang chờ hạ quyền. Lệnh này dùng sau khi `/nhap` phát hiện người rời bang.",
            ephemeral=True,
        )
        return
    await interaction.response.send_message(view=DemoteLayout(), ephemeral=True)


# =====================================================
#   QUAY THẺ THÁNG SAU BANG CHIẾN (kết quả công khai, không sửa được)
# =====================================================
DRAW_CATEGORIES = [
    ("buff", "Buff", "✨"),
    ("dps", "DPS", "⚔️"),
    ("tank", "Tank", "🛡️"),
    ("vat_tu", "Nhặt vật tư", "📦"),
    ("pha_tru", "Phá trụ", "🏯"),
]
TOP_N = 5


def parse_names(text: str) -> list:
    """Tách tên theo dòng / dấu phẩy, bỏ số thứ tự đầu dòng (vd '1. Tên'), bỏ tên trùng."""
    out, seen = [], set()
    for part in re.split(r"[\n,;]+", text or ""):
        name = re.sub(r"^\s*\d{1,2}\s*[\.\)\-:]\s+", "", part)
        name = " ".join(name.split())
        if name and fold(name) not in seen:
            seen.add(fold(name))
            out.append(name)
    return out


def match_member(name: str):
    """Khớp tên với danh sách bang (không phân biệt dấu / hoa thường / khoảng trắng)."""
    rows = db.execute("SELECT ign, discord_id FROM members").fetchall()
    exact = [r for r in rows if r["ign"].lower() == name.lower()]
    if len(exact) == 1:
        return exact[0]
    key = fold(name).replace(" ", "")
    hits = [r for r in rows if fold(r["ign"]).replace(" ", "") == key]
    return hits[0] if len(hits) == 1 else None


def resolve_categories(cat_names: dict):
    """Trả về (kết quả theo hạng mục, danh sách người tham gia quay đã gộp trùng, có vượt 5 tên không)."""
    resolved, people, over = {}, {}, False
    for key, _label, _icon in DRAW_CATEGORIES:
        names = cat_names.get(key, [])
        if len(names) > TOP_N:
            over = True
        resolved[key] = []
        for n in names[:TOP_N]:
            m = match_member(n)
            display = m["ign"] if m else n
            did = m["discord_id"] if m else None
            resolved[key].append({"name": display, "matched": bool(m), "discord_id": did})
            pk = ("m:" if m else "r:") + fold(display).replace(" ", "")
            p = people.setdefault(
                pk, {"name": display, "discord_id": did, "matched": bool(m), "cats": []}
            )
            if key not in p["cats"]:
                p["cats"].append(key)
    return resolved, list(people.values()), over


def rsvp_pool(event_id: int) -> list:
    """Nếu chưa có dữ liệu top: lấy những người đã bấm Tham gia (mỗi người 1 nhân vật lực chiến cao nhất)."""
    rows = db.execute(
        """
        SELECT m.ign, m.discord_id FROM rsvp r
        JOIN (
            SELECT m1.discord_id, m1.ign
            FROM members m1
            WHERE m1.discord_id IS NOT NULL
              AND m1.ign = (
                SELECT m2.ign FROM members m2
                WHERE m2.discord_id = m1.discord_id
                ORDER BY m2.power DESC, m2.ign ASC
                LIMIT 1
              )
        ) m ON m.discord_id = r.discord_id
        WHERE r.event_id = ? AND r.status = 'yes'
        ORDER BY m.ign
        """,
        (event_id,),
    ).fetchall()
    return [
        {"name": r["ign"], "discord_id": r["discord_id"], "matched": True, "cats": ["rsvp"]}
        for r in rows
    ]


def save_draw(event, user_id: int, resolved: dict, pool: list, winners: list) -> int:
    cats = {k: [x["name"] for x in v] for k, v in resolved.items() if v}
    cur = db.execute(
        """
        INSERT INTO lottery_draws
            (event_id, event_title, drawn_at, drawn_by, num_cards, categories, pool, winners)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event["id"] if event else None,
            event["title"] if event else "",
            int(time.time()),
            user_id,
            len(winners),
            json.dumps(cats, ensure_ascii=False),
            json.dumps(pool, ensure_ascii=False),
            json.dumps(winners, ensure_ascii=False),
        ),
    )
    db.commit()
    return cur.lastrowid


RULES_NOTE = (
    "-# 📜 Thể lệ: sau mỗi trận **thắng** bang chiến, quay ngẫu nhiên trong những người nằm trong "
    "top 5 Buff, DPS, Tank, Nhặt vật tư và Phá trụ. Kết quả được công khai, lưu lại cùng danh sách "
    "người tham gia quay và **không thể chỉnh sửa**."
)


def build_draw_layout(row) -> discord.ui.LayoutView:
    cats = json.loads(row["categories"])
    pool = json.loads(row["pool"])
    winners = json.loads(row["winners"])

    box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
    box.add_item(discord.ui.TextDisplay("## 🎁 Kết Quả Quay Thẻ Tháng"))
    head = []
    if row["event_title"]:
        head.append(f"📌 **{row['event_title']}**")
    head.append(f"🕒 <t:{row['drawn_at']}:F>")
    head.append(f"🎫 Lượt quay **#{row['id']}** · **{row['num_cards']}** thẻ trong **{len(pool)}** người tham gia quay")
    box.add_item(discord.ui.TextDisplay("\n".join(head)))
    box.add_item(discord.ui.Separator())

    win_lines = []
    for w in winners:
        if w.get("discord_id"):
            win_lines.append(f"🏆 <@{w['discord_id']}> · **{w['name']}**")
        else:
            win_lines.append(f"🏆 **{w['name']}** *(chưa liên kết Discord)*")
    box.add_item(discord.ui.TextDisplay("### 🎉 Trúng Thẻ Tháng\n" + "\n".join(win_lines)))
    box.add_item(discord.ui.Separator())

    winset = {w["name"] for w in winners}
    lines = []
    for key, label, icon in DRAW_CATEGORIES:
        names = cats.get(key, [])
        if names:
            lines.append(f"{icon} **{label}:** " + ", ".join(f"**{n}**" if n in winset else n for n in names))
    if not lines:  # quay theo danh sách người đã bấm Tham gia
        lines.append("👥 **Người đã bấm Tham gia:** " + ", ".join(f"**{p['name']}**" if p["name"] in winset else p["name"] for p in pool))
    box.add_item(discord.ui.TextDisplay("### 📋 Danh Sách Tham Gia Quay\n" + "\n".join(lines)))
    box.add_item(discord.ui.TextDisplay(RULES_NOTE + "\n-# 🔒 Kết quả không thể chỉnh sửa."))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


def rolling_layout(name: str, total: int) -> discord.ui.LayoutView:
    return simple_layout(
        f"## 🎰 Đang Quay Thẻ Tháng...\n# 🎲 {name}\n-# Đang chọn ngẫu nhiên trong {total} người...",
        0xF1C40F,
        timeout=None,
    )


class DrawPreviewLayout(discord.ui.LayoutView):
    """Bước xem trước (chỉ admin thấy): kiểm tra tên rồi mới bấm Quay."""

    def __init__(self, event, so_the, channel_id, resolved, pool, over, source="top"):
        super().__init__(timeout=900)
        self.event, self.so_the, self.channel_id = event, so_the, channel_id
        self.resolved, self.pool, self.source = resolved, pool, source
        self.busy = False

        box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
        box.add_item(discord.ui.TextDisplay("## 🎲 Xem Trước Danh Sách Quay Thẻ Tháng"))
        box.add_item(
            discord.ui.TextDisplay(
                f"📌 **{event['title']}**" if event else "📌 *Không gắn với sự kiện nào*"
            )
        )
        box.add_item(discord.ui.Separator())

        lines = []
        if source == "rsvp":
            lines.append(
                "👥 **Nguồn:** những người đã bấm **Tham gia** (chưa nhập dữ liệu top)\n"
                + (", ".join(p["name"] for p in pool[:60]) or "*(trống)*")
            )
        else:
            for key, label, icon in DRAW_CATEGORIES:
                items = resolved.get(key, [])
                shown = ", ".join(f"{'✅' if x['matched'] else '⚠️'} {x['name']}" for x in items)
                lines.append(f"{icon} **{label}:** {shown or '*(trống)*'}")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        box.add_item(discord.ui.Separator())

        k = min(so_the, len(pool))
        notes = [f"👥 **{len(pool)} người** tham gia quay (đã gộp người trùng) · 🎁 Quay **{k}** thẻ"]
        if source == "top" and any(not x["matched"] for v in resolved.values() for x in v):
            notes.append("⚠️ = tên không có trong danh sách bang, vẫn được tính vào vòng quay. Kiểm tra chính tả nếu bạn nghĩ tên đã có.")
        if over:
            notes.append(f"ℹ️ Mỗi hạng mục chỉ lấy {TOP_N} tên đầu tiên.")
        if so_the > len(pool):
            notes.append(f"ℹ️ Số thẻ ({so_the}) nhiều hơn số người, bot sẽ chỉ quay {k} thẻ.")
        notes.append("-# 🔒 Quay xong **không thể chỉnh sửa hay quay lại**. Hãy kiểm tra kỹ rồi mới bấm.")
        box.add_item(discord.ui.TextDisplay("\n".join(notes)))

        btn_go = discord.ui.Button(
            label="Quay ngay", emoji="🎲", style=discord.ButtonStyle.success, disabled=(len(pool) == 0)
        )
        btn_go.callback = self.on_go
        btn_cancel = discord.ui.Button(label="Hủy", style=discord.ButtonStyle.secondary)
        btn_cancel.callback = self.on_cancel
        row = discord.ui.ActionRow()
        row.add_item(btn_go)
        row.add_item(btn_cancel)
        box.add_item(row)
        self.add_item(box)

    async def on_cancel(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=simple_layout("Đã hủy, chưa quay thưởng."))

    async def on_go(self, interaction: discord.Interaction):
        guild = resolve_guild(interaction)
        if not guild or not await is_guild_admin(guild, interaction.user.id):
            await interaction.response.send_message("🔒 Chỉ Quản trị viên mới được quay thưởng.", ephemeral=True)
            return
        if self.busy:
            await interaction.response.send_message("⏳ Đang quay rồi, vui lòng chờ.", ephemeral=True)
            return
        self.busy = True
        await interaction.response.edit_message(
            view=simple_layout("🎰 Đang quay... kết quả sẽ hiện ở kênh chat.", 0xF1C40F)
        )

        rng = secrets.SystemRandom()  # ngẫu nhiên an toàn của hệ điều hành
        winners = rng.sample(self.pool, min(self.so_the, len(self.pool)))
        try:
            draw_id = save_draw(self.event, interaction.user.id, self.resolved, self.pool, winners)
        except DBIntegrityError:
            await interaction.edit_original_response(
                view=simple_layout("⚠️ Bang chiến này đã quay thưởng rồi. Xem lại bằng `/lich_su_quay`.", 0xE67E22)
            )
            return
        row = db.execute("SELECT * FROM lottery_draws WHERE id = ?", (draw_id,)).fetchone()
        final = build_draw_layout(row)
        names = [p["name"] for p in self.pool]

        try:
            channel = bot.get_channel(self.channel_id) or await bot.fetch_channel(self.channel_id)
            msg = await channel.send(view=rolling_layout(rng.choice(names), len(names)))
            for _ in range(4):
                await asyncio.sleep(1.2)
                await msg.edit(view=rolling_layout(rng.choice(names), len(names)))
            await asyncio.sleep(1.2)
            await msg.edit(view=final)
            await interaction.edit_original_response(
                view=simple_layout(f"✅ Đã quay xong lượt **#{draw_id}** và công bố ở <#{self.channel_id}>.", 0x2ECC71)
            )
        except (discord.HTTPException, AttributeError):
            # Không đăng được lên kênh: kết quả đã lưu, cho admin xem tại đây
            await interaction.edit_original_response(view=final)


class DrawDataModal(discord.ui.Modal):
    def __init__(self, event, so_the, channel_id):
        super().__init__(title="Dữ liệu sau bang chiến")
        self.event, self.so_the, self.channel_id = event, so_the, channel_id
        self.text_inputs = {}
        for key, label, _icon in DRAW_CATEGORIES:
            ti = discord.ui.TextInput(
                label=f"Top 5 {label}",
                style=discord.TextStyle.paragraph,
                required=False,
                max_length=500,
                placeholder="Mỗi dòng một tên nhân vật (tối đa 5)",
            )
            self.text_inputs[key] = ti
            self.add_item(ti)

    async def on_submit(self, interaction: discord.Interaction):
        cat_names = {k: parse_names(ti.value) for k, ti in self.text_inputs.items()}
        if any(cat_names.values()):
            resolved, pool, over = resolve_categories(cat_names)
            source = "top"
        elif self.event:
            # Chưa có dữ liệu top: dùng danh sách người đã bấm Tham gia
            resolved, over, source = {}, False, "rsvp"
            pool = rsvp_pool(self.event["id"])
            if not pool:
                await interaction.response.send_message(
                    "⚠️ Bạn chưa nhập dữ liệu top và cũng chưa có ai bấm Tham gia sự kiện này.",
                    ephemeral=True,
                )
                return
        else:
            await interaction.response.send_message("⚠️ Bạn chưa nhập tên nào.", ephemeral=True)
            return
        await interaction.response.send_message(
            view=DrawPreviewLayout(self.event, self.so_the, self.channel_id, resolved, pool, over, source),
            ephemeral=True,
        )


@bot.tree.command(
    name="quay_thuong",
    description="(Admin) Quay thẻ tháng sau bang chiến: nhập top 5 từng hạng mục rồi quay ngẫu nhiên",
)
@app_commands.describe(
    su_kien="Bang chiến vừa diễn ra (bỏ trống = bang chiến gần nhất)",
    so_the="Số thẻ tháng cần quay (mặc định 1)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def quay_thuong(
    interaction: discord.Interaction,
    su_kien: int = None,
    so_the: app_commands.Range[int, 1, 25] = 1,
):
    if su_kien is None:
        ev = db.execute(
            "SELECT * FROM events WHERE start_ts <= ? ORDER BY start_ts DESC LIMIT 1", (int(time.time()),)
        ).fetchone() or db.execute("SELECT * FROM events ORDER BY start_ts DESC LIMIT 1").fetchone()
    else:
        ev = db.execute("SELECT * FROM events WHERE id = ?", (su_kien,)).fetchone()
        if not ev:
            await interaction.response.send_message("❌ Không tìm thấy sự kiện này.", ephemeral=True)
            return
    if ev and db.execute("SELECT 1 FROM lottery_draws WHERE event_id = ?", (ev["id"],)).fetchone():
        await interaction.response.send_message(
            f"⚠️ **{ev['title']}** đã quay thưởng rồi (kết quả không thể sửa). Xem lại bằng `/lich_su_quay`.",
            ephemeral=True,
        )
        return
    await interaction.response.send_modal(DrawDataModal(ev, so_the, interaction.channel_id))


@quay_thuong.autocomplete("su_kien")
async def quay_thuong_event_autocomplete(interaction: discord.Interaction, current: str):
    rows = db.execute("SELECT id, title, start_ts FROM events ORDER BY start_ts DESC LIMIT 25").fetchall()
    out = []
    for r in rows:
        d = datetime.fromtimestamp(r["start_ts"], VN).strftime("%d/%m")
        label = f"#{r['id']} · {r['title']} · {d}"
        if current and current.lower() not in label.lower():
            continue
        out.append(app_commands.Choice(name=label[:100], value=r["id"]))
    return out


@bot.tree.command(name="lich_su_quay", description="Xem lịch sử các lượt quay thẻ tháng (kết quả không thể chỉnh sửa)")
@app_commands.describe(luot="Số lượt quay muốn xem chi tiết (bỏ trống để xem danh sách)")
async def lich_su_quay(interaction: discord.Interaction, luot: int = None):
    if luot is not None:
        row = db.execute("SELECT * FROM lottery_draws WHERE id = ?", (luot,)).fetchone()
        if not row:
            await interaction.response.send_message("❌ Không có lượt quay này.", ephemeral=True)
            return
        await interaction.response.send_message(view=build_draw_layout(row), ephemeral=True)
        return

    rows = db.execute("SELECT * FROM lottery_draws ORDER BY id DESC LIMIT 10").fetchall()
    if not rows:
        await interaction.response.send_message("Chưa có lượt quay nào.", ephemeral=True)
        return
    lines = []
    for r in rows:
        names = ", ".join(w["name"] for w in json.loads(r["winners"]))
        lines.append(f"**#{r['id']}** · <t:{r['drawn_at']}:d> · {r['event_title'] or 'Bang chiến'} · 🏆 {names}")
    view = simple_layout(
        "## 🎁 Lịch Sử Quay Thẻ Tháng\n" + "\n".join(lines) + "\n-# Gõ `/lich_su_quay luot:<số>` để xem danh sách tham gia quay của từng lượt.",
        0xF1C40F,
        timeout=180,
    )
    await interaction.response.send_message(view=view, ephemeral=True)


# =====================================================
#   THÔNG BÁO BẢO TRÌ + THANH TIẾN ĐỘ TỰ CẬP NHẬT
# =====================================================
MAINT_SEGMENTS = 12


def maint_state(row, now_ts=None):
    """Trả về (trạng thái, phần trăm). Trạng thái: upcoming / running / done / cancelled."""
    now_ts = now_ts if now_ts is not None else int(time.time())
    if row["cancelled"]:
        return "cancelled", 0
    if row["done"] or now_ts >= row["end_ts"]:
        return "done", 100
    if now_ts < row["start_ts"]:
        return "upcoming", 0
    total = max(1, row["end_ts"] - row["start_ts"])
    pct = int((now_ts - row["start_ts"]) / total * 100)
    return "running", max(0, min(99, pct))


def fmt_minutes(m: int) -> str:
    h, mm = divmod(int(m), 60)
    if h and mm:
        return f"{h} giờ {mm} phút"
    return f"{h} giờ" if h else f"{mm} phút"


def parse_start_time(text: str):
    """Bỏ trống = ngay bây giờ. Nhận 'HH:MM', 'dd/mm HH:MM' hoặc 'dd/mm/yyyy HH:MM' (giờ VN)."""
    text = (text or "").strip()
    now = datetime.now(VN)
    if not text:
        return int(now.timestamp())
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m %H:%M"):
        try:
            d = datetime.strptime(text, fmt)
            if fmt == "%d/%m %H:%M":
                d = d.replace(year=now.year)
            return int(d.replace(tzinfo=VN).timestamp())
        except ValueError:
            pass
    try:
        t = datetime.strptime(text, "%H:%M")
        d = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        if d < now - timedelta(minutes=5):
            d += timedelta(days=1)  # giờ đã qua thì hiểu là ngày mai
        return int(d.timestamp())
    except ValueError:
        return None


def get_maintenance(mid: int):
    return db.execute("SELECT * FROM maintenance WHERE id = ?", (mid,)).fetchone()


def get_active_maintenance():
    """Đợt bảo trì đang chờ hoặc đang chạy (chưa hoàn tất, chưa hủy)."""
    for row in db.execute("SELECT * FROM maintenance WHERE cancelled = 0 AND done = 0 ORDER BY id DESC"):
        if maint_state(row)[0] in ("upcoming", "running"):
            return row
    return None


def get_latest_maintenance():
    return db.execute("SELECT * FROM maintenance WHERE cancelled = 0 ORDER BY id DESC LIMIT 1").fetchone()


def apply_extend(mid: int, minutes: int, now_ts=None):
    now_ts = now_ts if now_ts is not None else int(time.time())
    row = get_maintenance(mid)
    # Đang chạy: cộng thêm vào giờ dự kiến. Đã xong rồi mà cần làm tiếp: mở lại từ bây giờ.
    base = row["end_ts"] if (not row["done"] and now_ts < row["end_ts"]) else now_ts
    db.execute(
        "UPDATE maintenance SET end_ts = ?, done = 0, extended = extended + 1, last_render = '' WHERE id = ?",
        (base + minutes * 60, mid),
    )
    db.commit()


def finish_maintenance_now(mid: int, now_ts=None):
    now_ts = now_ts if now_ts is not None else int(time.time())
    row = get_maintenance(mid)
    db.execute(
        "UPDATE maintenance SET done = 1, end_ts = ?, last_render = '' WHERE id = ?",
        (max(row["start_ts"], min(row["end_ts"], now_ts)), mid),
    )
    db.commit()


def cancel_maintenance(mid: int):
    db.execute("UPDATE maintenance SET cancelled = 1, last_render = '' WHERE id = ?", (mid,))
    db.commit()


def maint_bar(state: str, pct: int) -> str:
    filled = round(pct / 100 * MAINT_SEGMENTS)
    color = {"running": "🟧", "done": "🟩"}.get(state, "⬛")
    return color * filled + "⬛" * (MAINT_SEGMENTS - filled)


def build_maintenance_layout(row) -> discord.ui.LayoutView:
    state, pct = maint_state(row)
    colors = {"upcoming": 0xF1C40F, "running": 0xE67E22, "done": 0x2ECC71, "cancelled": 0x95A5A6}
    start, end = row["start_ts"], row["end_ts"]

    box = discord.ui.Container(accent_colour=discord.Colour(colors[state]))
    head = "## 🛠️ THÔNG BÁO BẢO TRÌ"
    if row["tag_role_id"]:
        head = f"<@&{row['tag_role_id']}>\n" + head
    box.add_item(discord.ui.TextDisplay(head))

    body = f"### {row['title']}"
    if row["note"]:
        body += f"\n{row['note']}"
    box.add_item(discord.ui.TextDisplay(body))
    box.add_item(discord.ui.Separator())

    if state == "done":
        when = (
            f"🕒 **Bắt đầu:** <t:{start}:F>\n"
            f"🏁 **Hoàn tất lúc:** <t:{end}:F>\n"
            f"⏱️ **Tổng thời gian:** {fmt_minutes(max(1, round((end - start) / 60)))}"
        )
    else:
        when = (
            f"🕒 **Bắt đầu:** <t:{start}:F>\n"
            f"🏁 **Dự kiến xong:** <t:{end}:F>\n"
            f"⏱️ **Thời lượng dự kiến:** {fmt_minutes(max(1, round((end - start) / 60)))}"
        )
    box.add_item(discord.ui.TextDisplay(when))
    box.add_item(discord.ui.Separator())

    status = {
        "upcoming": f"⏳ **Sắp bảo trì** · bắt đầu <t:{start}:R>",
        "running": f"🔧 **Đang bảo trì** · dự kiến xong <t:{end}:R>",
        "done": "✅ **Bảo trì hoàn tất!** Cảm ơn mọi người đã kiên nhẫn chờ đợi.",
        "cancelled": "🚫 **Đợt bảo trì này đã được hủy.**",
    }[state]
    box.add_item(
        discord.ui.TextDisplay(
            f"📊 **Tiến độ bảo trì**\n{maint_bar(state, pct)}  **{pct}%**\n{status}"
        )
    )

    foot = []
    if row["extended"]:
        foot.append(f"⏱️ Đã gia hạn {row['extended']} lần")
    if state in ("upcoming", "running"):
        foot.append("Thanh tiến độ tự cập nhật mỗi phút")
    if foot:
        box.add_item(discord.ui.TextDisplay("-# " + " · ".join(foot)))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


async def refresh_maintenance_message(mid: int):
    row = get_maintenance(mid)
    if not row or not row["message_id"]:
        return
    try:
        channel = bot.get_channel(row["channel_id"]) or await bot.fetch_channel(row["channel_id"])
        await channel.get_partial_message(row["message_id"]).edit(view=build_maintenance_layout(row))
    except (discord.HTTPException, AttributeError):
        pass  # tin nhắn đã bị xóa hoặc bot mất quyền


@tasks.loop(seconds=60)
async def maintenance_ticker():
    """Mỗi phút: nếu phần trăm hoặc trạng thái đổi thì sửa lại tin nhắn; hết giờ thì chốt hoàn tất."""
    now_ts = int(time.time())
    rows = db.execute(
        "SELECT * FROM maintenance WHERE cancelled = 0 AND done = 0 AND message_id IS NOT NULL"
    ).fetchall()
    for row in rows:
        state, pct = maint_state(row, now_ts)
        if state == "done":
            db.execute("UPDATE maintenance SET done = 1, last_render = 'done' WHERE id = ?", (row["id"],))
            db.commit()
            await refresh_maintenance_message(row["id"])
            continue
        key = f"{state}:{pct}:{row['end_ts']}"
        if key != row["last_render"]:
            db.execute("UPDATE maintenance SET last_render = ? WHERE id = ?", (key, row["id"]))
            db.commit()
            await refresh_maintenance_message(row["id"])


@maintenance_ticker.before_loop
async def _maintenance_ticker_wait():
    await bot.wait_until_ready()


class MaintenancePanel(discord.ui.LayoutView):
    """Bảng điều khiển bảo trì (chỉ admin thấy): gia hạn, hoàn tất sớm, hủy."""

    def __init__(self, mid: int):
        super().__init__(timeout=900)
        self.mid = mid
        self.build()

    def build(self):
        self.clear_items()
        row = get_maintenance(self.mid)
        box = discord.ui.Container(accent_colour=discord.Colour(0xE67E22))
        box.add_item(discord.ui.TextDisplay("## 🛠️ Điều Khiển Bảo Trì"))
        if not row or row["cancelled"]:
            box.add_item(discord.ui.TextDisplay("Không có đợt bảo trì nào để điều khiển."))
            self.add_item(box)
            return

        state, pct = maint_state(row)
        label = {
            "upcoming": "⏳ Sắp bảo trì",
            "running": f"🔧 Đang bảo trì ({pct}%)",
            "done": "✅ Đã hoàn tất",
            "cancelled": "🚫 Đã hủy",
        }[state]
        box.add_item(
            discord.ui.TextDisplay(
                f"**{row['title']}**\n{label}\n🏁 Dự kiến xong: <t:{row['end_ts']}:t> (<t:{row['end_ts']}:R>)"
            )
        )

        def mk(label_, emoji, style, cb, disabled=False):
            b = discord.ui.Button(label=label_, emoji=emoji, style=style, disabled=disabled)
            b.callback = cb
            return b

        row1 = discord.ui.ActionRow()
        row1.add_item(mk("+15 phút", "⏱️", discord.ButtonStyle.primary, self.make_extend(15)))
        row1.add_item(mk("+30 phút", "⏱️", discord.ButtonStyle.primary, self.make_extend(30)))
        row1.add_item(mk("Hoàn tất ngay", "✅", discord.ButtonStyle.success, self.on_finish, disabled=(state != "running")))
        row1.add_item(mk("Hủy bảo trì", "🚫", discord.ButtonStyle.danger, self.on_cancel, disabled=(state == "done")))
        box.add_item(row1)
        box.add_item(
            discord.ui.TextDisplay("-# Thông báo công khai ở kênh chat sẽ tự cập nhật ngay sau khi bạn bấm.")
        )
        self.add_item(box)

    async def _check(self, interaction: discord.Interaction) -> bool:
        guild = resolve_guild(interaction)
        if guild and await is_guild_admin(guild, interaction.user.id):
            return True
        await interaction.response.send_message("🔒 Chỉ Quản trị viên mới điều khiển được bảo trì.", ephemeral=True)
        return False

    def make_extend(self, minutes: int):
        async def cb(interaction: discord.Interaction):
            if not await self._check(interaction):
                return
            apply_extend(self.mid, minutes)
            await refresh_maintenance_message(self.mid)
            self.build()
            await interaction.response.edit_message(view=self)

        return cb

    async def on_finish(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        finish_maintenance_now(self.mid)
        await refresh_maintenance_message(self.mid)
        self.build()
        await interaction.response.edit_message(view=self)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        cancel_maintenance(self.mid)
        await refresh_maintenance_message(self.mid)
        self.build()
        await interaction.response.edit_message(view=self)


@bot.tree.command(name="baotri", description="(Admin) Đăng thông báo bảo trì có thanh tiến độ tự cập nhật")
@app_commands.describe(
    ten="Tiêu đề, vd: Bảo trì máy chủ Nghịch Thủy Hàn",
    thoi_luong="Thời lượng dự kiến (phút)",
    bat_dau="Giờ bắt đầu: HH:MM hoặc dd/mm HH:MM (bỏ trống = ngay bây giờ)",
    noi_dung="Nội dung chi tiết, vd: cập nhật phiên bản, sửa lỗi (không bắt buộc)",
    tag="Role cần tag khi đăng thông báo (không bắt buộc)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def baotri(
    interaction: discord.Interaction,
    ten: str,
    thoi_luong: app_commands.Range[int, 1, 1440],
    bat_dau: str = "",
    noi_dung: str = "",
    tag: discord.Role = None,
):
    if get_active_maintenance():
        await interaction.response.send_message(
            "⚠️ Đang có một đợt bảo trì chưa kết thúc. Gõ `/baotri_quanly` để hoàn tất hoặc hủy nó trước.",
            ephemeral=True,
        )
        return
    start = parse_start_time(bat_dau)
    if start is None:
        await interaction.response.send_message(
            "❌ Giờ bắt đầu chưa đúng. Ví dụ: `21:30`, `28/10 21:30`, hoặc bỏ trống để bắt đầu ngay.",
            ephemeral=True,
        )
        return

    cur = db.execute(
        """
        INSERT INTO maintenance (title, note, start_ts, end_ts, tag_role_id, created_by)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ten.strip(), noi_dung.strip(), start, start + thoi_luong * 60, tag.id if tag else None, interaction.user.id),
    )
    db.commit()
    mid = cur.lastrowid

    await interaction.response.send_message(view=build_maintenance_layout(get_maintenance(mid)))
    msg = await interaction.original_response()
    db.execute(
        "UPDATE maintenance SET channel_id = ?, message_id = ? WHERE id = ?",
        (msg.channel.id, msg.id, mid),
    )
    db.commit()
    await interaction.followup.send(view=MaintenancePanel(mid), ephemeral=True)


@bot.tree.command(name="baotri_quanly", description="(Admin) Mở bảng điều khiển bảo trì: gia hạn, hoàn tất sớm, hủy")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def baotri_quanly(interaction: discord.Interaction):
    row = get_active_maintenance() or get_latest_maintenance()
    if not row:
        await interaction.response.send_message("Chưa có đợt bảo trì nào.", ephemeral=True)
        return
    await interaction.response.send_message(view=MaintenancePanel(row["id"]), ephemeral=True)


@bot.tree.command(
    name="tao_role_phai",
    description="(Admin) Tự tạo role cho mọi môn phái (gồm Huyền Cơ) và gắn role phái cho thành viên",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def tao_role_phai(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    created, existing, failed = await ensure_sect_roles(interaction.guild)
    res = await sync_all_sect_roles(interaction.guild)
    mapping = get_sect_role_map()
    lines = ["## 🎭 Role Môn Phái"]
    lines.append(" ".join(f"<@&{mapping[s]}>" for s in SECT_INFO if mapping.get(s)))
    if created:
        lines.append(f"🆕 **Tạo mới:** {', '.join(created)}")
    if existing:
        lines.append(f"♻️ **Dùng role có sẵn:** {', '.join(existing)}")
    if failed:
        lines.append(f"⚠️ **Không tạo được:** {', '.join(failed)} (Bot cần quyền *Manage Roles*)")
    lines.append(
        f"👥 **Đồng bộ thành viên:** đổi role `{res['ok']}` · đã đúng `{res['same']}` · "
        f"lỗi `{res['fail']}` · không còn trong server `{res['skip']}`"
    )
    if res["fail"]:
        lines.append("-# Lỗi gắn role: vào Server Settings → Roles, kéo role của Bot lên **trên** các role môn phái.")
    lines.append("-# Từ giờ bot tự đổi role khi thành viên đổi phái, báo danh, hoặc khi bạn nhập danh sách mới.")
    await interaction.followup.send(view=simple_layout("\n".join(lines), 0x9B59B6), ephemeral=True)


@bot.tree.command(name="doiphai", description="Đổi môn phái nhân vật của bạn (bot tự đổi role môn phái)")
@app_commands.describe(mon_phai="Môn phái mới", nhan_vat="Nhân vật cần đổi (bỏ trống = nhân vật chính của bạn)")
@app_commands.choices(mon_phai=[app_commands.Choice(name=f"{v[1]} {k}", value=k) for k, v in SECT_INFO.items()][:25])
@app_commands.guild_only()
async def doiphai(interaction: discord.Interaction, mon_phai: app_commands.Choice[str], nhan_vat: str = None):
    if nhan_vat:
        row = db.execute("SELECT * FROM members WHERE ign = ?", (" ".join(nhan_vat.split()),)).fetchone()
    else:
        row = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (interaction.user.id,)
        ).fetchone()
    if not row:
        await interaction.response.send_message(
            "❌ Không tìm thấy nhân vật. Bạn cần **báo danh** trước (`/baodanh`).", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)
    msg = await apply_sect_change(interaction, row["ign"], mon_phai.value)
    await interaction.followup.send(msg, ephemeral=True)


@doiphai.autocomplete("nhan_vat")
async def doiphai_autocomplete(interaction: discord.Interaction, current: str):
    if interaction.permissions.manage_guild:
        rows = db.execute("SELECT ign, clazz FROM members ORDER BY ign").fetchall()
    else:
        rows = db.execute(
            "SELECT ign, clazz FROM members WHERE discord_id = ? ORDER BY power DESC", (interaction.user.id,)
        ).fetchall()
    key = fold(current)
    return [
        app_commands.Choice(name=f"{r['ign']} · {r['clazz']}"[:100], value=r["ign"][:100])
        for r in rows
        if not key or key in fold(r["ign"])
    ][:25]


# =====================================================
#   NHẬT KÝ LỖI · XỬ LÝ LỖI CHUNG · SAO LƯU · HƯỚNG DẪN
# =====================================================
log = logging.getLogger("nthbot")
if not log.handlers:
    _fh = RotatingFileHandler("bot.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    log.addHandler(_fh)
    log.setLevel(logging.INFO)

BRAND_FOOTER = "-# ⚔️ Nghịch Thủy Hàn · Bang hội"


async def send_friendly_error(interaction: discord.Interaction, where: str, error: Exception):
    """Ghi lỗi vào bot.log và báo cho người bấm một thông báo dễ hiểu (thay vì 'didn't respond')."""
    log.error("Lỗi ở %s (user %s): %r", where, getattr(interaction.user, "id", "?"), error, exc_info=error)
    view = simple_layout(
        "## ⚠️ Có lỗi nhỏ xảy ra\n"
        "Bot chưa xử lý được thao tác này. Bạn thử lại sau ít phút nhé.\n"
        "-# Nếu lỗi lặp lại, báo Quản trị viên kèm thời điểm bấm (lỗi đã được ghi vào nhật ký bot).",
        0xE67E22,
        timeout=60,
    )
    try:
        if interaction.response.is_done():
            await interaction.followup.send(view=view, ephemeral=True)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.tree.error
async def _on_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "🔒 Lệnh này chỉ dành cho Quản trị viên."
    elif isinstance(error, app_commands.NoPrivateMessage):
        msg = "ℹ️ Lệnh này chỉ dùng được trong server, không dùng trong tin nhắn riêng."
    elif isinstance(error, app_commands.CommandOnCooldown):
        msg = f"⏳ Bạn thao tác hơi nhanh, thử lại sau {error.retry_after:.0f} giây nhé."
    else:
        await send_friendly_error(interaction, f"/{getattr(interaction.command, 'name', '?')}", getattr(error, "original", error))
        return
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except discord.HTTPException:
        pass


async def _view_on_error(self, interaction: discord.Interaction, error: Exception, item):
    await send_friendly_error(interaction, f"{type(self).__name__}/{getattr(item, 'custom_id', '?')}", error)


async def _modal_on_error(self, interaction: discord.Interaction, error: Exception):
    await send_friendly_error(interaction, type(self).__name__, error)


for _cls in (getattr(discord.ui, "View", None), getattr(discord.ui, "LayoutView", None)):
    if _cls is not None:
        _cls.on_error = _view_on_error
discord.ui.Modal.on_error = _modal_on_error


@bot.event
async def on_interaction(interaction: discord.Interaction):
    """Xử lý dự phòng khi nút không có trong ViewStore (tạo ở máy khác / hết hạn / lệch message_id) để không bị timed out."""
    if interaction.type != discord.InteractionType.component:
        return
    cid = (interaction.data or {}).get("custom_id", "")
    m = re.fullmatch(r"ev:(\d+):(\w+)", cid)
    if m:
        eid, key = int(m.group(1)), m.group(2)
        ev = db.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
        if not ev:
            try:
                await interaction.response.send_message(
                    view=simple_layout(
                        "## 🗂️ Bảng này không còn dữ liệu\n"
                        f"Bot không tìm thấy **Sự kiện #{eid}** trong dữ liệu hiện tại "
                        "(có thể bảng được tạo khi bot chạy ở máy khác, hoặc đã bị xóa).\n"
                        "-# Nhờ Quản trị viên đăng bảng mới bằng `/sukien` hoặc `/danglai_sukien`.",
                        0x95A5A6,
                        timeout=60,
                    ),
                    ephemeral=True,
                )
            except discord.HTTPException:
                pass
            return

        # Nếu sự kiện có trong DB nhưng chưa kịp đăng ký vào ViewStore (vd: >60 ngày hoặc mới đồng bộ DB)
        await asyncio.sleep(0.5)
        if not interaction.response.is_done():
            try:
                bot.add_view(EventLayout(eid, disabled=bool(ev["closed"])))
                await handle_click(interaction, eid, key)
            except Exception as e:
                await send_friendly_error(interaction, f"ev:{eid}:{key}", e)
        return

    # Nút từ menu tạm thời / phiên bot khác (hết hạn sau khi restart hoặc tắt máy cá nhân)
    await asyncio.sleep(2.0)
    if not interaction.response.is_done():
        try:
            await interaction.response.send_message(
                "⏳ Bảng thao tác này đã hết hạn hoặc được tạo ở phiên bot khác. Bạn gõ lại lệnh để mở bảng mới nhé!",
                ephemeral=True,
            )
        except discord.HTTPException:
            pass


def make_backup_file() -> discord.File:
    """Chụp nhanh toàn bộ dữ liệu bot (an toàn ngay cả khi bot đang chạy)."""
    stamp = datetime.now(VN).strftime("%Y%m%d_%H%M")
    buf_path = f"players_backup_{stamp}.db"
    dst = sqlite3.connect(buf_path)
    try:
        db.backup(dst)
    finally:
        dst.close()
    with open(buf_path, "rb") as f:
        data = f.read()
    try:
        os.remove(buf_path)
    except OSError:
        pass
    return discord.File(io.BytesIO(data), filename=buf_path)


async def send_backup_to_admin(reason: str = "Sao lưu tự động hằng tuần") -> bool:
    admin_id = get_setting("admin_id", "")
    if not admin_id:
        return False
    try:
        user = bot.get_user(int(admin_id)) or await bot.fetch_user(int(admin_id))
        await user.send(
            content=(
                f"💾 **{reason}** · <t:{int(time.time())}:F>\n"
                "-# Giữ file này cẩn thận. Muốn khôi phục: tắt bot, đổi tên file thành `players.db`, "
                "chép vào thư mục NTH_BOT rồi chạy lại bot."
            ),
            file=make_backup_file(),
        )
        set_setting("last_backup_ts", str(int(time.time())))
        return True
    except (discord.HTTPException, OSError, sqlite3.Error, *DBOperationalError) as e:
        log.error("Không gửi được bản sao lưu: %r", e)
        return False


@bot.tree.command(name="saoluu", description="(Admin) Tải ngay bản sao lưu toàn bộ dữ liệu bot (players.db)")
@app_commands.default_permissions(manage_guild=True)
async def saoluu(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    last = get_setting("last_backup_ts", "")
    backend = "JawsDB Maria/MySQL" if db.is_mysql else "SQLite (players.db)"
    note = f"\n-# DB đang chạy: `{backend}`" + (f" · Sao lưu tự động gần nhất: <t:{last}:R>" if last else "")
    await interaction.followup.send(
        content=(
            "💾 **Bản sao lưu dữ liệu bot**\n"
            "Gồm danh sách bang, báo danh, sự kiện, PVP/PVE, lịch sử quay thưởng và cài đặt."
            + note
        ),
        file=make_backup_file(),
        ephemeral=True,
    )
    set_setting("last_backup_ts", str(int(time.time())))


@bot.tree.command(
    name="phuchoi_db",
    description="(Admin) Nạp lại dữ liệu từ players.db trong repo hoặc file .db sao lưu lên DB đang chạy",
)
@app_commands.describe(
    file="File .db từ /saoluu (Bỏ trống = nạp từ players.db có sẵn trên server/repo)",
    che_do="Cách nạp dữ liệu (Mặc định: Gộp giữ cả dữ liệu mới nhất)",
)
@app_commands.choices(
    che_do=[
        app_commands.Choice(name="Gộp (giữ dữ liệu mới nhất trên Discord + thêm từ file .db)", value="gop"),
        app_commands.Choice(name="Thay thế toàn bộ từ file .db", value="thay_the"),
    ]
)
@app_commands.default_permissions(manage_guild=True)
async def phuchoi_db(
    interaction: discord.Interaction,
    file: discord.Attachment = None,
    che_do: app_commands.Choice[str] = None,
):
    await interaction.response.defer(ephemeral=True)
    mode = che_do.value if che_do else "gop"
    tmp_path = None
    try:
        if file is not None:
            if file.size > 20 * 1024 * 1024:
                await interaction.followup.send("❌ File quá lớn (tối đa 20MB).", ephemeral=True)
                return
            data = await file.read()
            tmp_path = f"restore_tmp_{int(time.time())}_{secrets.token_hex(4)}.db"
            with open(tmp_path, "wb") as f:
                f.write(data)
            src_conn = sqlite3.connect(tmp_path)
        else:
            if not os.path.exists("players.db"):
                await interaction.followup.send(
                    "❌ Không tìm thấy file `players.db` trên server. Hãy đính kèm file `.db` vào lệnh.",
                    ephemeral=True,
                )
                return
            src_conn = sqlite3.connect("file:players.db?mode=ro", uri=True)
        src_conn.row_factory = sqlite3.Row

        try:
            _import_sqlite_db(src_conn, mode=mode)
        finally:
            src_conn.close()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    # Cập nhật lại các bảng Bang Chiến đang mở trên Discord
    open_evs = db.execute("SELECT * FROM events WHERE closed = 0 AND message_id IS NOT NULL").fetchall()
    refreshed = 0
    for ev in open_evs:
        bot.add_view(EventLayout(ev["id"], disabled=False))
        await refresh_message(ev)
        refreshed += 1

    m_cnt = db.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    e_cnt = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    r_cnt = db.execute("SELECT COUNT(*) FROM rsvp").fetchone()[0]
    backend = "JawsDB Maria/MySQL" if db.is_mysql else "SQLite (players.db)"
    await interaction.followup.send(
        f"✅ **Đã đồng bộ dữ liệu ({'Gộp' if mode == 'gop' else 'Thay thế'})**\n"
        f"- 🗄️ Database đang chạy: `{backend}`\n"
        f"- 👥 Thành viên: **{m_cnt}** · ⚔️ Sự kiện: **{e_cnt}** · 📝 Lượt báo danh: **{r_cnt}**\n"
        f"- 🔄 Đã làm mới **{refreshed}** bảng Bang Chiến đang mở trên Discord.",
        ephemeral=True,
    )


HELP_SECTIONS = [
    ("member", "👤 Thành viên", 0x2ECC71, [
        ("baodanh", "Chọn nhân vật của bạn trong danh sách bang để nhận role"),
        ("huybaodanh", "Hủy liên kết khi lỡ chọn nhầm nhân vật"),
        ("doiphai", "Đổi môn phái, bot tự đổi role phái"),
        ("tracuu", "Xem thẻ hồ sơ, lực chiến và thứ hạng"),
        ("danhsach", "Danh sách bang: lọc phái, sắp xếp, xem Discord"),
        ("chuabaodanh", "Ai trong bang chưa báo danh"),
        ("lich_su_quay", "Lịch sử quay thẻ tháng"),
    ]),
    ("war", "⚔️ Bang Chiến", 0xE74C3C, [
        ("sukien", "Đăng bảng điểm danh (Tham gia · Dự bị · Vắng · PVP/PVE)"),
        ("danglai_sukien", "Đăng lại bảng Bang Chiến mới nhưng vẫn giữ nguyên người đã báo danh"),
        ("huysukien", "Xóa một bảng Bang Chiến"),
        ("quay_thuong", "Quay thẻ tháng sau trận thắng"),
    ]),
    ("admin", "🛠️ Quản lý bang", 0x3498DB, [
        ("nhap", "Nhập file CSV danh sách bang (tự phát hiện người mới / rời bang)"),
        ("xuat_csv", "Xuất danh sách bang ra CSV"),
        ("gan_nhanvat", "Gán nhân vật cho một tài khoản Discord"),
        ("xoa", "Xóa một nhân vật khỏi danh sách"),
        ("xu_ly_roi_bang", "Hạ quyền người đã rời bang (role Kẻ lạ mặt)"),
        ("tao_role_phai", "Tạo & đồng bộ role môn phái"),
        ("bang_chaomung", "Đăng bảng chào mừng nhận role"),
    ]),
    ("system", "⚙️ Hệ thống", 0x9B59B6, [
        ("baotri", "Thông báo bảo trì có thanh tiến độ"),
        ("baotri_quanly", "Gia hạn / hoàn tất / hủy bảo trì"),
        ("cauhinh_tudong", "Cài DM xin file Chủ Nhật & báo cáo Thứ 2"),
        ("test_tudong", "Chạy thử các tính năng tự động"),
        ("saoluu", "Tải bản sao lưu dữ liệu bot"),
        ("phuchoi_db", "Nạp lại dữ liệu từ players.db hoặc file sao lưu .db"),
    ]),
]
ADMIN_SECTIONS = {"war", "admin", "system"}


class HelpLayout(discord.ui.LayoutView):
    def __init__(self, is_admin: bool, section: str = "member"):
        super().__init__(timeout=300)
        self.is_admin, self.section = is_admin, section
        self.build()

    def build(self):
        self.clear_items()
        cmd_ids = {c.name: c.id for c in getattr(bot.tree, "_synced_cache", [])}
        sections = [s for s in HELP_SECTIONS if self.is_admin or s[0] not in ADMIN_SECTIONS]
        key, title, color, items = next((s for s in sections if s[0] == self.section), sections[0])

        box = discord.ui.Container(accent_colour=discord.Colour(color))
        box.add_item(discord.ui.TextDisplay(
            f"## 📖 Hướng Dẫn Bot Bang Hội\n### {title}"
        ))
        lines = []
        for name, desc in items:
            cid = cmd_ids.get(name)
            mention = f"</{name}:{cid}>" if cid else f"`/{name}`"
            lines.append(f"{mention}\n-# {desc}")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        if key == "member":
            box.add_item(discord.ui.Separator())
            box.add_item(discord.ui.TextDisplay(
                "💡 **Mẹo:** trên bảng Bang Chiến, bấm **Tham gia** hoặc **PVP/PVE** là xong. "
                "Chưa báo danh thì bot sẽ tự mở màn chọn nhân vật cho bạn."
            ))

        if len(sections) > 1:
            row = discord.ui.ActionRow()
            for k, t, _c, _i in sections:
                emoji, label = t.split(" ", 1)
                b = discord.ui.Button(
                    label=label, emoji=emoji,
                    style=discord.ButtonStyle.primary if k == key else discord.ButtonStyle.secondary,
                )
                b.callback = self._go(k)
                row.add_item(b)
            box.add_item(row)
        box.add_item(discord.ui.TextDisplay(BRAND_FOOTER + " · Bấm vào tên lệnh để dùng ngay"))
        self.add_item(box)

    def _go(self, k):
        async def cb(interaction: discord.Interaction):
            self.section = k
            self.build()
            await interaction.response.edit_message(view=self)
        return cb


@bot.tree.command(name="huongdan", description="Xem hướng dẫn và toàn bộ lệnh của bot bang hội")
async def huongdan(interaction: discord.Interaction):
    is_admin = bool(interaction.guild and interaction.permissions.manage_guild)
    await interaction.response.send_message(view=HelpLayout(is_admin), ephemeral=True)


if not TOKEN:
    raise RuntimeError("Thiếu biến môi trường DISCORD_TOKEN!")

bot.run(TOKEN)