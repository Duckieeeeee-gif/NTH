import os
import sqlite3
import time
from urllib.parse import unquote, urlparse

try:
    import pymysql
except ImportError:
    pymysql = None

DBIntegrityError = (sqlite3.IntegrityError, pymysql.err.IntegrityError) if pymysql else (sqlite3.IntegrityError,)
DBOperationalError = (sqlite3.OperationalError, pymysql.err.OperationalError) if pymysql else (sqlite3.OperationalError,)

PRIMARY_MEMBER_SQL = """
    SELECT m1.discord_id, m1.ign, m1.clazz, m1.level, m1.ntk_partner, m1.power
    FROM members m1
    WHERE m1.discord_id IS NOT NULL
      AND m1.ign = (
        SELECT m2.ign FROM members m2
        WHERE m2.discord_id = m1.discord_id
        ORDER BY m2.ign ASC
        LIMIT 1
      )
"""

SQLITE_TABLE_DDLS = (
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
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        discord_id       INTEGER NOT NULL,
        ign              TEXT NOT NULL,
        clazz            TEXT NOT NULL,
        power            INTEGER NOT NULL DEFAULT 0,
        level            INTEGER NOT NULL DEFAULT 69,
        created_at       TEXT NOT NULL,
        event_id         INTEGER,
        auto_rsvp_status TEXT NOT NULL DEFAULT ''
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
)

MYSQL_TABLE_DDLS = (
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
        id               INT AUTO_INCREMENT PRIMARY KEY,
        discord_id       BIGINT NOT NULL,
        ign              VARCHAR(100) NOT NULL,
        clazz            VARCHAR(50) NOT NULL,
        power            BIGINT NOT NULL DEFAULT 0,
        level            INT NOT NULL DEFAULT 69,
        created_at       VARCHAR(64) NOT NULL,
        event_id         INT NULL,
        auto_rsvp_status VARCHAR(32) NOT NULL DEFAULT ''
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
)

BACKUP_TABLES = (
    ("members", ("ign", "power", "clazz", "level", "discord_id", "ntk_partner", "updated_at")),
    ("events", ("id", "title", "start_ts", "duration", "capacity", "channel_id", "message_id", "started", "closed", "reminded")),
    ("rsvp", ("event_id", "discord_id", "status", "note", "updated_at", "mode")),
    ("settings", ("key", "value")),
    ("pending_requests", ("id", "discord_id", "ign", "clazz", "power", "level", "created_at", "event_id", "auto_rsvp_status")),
    ("discord_names", ("discord_id", "username", "display_name", "updated_at")),
    ("lottery_draws", ("id", "event_id", "event_title", "drawn_at", "drawn_by", "num_cards", "categories", "pool", "winners")),
    ("maintenance", ("id", "title", "note", "start_ts", "end_ts", "done", "cancelled", "extended", "tag_role_id", "channel_id", "message_id", "last_render", "created_by")),
)

_SYNC_MARKER = "2026-11-30-zip2"
SYNCED_ON_BOOT = False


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
        for ddl in SQLITE_TABLE_DDLS:
            dst.execute(ddl)
        for table, cols in BACKUP_TABLES:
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


def import_sqlite_db(src_conn: sqlite3.Connection, mode: str = "gop"):
    """Đồng bộ dữ liệu từ file SQLite (players.db / backup) vào DB đang chạy."""
    if mode == "thay_the":
        for tbl in ("rsvp", "events", "members", "settings", "pending_requests", "discord_names", "maintenance"):
            db.execute(f"DELETE FROM {tbl}")

    table_specs = (
        ("members", ("ign", "power", "clazz", "level", "discord_id", "ntk_partner", "updated_at"), ("ign",)),
        ("events", ("id", "title", "start_ts", "duration", "capacity", "channel_id", "message_id", "started", "closed", "reminded"), ("id",)),
        ("settings", ("key", "value"), ("key",)),
        ("pending_requests", ("id", "discord_id", "ign", "clazz", "power", "level", "created_at", "event_id", "auto_rsvp_status"), ("id",)),
        ("discord_names", ("discord_id", "username", "display_name", "updated_at"), ("discord_id",)),
        ("maintenance", ("id", "title", "note", "start_ts", "end_ts", "done", "cancelled", "extended", "tag_role_id", "channel_id", "message_id", "last_render", "created_by"), ("id",)),
    )
    for table, cols, pk_cols in table_specs:
        try:
            avail = {r[1] for r in src_conn.execute(f"PRAGMA table_info({table})").fetchall()}
            use_cols = tuple(c for c in cols if c in avail) if avail else cols
            if not use_cols:
                continue
            col_sql = ", ".join(f"`{c}`" for c in use_cols)
            placeholders = ", ".join("?" for _ in use_cols)
            rows = src_conn.execute(f"SELECT {col_sql} FROM {table}").fetchall()
        except sqlite3.OperationalError:
            continue
        if not rows:
            continue
        if db.is_mysql:
            non_pk = [c for c in use_cols if c not in pk_cols]
            if table == "members" and mode == "gop":
                upd = ", ".join(
                    f"`{c}` = COALESCE(VALUES(`{c}`), `{c}`)"
                    if c in ("discord_id", "ntk_partner")
                    else f"`{c}` = VALUES(`{c}`)"
                    for c in non_pk
                )
            else:
                upd = ", ".join(f"`{c}` = VALUES(`{c}`)" for c in non_pk) if non_pk else f"`{pk_cols[0]}` = `{pk_cols[0]}`"
            sql = f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders}) ON DUPLICATE KEY UPDATE {upd}"
        else:
            sql = f"INSERT OR REPLACE INTO {table} ({col_sql}) VALUES ({placeholders})"
        for r in rows:
            db.execute(sql, tuple(r[c] for c in use_cols))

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


