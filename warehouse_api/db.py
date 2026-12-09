from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import random
import time
from typing import TypeVar

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import Settings, validate_schema_name
from .errors import TRANSIENT_SQLSTATES

T = TypeVar('T')


class Database:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.schema = validate_schema_name(settings.schema)
        self._pool: ConnectionPool | None = None

    def _configure_connection(self, conn: psycopg.Connection) -> None:
        conn.autocommit = True
        conn.execute(
            sql.SQL('SET search_path TO {}, pg_catalog').format(sql.Identifier(self.schema))
        )
        conn.execute("SET default_transaction_isolation TO 'read committed'")

    def open(self) -> None:
        if self._pool is not None:
            return
        self._pool = ConnectionPool(
            conninfo=self.settings.db_dsn,
            min_size=self.settings.pool_min_size,
            max_size=self.settings.pool_max_size,
            kwargs={'autocommit': True, 'row_factory': dict_row},
            configure=self._configure_connection,
            open=True,
        )

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    @contextmanager
    def connection(self):
        if self._pool is None:
            raise RuntimeError('Database pool is not initialized')
        with self._pool.connection() as conn:
            # Ensure search_path is pinned to the configured schema even after pool reuse.
            conn.execute(
                sql.SQL('SET search_path TO {}, pg_catalog').format(sql.Identifier(self.schema))
            )
            yield conn

    def run_tx(self, fn: Callable[[psycopg.Connection], T]) -> T:
        """Execute callback inside an explicit READ COMMITTED transaction with bounded retry."""
        attempts = max(1, self.settings.tx_max_retries)
        last_exc: psycopg.Error | None = None
        for attempt in range(attempts):
            with self.connection() as conn:
                try:
                    with conn.transaction():
                        return fn(conn)
                except psycopg.Error as exc:
                    if exc.sqlstate in TRANSIENT_SQLSTATES and attempt + 1 < attempts:
                        last_exc = exc
                        time.sleep(0.05 * (attempt + 1) + random.uniform(0.0, 0.03))
                        continue
                    raise
        assert last_exc is not None
        raise last_exc

    def qualified_function(self, func_name: str, arg_placeholders: str) -> sql.Composed:
        """Build schema-qualified function call using psycopg.sql.Identifier."""
        return sql.SQL('SELECT {}.{}({})').format(
            sql.Identifier(self.schema),
            sql.Identifier(func_name),
            sql.SQL(arg_placeholders),
        )
