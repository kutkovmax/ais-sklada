import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from uuid import uuid4

from psycopg import sql

from .db import connect, discrepancies, migrate, read_sql
from .fixtures import generated, load


CASES = {
    'stock_by_sku': ({'sku': 'MET-0001'}, ('receipt_lines',)),
    'approved_queue': (None, ('issue_requests', 'issue_request_lines')),
    'lot_location_history': ({'lot_id': 2, 'start': '2025-01-05T09:00:00Z',
                              'end': '2025-03-01T00:00:00Z'}, ('stock_movements',)),
}
BUFFER_FIELDS = ('Shared Hit Blocks', 'Shared Read Blocks', 'Temp Read Blocks', 'Temp Written Blocks')


def measure(conn, name, params, runs, output, phase):
    query = read_sql('reports', name)
    explain = f'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {query}'
    # Warm up with the same query and keep every measured EXPLAIN in the results.
    conn.execute(query, params).fetchall()
    plans = [conn.execute(explain, params).fetchone()['QUERY PLAN'][0] for _ in range(runs)]
    ordered = sorted(plans, key=lambda row: row['Execution Time'])
    representative = ordered[runs // 2]
    plan_file = f'{name}.{phase}.json'
    (output / plan_file).write_text(json.dumps({'representative': representative, 'runs': plans}, indent=2) + '\n',
                                   encoding='utf-8')
    return {
        'plan_file': plan_file,
        'ms': median(p['Execution Time'] for p in plans),
        'run_ms': [p['Execution Time'] for p in plans],
        'buffers': {field: median(p['Plan'].get(field, 0) for p in plans) for field in BUFFER_FIELDS},
        'rows': representative['Plan']['Actual Rows'],
    }


def run_benchmark(conn, output, size, seed, runs):
    schema = f'warehouse_bench_{uuid4().hex}'
    try:
        # Measure the baseline before the report-index migration.
        migrate(conn, schema, target=6)
        conn.execute('SET jit = off')
        conn.execute('SET max_parallel_workers_per_gather = 0')
        conn.execute("SET work_mem = '16MB'")
        conn.execute("SET lock_timeout = '5s'")
        counts = load(conn, generated(size, seed))
        for table in counts:
            conn.execute(sql.SQL('VACUUM (ANALYZE) {}').format(sql.Identifier(table)))
        history_location = conn.execute('SELECT to_location_id FROM stock_movements WHERE lot_id = 2 AND movement_type = %s',
                                        ('TRANSFER',)).fetchone()['to_location_id']
        results = {
            'recorded_at_utc': datetime.now(timezone.utc).isoformat(),
            'server': conn.execute('SELECT version()').fetchone()['version'],
            'settings': {'jit': 'off', 'max_parallel_workers_per_gather': 0, 'work_mem': '16MB',
                         'shared_buffers': conn.execute('SHOW shared_buffers').fetchone()['shared_buffers']},
            'counts': counts, 'size': size, 'seed': seed, 'runs': runs,
            'discrepancies': len(discrepancies(conn)), 'queries': {},
        }
        for name, (config, tables) in CASES.items():
            params = {**config, 'location_id': history_location} if name == 'lot_location_history' else config
            before = measure(conn, name, params, runs, output, 'before')
            indexes = read_sql('indexes', name)
            # Roll back experimental indexes before the next query's baseline.
            with conn.transaction(force_rollback=True):
                conn.execute(indexes)
                for table in tables:
                    conn.execute(sql.SQL('ANALYZE {}').format(sql.Identifier(table)))
                after = measure(conn, name, params, runs, output, 'after')
            results['queries'][name] = {'params': params or {}, 'indexes': indexes.strip(), 'before': before, 'after': after}
        (output / 'summary.json').write_text(json.dumps(results, indent=2) + '\n', encoding='utf-8')
        return results
    finally:
        conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))


def main():
    parser = argparse.ArgumentParser(description='Compare warehouse report plans on a dedicated PostgreSQL schema')
    parser.add_argument('--output', type=Path, default=Path('benchmark-results'))
    parser.add_argument('--size', type=int, default=12000)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--runs', type=int, default=7)
    args = parser.parse_args()
    if args.size < 1 or args.runs < 3 or args.runs % 2 == 0:
        parser.error('Use positive --size and an odd --runs of at least three')
    args.output.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        results = run_benchmark(conn, args.output, args.size, args.seed, args.runs)
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
