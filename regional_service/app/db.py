"""Pool de ligações PostgreSQL (TLS verify-full) e utilitários de serialização."""
import datetime as dt
import threading
import uuid
from decimal import Decimal

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

PRIMARY_AVAILABLE = {"ok": True}   # actualizado pelo ciclo HA (ha.sync_loop)


class _HaPool:
    """Pool de ligações à instância PRIMÁRIA da região.

    Depois de um failover as ligações antigas apontam para uma instância que já não existe e o
    psycopg_pool só voltaria a tentar com espera exponencial. reset() troca imediatamente o pool por
    um novo, que liga logo à nova primária (target_session_attrs=read-write).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._pool = self._new()

    @staticmethod
    def _new() -> ConnectionPool:
        # check: cada ligação é verificada antes de ser entregue
        return ConnectionPool(conninfo=config.DB_DSN, min_size=1, max_size=20, kwargs={"row_factory": dict_row},
                              open=False, timeout=4, check=ConnectionPool.check_connection, reconnect_timeout=3600)

    def open(self, **kw):
        self._pool.open(**kw)

    def close(self):
        self._pool.close()

    def connection(self, timeout: float | None = None):
        # sem primária (failover em curso): falhar depressa (503) em vez de esperar 5 s
        if timeout is None and not PRIMARY_AVAILABLE["ok"]:
            timeout = 1
        return self._pool.connection(timeout=timeout)

    def check(self):
        self._pool.check()

    def reset(self) -> None:
        with self._lock:
            old, self._pool = self._pool, self._new()
            self._pool.open(wait=False)
        threading.Thread(target=old.close, kwargs={"timeout": 5}, daemon=True).start()


pool = _HaPool()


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
