"""Pool de ligações PostgreSQL (TLS verify-full) e utilitários de serialização."""
import datetime as dt
import uuid
from decimal import Decimal

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

pool = ConnectionPool(conninfo=config.DB_DSN, min_size=1, max_size=10,
                      kwargs={"row_factory": dict_row}, open=False, timeout=5)


def fetch_all(sql, params=None):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def fetch_one(sql, params=None):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchone()


def out(obj):
    """Converte Decimal -> string (nunca float), UUID -> str, datas -> ISO 8601."""
    if isinstance(obj, dict):
        return {k: out(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [out(v) for v in obj]
    if isinstance(obj, Decimal):
        return f"{obj:.2f}" if obj.as_tuple().exponent >= -2 else format(obj.normalize(), "f")
    if isinstance(obj, uuid.UUID):
        return str(obj)
    if isinstance(obj, (dt.datetime, dt.date)):
        return obj.isoformat()
    return obj
