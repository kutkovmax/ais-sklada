import argparse
import json

from psycopg import sql

from .db import DB_DIR, connect, discrepancies, migrate, read_sql, set_schema
from .fixtures import COLUMNS, control, generated, load


DEFAULT_SIZES = {'study': 120, 'load': 12000}


def main():
    parser = argparse.ArgumentParser(description='Склад-МехПром: PostgreSQL')
    parser.add_argument('--schema', default='warehouse')
    actions = parser.add_subparsers(dest='action', required=True)
    migration = actions.add_parser('migrate')
    migration_versions = tuple(sorted(int(p.name.split('_', 1)[0]) for p in (DB_DIR / 'migrations').glob('*.sql')))
    migration.add_argument('--target', type=int, choices=migration_versions)
    fixture = actions.add_parser('load')
    fixture.add_argument('dataset', choices=('control', *DEFAULT_SIZES))
    fixture.add_argument('--size', type=int, help='Number of receipt scenarios')
    fixture.add_argument('--seed', type=int, default=42)
    fixture.add_argument('--legacy', action='store_true', help='Only apply migration 001')
    fixture.add_argument('--replace', action='store_true', help='Replace data in a dedicated warehouse_fixture_* schema')
    actions.add_parser('reconcile')
    actions.add_parser('refresh')
    report = actions.add_parser('report')
    report.add_argument('name', choices=sorted(p.stem for p in (DB_DIR / 'reports').glob('*.sql')))
    report.add_argument('parameters', nargs='?', default='{}', help='JSON object')
    args = parser.parse_args()

    with connect() as conn:
        set_schema(conn, args.schema)
        if args.action == 'migrate':
            migrate(conn, args.schema, args.target)
        elif args.action == 'load':
            if not args.schema.startswith('warehouse_fixture_'):
                parser.error('Use a dedicated warehouse_fixture_* schema for fixtures')
            if args.size is not None and (args.size < 1 or args.dataset == 'control'):
                parser.error('--size requires a positive number and a generated dataset')
            data = control() if args.dataset == 'control' else generated(args.size or DEFAULT_SIZES[args.dataset], args.seed)
            migrate(conn, args.schema, 1 if args.legacy else None)
            with conn.transaction():
                tables = sql.SQL(', ').join(map(sql.Identifier, COLUMNS))
                conn.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(tables))
                versions = conn.execute('SELECT max(version) AS version FROM schema_migrations').fetchone()
                if args.legacy and versions['version'] != 1:
                    parser.error('--legacy requires a schema at migration 001')
                if args.replace:
                    truncate_tables = list(COLUMNS)
                    if versions['version'] >= 5:
                        truncate_tables.append('app_users')
                    conn.execute(
                        sql.SQL('TRUNCATE {} RESTART IDENTITY').format(
                            sql.SQL(', ').join(map(sql.Identifier, truncate_tables))
                        )
                    )
                elif any(conn.execute(sql.SQL('SELECT 1 FROM {} LIMIT 1').format(sql.Identifier(name))).fetchone()
                         for name in COLUMNS):
                    parser.error('Fixture schema contains data. Use a fresh schema or pass --replace')
                if args.replace and versions['version'] >= 4:
                    conn.execute('TRUNCATE operation_audit RESTART IDENTITY')
                counts = load(conn, data, legacy=args.legacy)
                if args.replace and versions['version'] >= 3:
                    conn.execute('REFRESH MATERIALIZED VIEW mv_daily_consumption WITH NO DATA')
                    conn.execute('UPDATE refresh_daily_consumption SET as_of = NULL')
            print(json.dumps(counts, indent=2))
        elif args.action == 'reconcile':
            rows = discrepancies(conn)
            print(json.dumps(rows, default=str, indent=2))
            return int(bool(rows))
        elif args.action == 'refresh':
            conn.execute(read_sql('maintenance', 'refresh_daily_consumption'))
            print(conn.execute('SELECT as_of FROM refresh_daily_consumption').fetchone()['as_of'].isoformat())
        elif args.action == 'report':
            parameters = json.loads(args.parameters)
            if not isinstance(parameters, dict):
                parser.error('Report parameters must be a JSON object')
            rows = conn.execute(read_sql('reports', args.name), parameters or None).fetchall()
            print(json.dumps(rows, default=encode_value, ensure_ascii=False, indent=2))
    return 0


def encode_value(value):
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


if __name__ == '__main__':
    raise SystemExit(main())
