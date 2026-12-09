import unittest
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from psycopg import errors, sql

from warehouse_db.db import connect, discrepancies, migrate, read_sql, set_schema
from warehouse_db.fixtures import BASE, COLUMNS, HOUR, control, load


class WarehouseDatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = connect()
        cls.addClassCleanup(cls.conn.close)
        cls.schema = f'warehouse_test_{uuid4().hex}'
        cls.addClassCleanup(cls.conn.execute, sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(cls.schema)))
        migrate(cls.conn, cls.schema, 1)
        load(cls.conn, control(), legacy=True)
        cls.before = cls.snapshot()
        migrate(cls.conn, cls.schema, 2)
        cls.after = cls.snapshot()
        cls.default_thresholds = cls.conn.execute('SELECT min_stock FROM materials ORDER BY id').fetchall()
        migrate(cls.conn, cls.schema, 3)
        cls.version_three = cls.snapshot()
        migrate(cls.conn, cls.schema)
        cls.after_upgrade = cls.snapshot()
        for row in control().rows['materials']:
            cls.conn.execute('UPDATE materials SET min_stock = %s WHERE id = %s', (row[-1], row[0]))

    @classmethod
    def snapshot(cls):
        result = {}
        for table, names in COLUMNS.items():
            columns = [field for field in names.split() if field != 'min_stock']
            order = ['lot_id', 'location_id'] if table == 'stock_balances' else ['id']
            statement = sql.SQL('SELECT {} FROM {} ORDER BY {}').format(
                sql.SQL(', ').join(map(sql.Identifier, columns)), sql.Identifier(table),
                sql.SQL(', ').join(map(sql.Identifier, order)))
            result[table] = cls.conn.execute(statement).fetchall()
        return result

    def report(self, name, **params):
        return self.conn.execute(read_sql('reports', name), params or None).fetchall()

    def test_migration_on_populated_schema(self):
        self.assertEqual(self.version_three, self.after_upgrade)
        self.assertEqual(self.before, self.after)
        self.assertEqual(self.default_thresholds, [{'min_stock': Decimal('0.000')}] * 3)
        with self.assertRaises(errors.CheckViolation):
            self.conn.execute("UPDATE materials SET min_stock = -1 WHERE sku = 'ROD'")
        with self.assertRaises(errors.CheckViolation):
            self.conn.execute("UPDATE materials SET min_stock = 'NaN' WHERE sku = 'ROD'")
        migrate(self.conn, self.schema)
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM schema_migrations').fetchone()['n'], 7)

    def test_stock_by_sku(self):
        self.assertEqual(self.report('stock_by_sku', sku='ROD'), [dict(
            address='Б-02-03', lot_id=1, received_at=BASE, quantity=Decimal('30.000'), unit='kg')])
        for sku in ('WIRE', 'SHEET', 'MISSING'):
            self.assertEqual(self.report('stock_by_sku', sku=sku), [])

    def test_lot_cell_history(self):
        rows = self.report('lot_location_history', lot_id=1, location_id=2, start=BASE + 2 * HOUR, end=BASE + 4 * HOUR)
        self.assertEqual(rows, [dict(movement_id=4, movement_type='ISSUE', moved_at=BASE + 3 * HOUR,
                                     quantity_in=0, quantity_out=10, opening_quantity=40, balance_after=30)])
        rows = self.report('lot_location_history', lot_id=1, location_id=1, start=None, end=None)
        self.assertEqual([(r['movement_id'], r['balance_after']) for r in rows], [(1, 100), (2, 60), (3, 0)])
        with self.conn.transaction(force_rollback=True):
            self.conn.execute('''INSERT INTO stock_movements
                (id, movement_type, lot_id, quantity, moved_at, from_location_id, to_location_id)
                VALUES (700, 'TRANSFER', 1, 1, %s, 2, 1), (701, 'TRANSFER', 1, 1, %s, 1, 2)''',
                (BASE + 3 * HOUR, BASE + 3 * HOUR))
            rows = self.report('lot_location_history', lot_id=1, location_id=1, start=BASE + 3 * HOUR, end=None)
            self.assertEqual([(r['movement_id'], r['balance_after']) for r in rows], [(3, 0), (700, 1), (701, 0)])

    def test_monthly_consumption(self):
        rows = self.report('monthly_consumption', sku='ROD', month_from=date(2025, 1, 1), month_to=date(2025, 5, 1))
        self.assertEqual([(r['month'], r['sku'], r['unit'], r['quantity'], r['previous_quantity'],
                           r['change_quantity'], r['change_pct']) for r in rows], [
            (date(2025, 1, 1), 'ROD', 'kg', 70, None, None, None),
            (date(2025, 2, 1), 'ROD', 'kg', 0, 70, -70, -100),
            (date(2025, 3, 1), 'ROD', 'kg', 0, 0, 0, None),
            (date(2025, 4, 1), 'ROD', 'kg', 0, 0, 0, None),
        ])
        rows = self.report('monthly_consumption', sku='SHEET', month_from='2025-01-01', month_to='2025-03-01')
        self.assertEqual([(r['quantity'], r['change_quantity'], r['change_pct']) for r in rows],
                         [(0, None, None), (12, 12, None)])

    def test_remaining_reports(self):
        self.assertEqual([(r['sku'], r['quantity'], r['shortage']) for r in self.report('below_min_stock')],
                         [('SHEET', 0, 2), ('WIRE', 0, 5)])
        self.assertEqual(self.report('approved_queue'), [dict(
            request_number='Q-0000003', shop_name='Механический цех',
            approved_at=BASE + timedelta(days=31, hours=2), line_count=2)])
        self.assertEqual(self.report('aged_lots', sku='ROD', days=30, as_of=BASE + timedelta(days=40)),
                         [dict(lot_id=1, received_at=BASE)])
        self.assertEqual(self.report('consumption_by_shop', sku='ROD', start=BASE, end=BASE + timedelta(days=30)),
                         [dict(shop_code='MECH', shop_name='Механический цех', quantity=70, unit='kg', issue_count=1)])
        rows = self.report('shop_fulfillment', start=BASE, end=BASE + timedelta(days=60))
        self.assertEqual([(r['shop_code'], r['request_count'], r['fulfilled_count'], r['fulfillment_pct'],
                           r['avg_hours'], r['fulfillment_rank']) for r in rows],
                         [('MECH', 2, 1, 50, 1, 1), ('ASM', 3, 1, Decimal('33.33'), 1, 2)])

    def test_reconcile_detects_discrepancies(self):
        self.assertEqual(discrepancies(self.conn), [])
        with self.conn.transaction(force_rollback=True):
            self.conn.execute('DELETE FROM stock_balances WHERE lot_id = 1 AND location_id = 2')
            self.assertEqual(discrepancies(self.conn), [dict(lot_id=1, location_id=2, stored_quantity=0, journal_quantity=30)])

    def test_materialized_view_refresh(self):
        def cached():
            return self.conn.execute('SELECT sum(quantity) AS quantity FROM mv_daily_consumption WHERE material_id = 1').fetchone()['quantity']

        refresh = read_sql('maintenance', 'refresh_daily_consumption')
        with self.conn.transaction(force_rollback=True):
            self.conn.execute(refresh)
            self.assertEqual(cached(), 70)
            prior = self.conn.execute('SELECT as_of FROM refresh_daily_consumption').fetchone()['as_of']
            self.conn.execute(read_sql('fixtures', 'extra_issue'))
            self.assertEqual(discrepancies(self.conn), [])
            self.assertEqual(cached(), 70)
            self.conn.execute(refresh)
            self.assertEqual(cached(), 75)
            self.assertGreater(self.conn.execute('SELECT as_of FROM refresh_daily_consumption').fetchone()['as_of'], prior)

    def test_team_operations(self):
        schema = f'warehouse_test_{uuid4().hex}'
        try:
            migrate(self.conn, schema)
            self.conn.execute(read_sql('fixtures', 'draft_receipt'))
            self.conn.execute(read_sql('fixtures', 'operations'))
            self.assertEqual(discrepancies(self.conn), [])
            rows = self.report('stock_by_sku', sku='ROD')
            self.assertEqual([(r['address'], r['quantity']) for r in rows], [('Б-02-03', 30)])
            period = self.conn.execute("""SELECT m::date AS month_from,
                (m + interval '2 months')::date AS month_to FROM
                (SELECT date_trunc('month',posted_at AT TIME ZONE 'Europe/Moscow') m FROM issues) t""").fetchone()
            rows = self.report('monthly_consumption', sku='ROD', **period)
            self.assertEqual([r['quantity'] for r in rows], [70, 0])
        finally:
            self.conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            set_schema(self.conn, self.schema)


if __name__ == '__main__':
    unittest.main()
