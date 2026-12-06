import os
import re
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row


DB_DIR = Path(__file__).resolve().parents[1] / 'db'


def connect():
    return psycopg.connect(os.environ.get('WAREHOUSE_DSN', ''), autocommit=True, row_factory=dict_row)


def set_schema(conn, schema):
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', schema) or schema.startswith('pg_'):
        raise ValueError('Use a lowercase unquoted PostgreSQL schema name')
    conn.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))


def migrate(conn, schema, target=None):
    set_schema(conn, schema)
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f'warehouse:migrations:{schema}',))
        conn.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(schema)))
        conn.execute('''CREATE TABLE IF NOT EXISTS schema_migrations (
            version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )''')
        applied = {row['version'] for row in conn.execute('SELECT version FROM schema_migrations')}
        for path in sorted((DB_DIR / 'migrations').glob('*.sql')):
            version = int(path.name.split('_', 1)[0])
            if version not in applied and (target is None or version <= target):
                conn.execute(path.read_text(encoding='utf-8'))
                conn.execute('INSERT INTO schema_migrations (version) VALUES (%s)', (version,))


def read_sql(folder, name):
    return (DB_DIR / folder / f'{name}.sql').read_text(encoding='utf-8')


def discrepancies(conn):
    return conn.execute(read_sql('maintenance', 'reconcile')).fetchall()
