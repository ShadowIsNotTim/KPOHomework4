from __future__ import annotations

from contextlib import contextmanager

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def create_pool(
    dsn: str,
    *,
    name: str = "db",
    min_size: int = 1,
    max_size: int = 10,
    wait_timeout: float = 30.0,
) -> ConnectionPool:
    pool = ConnectionPool(
        conninfo=dsn,
        min_size=min_size,
        max_size=max_size,
        kwargs={"row_factory": dict_row},
        name=name,
    )
    pool.open(wait=True, timeout=wait_timeout)
    return pool


@contextmanager
def transaction(pool: ConnectionPool):
    with pool.connection() as conn:
        with conn.transaction():
            yield conn


def check_db(pool: ConnectionPool) -> bool:
    try:
        with pool.connection() as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False
