"""PostgreSQL connection pool, migrations and small helpers."""
import json
from contextlib import contextmanager
from decimal import Decimal

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import config

pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"row_factory": dict_row, "autocommit": False})


@contextmanager
def tx():
    """One transaction; commits on success, rolls back on error."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            yield cur


def one(sql, params=()):
    with tx() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def all_(sql, params=()):
    with tx() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def migrate():
    """Applies migrations/NNN_*.sql in order, each once."""
    with tx() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, at timestamptz DEFAULT now())")
        cur.execute("SELECT pg_advisory_xact_lock(42)")
        done = {r["name"] for r in cur.execute("SELECT name FROM schema_migrations").fetchall()}
        for path in sorted((config.ROOT / "migrations").glob("*.sql")):
            if path.name not in done:
                cur.execute(path.read_text(encoding="utf-8"))
                cur.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))


def jsonable(value):
    """Rows to plain JSON-friendly values (Decimal -> int/float, dates -> ISO)."""
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def J(value):
    return Jsonb(jsonable(value))


def dumps(value):
    return json.dumps(jsonable(value), ensure_ascii=False)


# ---------- settings ----------

def get_setting(key):
    row = one("SELECT value FROM settings WHERE key = %s", (key,))
    return row["value"] if row else config.DEFAULT_SETTINGS.get(key)


def set_setting(key, value):
    with tx() as cur:
        cur.execute("INSERT INTO settings (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, J(value)))


def all_settings():
    stored = {r["key"]: r["value"] for r in all_("SELECT key, value FROM settings")}
    return {**config.DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in config.DEFAULT_SETTINGS}}
