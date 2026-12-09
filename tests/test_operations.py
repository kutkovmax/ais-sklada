import os
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql

from warehouse_db.db import connect, discrepancies, migrate, read_sql, set_schema


class OperationTest(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        self.schema = 'warehouse_test_' + uuid4().hex
        migrate(self.db, self.schema)
        self.addCleanup(
            self.db.execute, sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(self.schema))
        )
        self.other = connect()
        self.addCleanup(self.other.close)
        set_schema(self.other, self.schema)
        self.other.execute("SET statement_timeout='5s'")
        self.db.execute(read_sql('fixtures', 'draft_receipt'))

    def receipt(self):
        self.db.execute('SELECT post_receipt(1,session_user::text)')

    def request(self, quantities):
        key = self.db.execute(
            "INSERT INTO issue_requests(number,shop_id) VALUES (%s,1) RETURNING id", (uuid4().hex,)
        ).fetchone()['id']
        for material, qty in quantities:
            self.db.execute(
                'INSERT INTO issue_request_lines(request_id,material_id,quantity) VALUES (%s,%s,%s)',
                (key, material, qty),
            )
        for status in ('SUBMITTED', 'APPROVED'):
            self.db.execute('UPDATE issue_requests SET status=%s WHERE id=%s', (status, key))
        return key

    def snapshot(self):
        tables = (
            'receipts',
            'receipt_lines',
            'lots',
            'stock_balances',
            'stock_movements',
            'issue_requests',
            'issue_request_lines',
            'issues',
            'issue_lines',
            'operation_audit',
        )
        return [
            self.other.execute(sql.SQL('SELECT * FROM {} ORDER BY 1,2').format(sql.Identifier(t))).fetchall()
            for t in tables
        ]

    def error(self, code, conn, statement, params=None):
        with self.assertRaises(psycopg.Error) as caught:
            conn.execute(statement, params)
        self.assertEqual(caught.exception.sqlstate, code)

    def race(self, first, second):
        # The winner stays uncommitted until PostgreSQL confirms the wait edge.
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.db.transaction():
                self.db.execute(first)
                future = pool.submit(self.other.execute, second)
                deadline = monotonic() + 3
                while (
                    self.db.info.backend_pid
                    not in self.db.execute(
                        'SELECT pg_blocking_pids(%s) AS blockers', (self.other.info.backend_pid,)
                    ).fetchone()['blockers']
                ):
                    self.assertLess(monotonic(), deadline)
                    sleep(0.01)
            return future.result()

    def competing(self, first, second):
        self.receipt()
        for _ in range(2):
            self.request([(1, 70)])
        call = 'SELECT post_issue({},session_user::text)'
        with self.assertRaises(psycopg.Error) as caught:
            self.race(call.format(first), call.format(second))
        self.assertEqual(caught.exception.sqlstate, 'W0003' if first == second else 'W0001')
        self.assertEqual(
            self.db.execute('SELECT id FROM issue_requests WHERE status=\'ISSUED\'').fetchall(),
            [{'id': first}],
        )
        self.assertEqual(
            self.db.execute("SELECT id FROM issue_requests WHERE status='APPROVED'").fetchall(),
            [{'id': 3 - first}],
        )
        self.assertEqual(self.db.execute('SELECT request_id FROM issues').fetchall(), [{'request_id': first}])
        self.assertEqual(
            self.db.execute("SELECT quantity FROM stock_movements WHERE movement_type='ISSUE'").fetchall(),
            [{'quantity': 70}],
        )
        self.assertEqual(
            self.db.execute('SELECT quantity FROM stock_balances').fetchall(), [{'quantity': 30}]
        )
        self.assertEqual(discrepancies(self.db), [])

    def test_competing_forward(self):
        self.competing(1, 2)

    def test_competing_reverse(self):
        self.competing(2, 1)

    def test_competing_same(self):
        self.competing(1, 1)

    def test_edit_before_post(self):
        self.race(
            'UPDATE receipt_lines SET quantity=80 WHERE id=1', 'SELECT post_receipt(1,session_user::text)'
        )
        self.assertEqual(self.db.execute('SELECT quantity FROM stock_balances').fetchone()['quantity'], 80)

    def test_post_before_edit(self):
        with self.assertRaises(psycopg.Error) as caught:
            self.race(
                'SELECT post_receipt(1,session_user::text)', 'UPDATE receipt_lines SET quantity=80 WHERE id=1'
            )
        self.assertEqual(caught.exception.sqlstate, 'W0002')
        self.db.execute("INSERT INTO receipts(number) VALUES ('R2')")
        self.db.execute(
            'INSERT INTO receipt_lines(receipt_id,material_id,quantity,location_id) VALUES(2,1,1,1)'
        )
        for command in (
            'DELETE FROM receipt_lines WHERE id=1',
            'UPDATE receipt_lines SET receipt_id=2 WHERE id=1',
            'UPDATE receipt_lines SET receipt_id=1 WHERE id=2',
            'INSERT INTO receipt_lines(receipt_id,material_id,quantity,location_id) VALUES(1,1,1,1)',
        ):
            self.error('W0002', self.db, command)
        before = self.snapshot()
        self.error('W0003', self.db, 'SELECT post_receipt(1,session_user::text)')
        self.assertEqual(self.snapshot(), before)

    def test_rollback(self):
        before = self.snapshot()
        with self.assertRaises(psycopg.errors.DivisionByZero):
            with self.db.transaction():
                self.receipt()
                self.request([(1, 70)])
                self.db.execute('SELECT post_issue(1,session_user::text)')
                self.assertEqual(
                    self.db.execute('SELECT quantity FROM stock_balances').fetchone()['quantity'], 30
                )
                self.assertEqual(
                    self.db.execute(
                        "SELECT new_values->>'status' AS status FROM operation_audit "
                        "ORDER BY id DESC LIMIT 1"
                    ).fetchone()['status'],
                    'ISSUED',
                )
                self.db.execute('SELECT 1/0')
        self.assertEqual(self.snapshot(), before)

    def test_timeout(self):
        before = self.snapshot()
        with self.db.transaction():
            self.db.execute('SELECT id FROM receipts WHERE id=1 FOR NO KEY UPDATE')
            with self.other.transaction(force_rollback=True):
                self.other.execute("SET LOCAL lock_timeout='100ms'")
                self.error('55P03', self.other, 'SELECT post_receipt(1,session_user::text)')
                self.error('25P02', self.other, 'SELECT 1')
        self.assertEqual(self.snapshot(), before)

    def test_shortfalls(self):
        self.receipt()
        self.db.execute("INSERT INTO materials(sku,name,category_id,unit_id) VALUES ('M2','M2',1,1)")
        for lines in ([(1, 1), (2, 1)], [(1, 60), (1, 50)]):
            key = self.request(lines)
            before = self.snapshot()
            self.error('W0001', self.db, 'SELECT post_issue(%s,session_user::text)', (key,))
            self.assertEqual(self.snapshot(), before)

    def test_fifo(self):
        self.db.execute(
            'INSERT INTO receipt_lines(receipt_id,material_id,quantity,location_id) VALUES (1,1,50,2)'
        )
        self.receipt()
        self.db.execute('SELECT transfer_stock(1,1,2,40,session_user::text)')
        self.assertEqual(
            self.db.execute('SELECT sum(quantity) q FROM stock_balances WHERE lot_id=1').fetchone()['q'], 100
        )
        self.request([(1, 70), (1, 50)])
        self.db.execute('SELECT post_issue(1,session_user::text)')
        rows = self.db.execute(
            "SELECT issue_line_id,lot_id,from_location_id,quantity FROM stock_movements "
            "WHERE movement_type='ISSUE' ORDER BY id"
        )
        self.assertEqual(
            [tuple(r.values()) for r in rows], [(1, 1, 1, 60), (1, 1, 2, 10), (2, 1, 2, 30), (2, 2, 2, 20)]
        )
        self.assertEqual(discrepancies(self.db), [])

    def test_transitions(self):
        self.db.execute("INSERT INTO issue_requests(number,shop_id) VALUES ('Q',1)")
        self.error('W0002', self.db, "UPDATE issue_requests SET status='APPROVED'")
        self.db.execute("UPDATE issue_requests SET status='SUBMITTED'")
        self.db.execute("UPDATE issue_requests SET status='REJECTED'")
        self.db.execute("UPDATE issue_requests SET created_at=created_at")
        self.error('W0002', self.db, "UPDATE issue_requests SET number='Q2'")
        self.assertTrue(
            self.db.execute('SELECT submitted_at <= rejected_at AS ordered FROM issue_requests').fetchone()[
                'ordered'
            ]
        )
        self.error('W0002', self.db, "UPDATE issue_requests SET status='DRAFT'")

    @unittest.skipUnless(
        os.environ.get('WAREHOUSE_API_DSN'), 'set WAREHOUSE_API_DSN to an unprivileged login'
    )
    def test_api_login(self):
        with psycopg.connect(os.environ['WAREHOUSE_API_DSN'], autocommit=True) as api:
            role = api.info.user
            grants = (
                read_sql('maintenance', 'grant_api')
                .replace(':"schema"', '{schema}')
                .replace(':"api_role"', '{role}')
            )
            self.db.execute(
                sql.SQL(grants).format(schema=sql.Identifier(self.schema), role=sql.Identifier(role))
            )
            set_schema(api, self.schema)
            for table in ('stock_balances', 'stock_movements'):
                self.error('42501', api, sql.SQL('DELETE FROM {}').format(sql.Identifier(table)))
            self.error('42501', api, 'ALTER TABLE receipt_lines DISABLE TRIGGER draft_lines')
            self.error('42501', api, "SELECT post_receipt(1,'another_login')")
            api.execute('INSERT INTO receipts(number) VALUES (\'API-DRAFT\')')
            api.execute('UPDATE receipt_lines SET quantity=100 WHERE id=1')
            api.execute(read_sql('fixtures', 'operations'))
            self.assertEqual(
                api.execute('SELECT quantity FROM v_stock_by_location WHERE quantity>0').fetchall(), [(30,)]
            )
            audit = self.db.execute(
                "SELECT actor_id, old_values->>'status' AS old, new_values->>'status' AS new "
                "FROM operation_audit WHERE entity='receipts' AND operation='UPDATE'"
            ).fetchone()
            self.assertEqual(audit, {'actor_id': role, 'old': 'DRAFT', 'new': 'POSTED'})

    def test_invalid_transfers(self):
        self.receipt()
        before = self.snapshot()
        for args, code in [
            ('1,1,1,1', 'W0004'),
            ('1,1,99,1', 'W0004'),
            ('1,1,2,101', 'W0001'),
            ('1,1,2,0.0001', '22003'),
            ('1,1,2,0', '22003'),
            ('99,1,2,1', 'W0005'),
        ]:
            self.error(code, self.db, 'SELECT transfer_stock(' + args + ',session_user::text)')
        self.db.execute('UPDATE locations SET is_active=false WHERE id=2')
        self.error('W0004', self.db, 'SELECT transfer_stock(1,1,2,1,session_user::text)')
        self.assertEqual(self.snapshot(), before)