def _init_db():
    global SYNCED_ON_BOOT
    if db.is_mysql:
        for ddl in MYSQL_TABLE_DDLS:
            db.execute(ddl)
        for alter_sql in (
            "ALTER TABLE members ADD COLUMN ntk_partner VARCHAR(100) NULL",
            "ALTER TABLE events ADD COLUMN reminded TINYINT NOT NULL DEFAULT 0",
            "ALTER TABLE rsvp ADD COLUMN note VARCHAR(500) NOT NULL DEFAULT ''",
            "ALTER TABLE rsvp ADD COLUMN updated_at BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE rsvp ADD COLUMN mode VARCHAR(32) NOT NULL DEFAULT ''",
            "ALTER TABLE pending_requests ADD COLUMN event_id INT NULL",
            "ALTER TABLE pending_requests ADD COLUMN auto_rsvp_status VARCHAR(32) NOT NULL DEFAULT ''",
            "ALTER TABLE members ADD COLUMN join_day VARCHAR(10) NULL",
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

        if os.path.exists("players.db"):
            marker_row = db.execute("SELECT `value` FROM settings WHERE `key` = ?", ("db_sync_marker",)).fetchone()
            if not marker_row or marker_row["value"] != _SYNC_MARKER:
                src_conn = sqlite3.connect("file:players.db?mode=ro", uri=True)
                src_conn.row_factory = sqlite3.Row
                try:
                    import_sqlite_db(src_conn, mode="gop")
                    set_setting("db_sync_marker", _SYNC_MARKER)
                    SYNCED_ON_BOOT = True
                    print("[DB] Đã tự động đồng bộ dữ liệu từ players.db sang JawsDB.")
                finally:
                    src_conn.close()
    else:
        for ddl in SQLITE_TABLE_DDLS:
            db.execute(ddl)
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_lottery_event ON lottery_draws(event_id) WHERE event_id > 0"
        )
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
        for alter_sql in (
            "ALTER TABLE members ADD COLUMN ntk_partner TEXT",
            "ALTER TABLE events ADD COLUMN reminded INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE rsvp ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE rsvp ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE rsvp ADD COLUMN mode TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE pending_requests ADD COLUMN event_id INTEGER",
            "ALTER TABLE pending_requests ADD COLUMN auto_rsvp_status TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE members ADD COLUMN join_day TEXT",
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
            "INSERT INTO settings (`key`, `value`) VALUES (?, ?) ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
            (key, str(value)),
        )
    else:
        db.execute(
            "INSERT INTO settings (`key`, `value`) VALUES (?, ?) ON CONFLICT(`key`) DO UPDATE SET `value` = excluded.`value`",
            (key, str(value)),
        )
    db.commit()


def upsert_rsvp(event_id: int, discord_id: int, status: str, mode: str = None, updated_at: int = None):
    ts = updated_at if updated_at is not None else int(time.time())
    if mode is not None:
        if db.is_mysql:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, mode, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    status = VALUES(status), mode = VALUES(mode), updated_at = VALUES(updated_at)
                """,
                (event_id, discord_id, status, mode, ts),
            )
        else:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, mode, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(event_id, discord_id) DO UPDATE SET
                    status = excluded.status, mode = excluded.mode, updated_at = excluded.updated_at
                """,
                (event_id, discord_id, status, mode, ts),
            )
    else:
        if db.is_mysql:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, updated_at)
                VALUES (?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    status = VALUES(status), updated_at = VALUES(updated_at)
                """,
                (event_id, discord_id, status, ts),
            )
        else:
            db.execute(
                """
                INSERT INTO rsvp (event_id, discord_id, status, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(event_id, discord_id) DO UPDATE SET
                    status = excluded.status, updated_at = excluded.updated_at
                """,
                (event_id, discord_id, status, ts),
            )


def upsert_member(ign: str, power: int, clazz: str, level: int, updated_at: str, discord_id=None, update_discord_id: bool = False):
    if db.is_mysql:
        extra = ", discord_id=VALUES(discord_id)" if update_discord_id else ""
        db.execute(
            f"""
            INSERT INTO members (ign, power, clazz, level, discord_id, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                power=VALUES(power), clazz=VALUES(clazz),
                level=VALUES(level){extra}, updated_at=VALUES(updated_at)
            """,
            (ign, power, clazz, level, discord_id, updated_at),
        )
    else:
        extra = ", discord_id=excluded.discord_id" if update_discord_id else ""
        db.execute(
            f"""
            INSERT INTO members (ign, power, clazz, level, discord_id, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(ign) DO UPDATE SET
                power=excluded.power, clazz=excluded.clazz,
                level=excluded.level{extra}, updated_at=excluded.updated_at
            """,
            (ign, power, clazz, level, discord_id, updated_at),
        )


def upsert_discord_name(discord_id: int, username: str, display_name: str, updated_at: int):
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
            (discord_id, username, display_name, updated_at),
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
            (discord_id, username, display_name, updated_at),
        )


def backend_label() -> str:
    return "JawsDB Maria/MySQL" if db.is_mysql else "SQLite (players.db)"


_init_db()
