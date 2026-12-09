from __future__ import annotations

from dataclasses import dataclass
import os
import re

SCHEMA_RE = re.compile(r'^[a-z][a-z0-9_]{0,62}$')


def validate_schema_name(schema: str) -> str:
    if not SCHEMA_RE.fullmatch(schema) or schema.startswith('pg_'):
        raise ValueError(f'Invalid PostgreSQL schema name: {schema!r}')
    return schema


@dataclass(frozen=True)
class Settings:
    db_dsn: str
    schema: str
    jwt_secret: str
    jwt_algorithm: str
    jwt_expire_minutes: int
    csv_max_bytes: int
    csv_max_rows: int
    tx_max_retries: int
    pool_min_size: int
    pool_max_size: int

    @classmethod
    def from_env(cls) -> 'Settings':
        dsn = os.environ.get('WAREHOUSE_API_DSN') or os.environ.get('WAREHOUSE_DSN', '')
        schema = validate_schema_name(os.environ.get('WAREHOUSE_SCHEMA', 'warehouse'))
        jwt_secret = os.environ.get('WAREHOUSE_JWT_SECRET', '')
        if not jwt_secret:
            raise RuntimeError(
                'WAREHOUSE_JWT_SECRET environment variable must be set (see .env.example)'
            )
        if len(jwt_secret) < 16:
            raise RuntimeError('WAREHOUSE_JWT_SECRET must be at least 16 characters long')

        return cls(
            db_dsn=dsn,
            schema=schema,
            jwt_secret=jwt_secret,
            jwt_algorithm='HS256',
            jwt_expire_minutes=int(os.environ.get('WAREHOUSE_JWT_EXPIRE_MINUTES', '60')),
            csv_max_bytes=int(os.environ.get('WAREHOUSE_CSV_MAX_BYTES', str(5 * 1024 * 1024))),
            csv_max_rows=int(os.environ.get('WAREHOUSE_CSV_MAX_ROWS', '10000')),
            tx_max_retries=int(os.environ.get('WAREHOUSE_TX_MAX_RETRIES', '3')),
            pool_min_size=int(os.environ.get('WAREHOUSE_POOL_MIN_SIZE', '1')),
            pool_max_size=int(os.environ.get('WAREHOUSE_POOL_MAX_SIZE', '10')),
        )
