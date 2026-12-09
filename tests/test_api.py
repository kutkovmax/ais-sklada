from __future__ import annotations

from datetime import datetime, timezone
import os
import secrets
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql

from warehouse_api.config import Settings
from warehouse_api.main import create_app
from warehouse_api.seed import seed_catalogs, seed_users
from warehouse_db.db import connect, discrepancies, migrate, read_sql, set_schema
from warehouse_db.fixtures import BASE, control, load

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_SECRET = 'test-jwt-secret-key-for-warehouse-api-suite-2026'
DEMO_PASSWORD = secrets.token_urlsafe(24)


def _grant_api_role(owner_conn: psycopg.Connection, schema: str, api_dsn: str) -> str:
    with psycopg.connect(api_dsn, autocommit=True) as probe:
        api_role = probe.info.user
    grants = (
        read_sql('maintenance', 'grant_api')
        .replace(':"schema"', '{schema}')
        .replace(':"api_role"', '{role}')
    )
    owner_conn.execute(
        sql.SQL(grants).format(schema=sql.Identifier(schema), role=sql.Identifier(api_role))
    )
    return api_role


def _build_settings(schema: str, api_dsn: str, *, csv_max_bytes: int = 5 * 1024 * 1024) -> Settings:
    return Settings(
        db_dsn=api_dsn,
        schema=schema,
        jwt_secret=TEST_SECRET,
        jwt_algorithm='HS256',
        jwt_expire_minutes=60,
        csv_max_bytes=csv_max_bytes,
        csv_max_rows=10000,
        tx_max_retries=3,
        pool_min_size=1,
        pool_max_size=5,
    )


class ApiWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.owner = connect()
        self.addCleanup(self.owner.close)
        self.schema = f'warehouse_api_test_{uuid4().hex}'
        migrate(self.owner, self.schema)
        self.addCleanup(
            self.owner.execute,
            sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(self.schema)),
        )
        set_schema(self.owner, self.schema)
        with self.owner.transaction():
            seed_catalogs(self.owner)
            with patch.dict(os.environ, {"WAREHOUSE_DEMO_PASSWORD": DEMO_PASSWORD}):
                seed_users(self.owner)

        self.api_dsn = os.environ.get('WAREHOUSE_API_DSN') or os.environ.get('WAREHOUSE_DSN', '')
        self.api_role: str | None = None
        if os.environ.get('WAREHOUSE_API_DSN'):
            self.api_role = _grant_api_role(self.owner, self.schema, self.api_dsn)

        app = create_app(_build_settings(self.schema, self.api_dsn))
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def _login(self, username: str, password: str = DEMO_PASSWORD) -> dict[str, str]:
        resp = self.client.post('/api/v1/auth/login', json={'username': username, 'password': password})
        self.assertEqual(resp.status_code, 200, resp.text)
        token = resp.json()['access_token']
        return {'Authorization': f'Bearer {token}'}

    def test_health_and_authentication(self):
        health = self.client.get('/health')
        self.assertEqual(health.status_code, 200)
        body = health.json()
        self.assertEqual(body['status'], 'ok')
        self.assertEqual(body['schema'], self.schema)
        if self.api_role:
            self.assertEqual(body['db_user'], self.api_role)

        # Unauthenticated request rejected
        self.assertEqual(self.client.get('/api/v1/materials').status_code, 401)

        # Wrong password rejected
        bad = self.client.post('/api/v1/auth/login', json={'username': 'storekeeper', 'password': 'wrong'})
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(bad.json()['error']['code'], 'INVALID_CREDENTIALS')

        # OAuth2 form endpoint (used by Swagger UI) works
        form_resp = self.client.post(
            '/api/v1/auth/token',
            data={'username': 'storekeeper', 'password': DEMO_PASSWORD},
        )
        self.assertEqual(form_resp.status_code, 200)
        token = form_resp.json()['access_token']
        me = self.client.get('/api/v1/auth/me', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()['username'], 'storekeeper')
        self.assertEqual(me.json()['role'], 'STOREKEEPER')

    def test_demo_password_requires_configuration_and_can_rotate(self):
        with patch.dict(os.environ, {'WAREHOUSE_DEMO_PASSWORD': ''}):
            with self.assertRaises(ValueError):
                seed_users(self.owner)
        new_password = secrets.token_urlsafe(24)
        with patch.dict(os.environ, {'WAREHOUSE_DEMO_PASSWORD': new_password}):
            self.assertEqual(seed_users(self.owner), 0)
            self._login('storekeeper')
            self.assertGreater(seed_users(self.owner, rotate_passwords=True), 0)
        self._login('storekeeper', new_password)
        old_login = self.client.post('/api/v1/auth/login', json={
            'username': 'storekeeper', 'password': DEMO_PASSWORD,
        })
        self.assertEqual(old_login.status_code, 401)

    def test_collection_pagination_and_catalog_crud(self):
        head = self._login('head')
        store = self._login('storekeeper')
        root = '/api/v1/materials'
        baseline = self.client.get(root, headers=head).json()
        response = self.client.get(root, params={
            'limit': 1, 'offset': 1, 'sort_by': 'sku', 'sort_order': 'desc',
        }, headers=head)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), list(reversed(baseline))[1:2])
        for params in ({'limit': 0}, {'offset': -1}, {'sort_by': 'unknown'}):
            self.assertEqual(self.client.get(root, params=params, headers=head).status_code, 422)

        material = baseline[0]
        specs = [
            (root, {'sku': 'NEW', 'name': 'Пробный', 'category_id': material['category_id'],
                    'unit_id': material['unit_id'], 'min_stock': '0.000'}, {'name': 'Изменённый'}),
            ('/api/v1/locations', {'address': 'X-01'}, {'is_active': False}),
            ('/api/v1/shops', {'code': 'NEW', 'name': 'Пробный цех'}, {'name': 'Изменённый цех'}),
        ]
        for path, payload, changes in specs:
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, headers=store, json=payload).status_code, 403)
                response = self.client.post(path, headers=head, json=payload)
                self.assertEqual(response.status_code, 201, response.text)
                item_url = f'{path}/{response.json()["id"]}'
                self.assertEqual(self.client.get(item_url, headers=head).json(), response.json())
                update = {**payload, **changes}
                update.pop('unit_id', None)
                response = self.client.put(item_url, headers=head, json=update)
                self.assertEqual(response.status_code, 200, response.text)
                for field, value in changes.items():
                    self.assertEqual(response.json()[field], value)
                self.assertEqual(self.client.delete(item_url, headers=head).status_code, 204)
                self.assertEqual(self.client.get(item_url, headers=head).status_code, 404)

    def test_draft_header_crud_and_csv_format_errors(self):
        store = self._login('storekeeper')
        mech = self._login('shop_mech')
        asm = self._login('shop_asm')
        material_id = self.client.get('/api/v1/materials?sku=ROD', headers=store).json()[0]['id']
        location_id = self.client.get('/api/v1/locations', headers=store).json()[0]['id']
        line = {'material_id': material_id, 'quantity': '1.000'}
        cases = [
            ('/api/v1/receipts', store, {**line, 'location_id': location_id}, 'id', 'number', 'post'),
            ('/api/v1/requests', mech, line, 'request_id', 'request_number', 'submit'),
        ]
        for root, headers, payload, id_key, number_key, action in cases:
            with self.subTest(root=root):
                response = self.client.post(root, headers=headers, json={'number': 'A', 'lines': [payload]})
                self.assertEqual(response.status_code, 201, response.text)
                url = f'{root}/{response.json()[id_key]}'
                if action == 'submit':
                    self.assertEqual(self.client.patch(url, headers=asm, json={'number': 'B'}).status_code, 403)
                    self.assertEqual(self.client.delete(url, headers=asm).status_code, 403)
                response = self.client.patch(url, headers=headers, json={'number': 'B'})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()[number_key], 'B')
                self.assertEqual(len(response.json()['lines']), 1)
                self.assertEqual(self.client.delete(url, headers=headers).status_code, 204)
                self.assertEqual(self.client.get(url, headers=headers).status_code, 404)
                response = self.client.post(root, headers=headers, json={'number': 'B', 'lines': [payload]})
                self.assertEqual(response.status_code, 201, response.text)
                url = f'{root}/{response.json()[id_key]}'
                self.assertEqual(self.client.post(f'{url}/{action}', headers=headers).status_code, 200)
                self.assertEqual(self.client.patch(url, headers=headers, json={'number': 'C'}).status_code, 409)
                self.assertEqual(self.client.delete(url, headers=headers).status_code, 409)

        csv_header = 'receipt_number,sku,location_address,quantity\n'
        for row in ('X' * 131073 + ',ROD,ADDR,1\n', '"unterminated', 'A,ROD,ADDR,1\x00'):
            response = self.client.post(
                '/api/v1/imports/receipts-csv', headers=store,
                files={'file': ('bad.csv', (csv_header + row).encode(), 'text/csv')},
            )
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json()['error']['code'], 'CSV_INVALID_FORMAT')

    def test_full_warehouse_scenario_csv_to_issue_and_reconcile(self):
        store_h = self._login('storekeeper')
        mech_h = self._login('shop_mech')
        head_h = self._login('head')

        # 1. CSV import creates DRAFT receipt without lots/balances/movements
        csv_bytes = (REPO_ROOT / 'examples' / 'receipts_demo.csv').read_bytes()
        imp = self.client.post(
            '/api/v1/imports/receipts-csv',
            headers=store_h,
            files={'file': ('receipts_demo.csv', csv_bytes, 'text/csv')},
        )
        self.assertEqual(imp.status_code, 201, imp.text)
        imp_body = imp.json()
        self.assertEqual(imp_body['created_receipts'], 1)
        self.assertEqual(imp_body['created_lines'], 1)
        receipt_id = imp_body['receipts'][0]['id']
        self.assertEqual(imp_body['receipts'][0]['status'], 'DRAFT')

        # Verify zero lots, zero movements, zero balances before posting
        self.assertEqual(self.owner.execute('SELECT count(*) AS n FROM lots').fetchone()['n'], 0)
        self.assertEqual(self.owner.execute('SELECT count(*) AS n FROM stock_balances').fetchone()['n'], 0)
        self.assertEqual(self.owner.execute('SELECT count(*) AS n FROM stock_movements').fetchone()['n'], 0)

        # 2. Edit draft line quantity to 80 and back to 100
        rec = self.client.get(f'/api/v1/receipts/{receipt_id}', headers=store_h).json()
        line_id = rec['lines'][0]['id']
        patched = self.client.patch(
            f'/api/v1/receipts/{receipt_id}/lines/{line_id}',
            headers=store_h,
            json={'quantity': '80.000'},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()['lines'][0]['quantity'], '80.000')
        self.client.patch(
            f'/api/v1/receipts/{receipt_id}/lines/{line_id}',
            headers=store_h,
            json={'quantity': '100.000'},
        )

        # 3. Post receipt via post_receipt
        posted = self.client.post(f'/api/v1/receipts/{receipt_id}/post', headers=store_h)
        self.assertEqual(posted.status_code, 200, posted.text)
        posted_body = posted.json()
        self.assertEqual(posted_body['status'], 'POSTED')
        self.assertIsNotNone(posted_body['posted_at'])
        lot_id = posted_body['lines'][0]['lot_id']
        self.assertIsInstance(lot_id, int)

        # Re-posting returns 409 W0003 with read_url; editing frozen lines returns 409 W0002
        repost = self.client.post(f'/api/v1/receipts/{receipt_id}/post', headers=store_h)
        self.assertEqual(repost.status_code, 409)
        self.assertEqual(repost.json()['error']['sqlstate'], 'W0003')
        self.assertEqual(repost.json()['error']['details']['read_url'], f'/api/v1/receipts/{receipt_id}')

        frozen_edit = self.client.patch(
            f'/api/v1/receipts/{receipt_id}/lines/{line_id}',
            headers=store_h,
            json={'quantity': '50.000'},
        )
        self.assertEqual(frozen_edit.status_code, 409)
        self.assertEqual(frozen_edit.json()['error']['sqlstate'], 'W0002')

        # 4. Lookup locations and material
        locs = {l['address']: l['id'] for l in self.client.get('/api/v1/locations', headers=store_h).json()}
        mats = {m['sku']: m['id'] for m in self.client.get('/api/v1/materials', headers=store_h).json()}

        # 5. Transfer 40 kg from А-02-03 to Б-02-03 via transfer_stock
        tr = self.client.post(
            '/api/v1/transfers',
            headers=store_h,
            json={
                'lot_id': lot_id,
                'from_location_id': locs['А-02-03'],
                'to_location_id': locs['Б-02-03'],
                'quantity': '40.000',
            },
        )
        self.assertEqual(tr.status_code, 201, tr.text)
        tr_body = tr.json()
        self.assertEqual(tr_body['quantity'], '40.000')
        self.assertIsInstance(tr_body['quantity'], str)
        self.assertEqual(tr_body['from_address'], 'А-02-03')
        self.assertEqual(tr_body['to_address'], 'Б-02-03')

        # 6. Shop employee creates draft request (arbitrary status rejected by schema)
        bad_req = self.client.post(
            '/api/v1/requests',
            headers=mech_h,
            json={
                'number': 'Q-BAD',
                'status': 'APPROVED',
                'lines': [{'material_id': mats['ROD'], 'quantity': '70.000'}],
            },
        )
        self.assertEqual(bad_req.status_code, 422)

        req_resp = self.client.post(
            '/api/v1/requests',
            headers=mech_h,
            json={
                'number': 'Q-DEMO-1',
                'lines': [{'material_id': mats['ROD'], 'quantity': '70.000'}],
            },
        )
        self.assertEqual(req_resp.status_code, 201, req_resp.text)
        req_id = req_resp.json()['request_id']
        self.assertEqual(req_resp.json()['status'], 'DRAFT')

        # Submit -> Approve
        sub = self.client.post(f'/api/v1/requests/{req_id}/submit', headers=mech_h)
        self.assertEqual(sub.status_code, 200, sub.text)
        self.assertEqual(sub.json()['status'], 'SUBMITTED')
        self.assertIsNotNone(sub.json()['submitted_at'])

        app_resp = self.client.post(f'/api/v1/requests/{req_id}/approve', headers=head_h)
        self.assertEqual(app_resp.status_code, 200, app_resp.text)
        self.assertEqual(app_resp.json()['status'], 'APPROVED')
        self.assertIsNotNone(app_resp.json()['approved_at'])

        # 7. Post issue via post_issue (FIFO: 60 from А-02-03, 10 from Б-02-03)
        issue_resp = self.client.post(f'/api/v1/requests/{req_id}/issue', headers=store_h)
        self.assertEqual(issue_resp.status_code, 201, issue_resp.text)
        issue_body = issue_resp.json()
        issue_id = issue_body['id']
        self.assertEqual(len(issue_body['lines']), 1)
        allocs = issue_body['lines'][0]['allocations']
        self.assertEqual(
            [(a['address'], a['quantity'], a['sku']) for a in allocs],
            [('А-02-03', '60.000', 'ROD'), ('Б-02-03', '10.000', 'ROD')],
        )

        # Read breakdown via GET /api/v1/issues/{issue_id}
        got_issue = self.client.get(f'/api/v1/issues/{issue_id}', headers=mech_h)
        self.assertEqual(got_issue.status_code, 200)
        self.assertEqual(got_issue.json(), issue_body)

        # Re-posting same issue returns 409 W0003 with issue_id and read_url
        reissue = self.client.post(f'/api/v1/requests/{req_id}/issue', headers=store_h)
        self.assertEqual(reissue.status_code, 409)
        self.assertEqual(reissue.json()['error']['sqlstate'], 'W0003')
        self.assertEqual(reissue.json()['error']['details']['issue_id'], issue_id)

        # 8. Remaining balance is 30.000 kg in Б-02-03 (Decimal serialized as str)
        stock_report = self.client.get('/api/v1/reports/stock-by-sku?sku=ROD', headers=store_h)
        self.assertEqual(stock_report.status_code, 200)
        rows = stock_report.json()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['address'], 'Б-02-03')
        self.assertEqual(rows[0]['quantity'], '30.000')
        self.assertIsInstance(rows[0]['quantity'], str)
        self.assertIsInstance(rows[0]['lot_id'], int)

        # 9. Reconcile returns []
        self.assertEqual(discrepancies(self.owner), [])

        # 10. Audit records DB service user
        if self.api_role:
            audit_row = self.owner.execute(
                "SELECT actor_id FROM operation_audit WHERE entity='receipts' AND operation='UPDATE' LIMIT 1"
            ).fetchone()
            self.assertEqual(audit_row['actor_id'], self.api_role)

    def test_shop_isolation_and_rbac(self):
        mech_h = self._login('shop_mech')
        asm_h = self._login('shop_asm')
        store_h = self._login('storekeeper')
        head_h = self._login('head')
        analyst_h = self._login('analyst')

        mats = {m['sku']: m['id'] for m in self.client.get('/api/v1/materials', headers=mech_h).json()}
        all_shops = {s['code']: s['id'] for s in self.client.get('/api/v1/shops', headers=head_h).json()}

        # shop_mech sees only MECH in /shops
        mech_shops = self.client.get('/api/v1/shops', headers=mech_h).json()
        self.assertEqual([s['code'] for s in mech_shops], ['MECH'])

        # shop_mech cannot create request for ASM
        cross_create = self.client.post(
            '/api/v1/requests',
            headers=mech_h,
            json={
                'number': 'Q-CROSS-1',
                'shop_id': all_shops['ASM'],
                'lines': [{'material_id': mats['ROD'], 'quantity': '5.000'}],
            },
        )
        self.assertEqual(cross_create.status_code, 403)
        self.assertEqual(cross_create.json()['error']['code'], 'SHOP_ACCESS_DENIED')

        # shop_mech creates its own request
        created = self.client.post(
            '/api/v1/requests',
            headers=mech_h,
            json={
                'number': 'Q-MECH-ONLY',
                'lines': [{'material_id': mats['ROD'], 'quantity': '5.000'}],
            },
        )
        self.assertEqual(created.status_code, 201)
        req_id = created.json()['request_id']

        # shop_asm cannot read, filter, edit, or submit MECH's request
        self.assertEqual(self.client.get(f'/api/v1/requests/{req_id}', headers=asm_h).status_code, 403)
        self.assertEqual(
            self.client.get(f"/api/v1/requests?shop_id={all_shops['MECH']}", headers=asm_h).status_code,
            403,
        )
        self.assertEqual(self.client.get('/api/v1/requests', headers=asm_h).json(), [])
        self.assertEqual(
            self.client.put(
                f'/api/v1/requests/{req_id}/lines',
                headers=asm_h,
                json={'lines': [{'material_id': mats['ROD'], 'quantity': '1.000'}]},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(f'/api/v1/requests/{req_id}/submit', headers=asm_h).status_code, 403
        )

        # Role restrictions
        self.assertEqual(
            self.client.post(f'/api/v1/requests/{req_id}/approve', headers=store_h).status_code, 403
        )
        self.assertEqual(
            self.client.post(f'/api/v1/requests/{req_id}/approve', headers=mech_h).status_code, 403
        )
        self.assertEqual(
            self.client.post(f'/api/v1/requests/{req_id}/approve', headers=analyst_h).status_code, 403
        )
        self.assertEqual(
            self.client.get('/api/v1/reports/stock-by-sku?sku=ROD', headers=mech_h).status_code, 403
        )
        self.assertEqual(
            self.client.get(
                '/api/v1/reports/monthly-consumption?month_from=2025-01-01&month_to=2025-02-01',
                headers=store_h,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                '/api/v1/receipts',
                headers=head_h,
                json={'number': 'R-DENY', 'lines': [{'material_id': mats['ROD'], 'location_id': 1, 'quantity': '1'}]},
            ).status_code,
            403,
        )

    def test_shortfall_leaves_request_approved_and_404_on_missing(self):
        store_h = self._login('storekeeper')
        mech_h = self._login('shop_mech')
        head_h = self._login('head')

        locs = {l['address']: l['id'] for l in self.client.get('/api/v1/locations', headers=store_h).json()}
        mats = {m['sku']: m['id'] for m in self.client.get('/api/v1/materials', headers=store_h).json()}

        # Receipt 20 kg ROD and post
        rec = self.client.post(
            '/api/v1/receipts',
            headers=store_h,
            json={
                'number': 'R-SHORT-1',
                'lines': [{'material_id': mats['ROD'], 'location_id': locs['А-02-03'], 'quantity': '20.000'}],
            },
        ).json()
        self.assertEqual(
            self.client.post(f"/api/v1/receipts/{rec['id']}/post", headers=store_h).status_code, 200
        )

        # Request 50 kg -> submit -> approve
        req = self.client.post(
            '/api/v1/requests',
            headers=mech_h,
            json={'number': 'Q-SHORT-1', 'lines': [{'material_id': mats['ROD'], 'quantity': '50.000'}]},
        ).json()
        req_id = req['request_id']
        self.client.post(f'/api/v1/requests/{req_id}/submit', headers=mech_h)
        self.client.post(f'/api/v1/requests/{req_id}/approve', headers=head_h)

        # Post issue fails with W0001 (409), request remains APPROVED
        issue_fail = self.client.post(f'/api/v1/requests/{req_id}/issue', headers=store_h)
        self.assertEqual(issue_fail.status_code, 409)
        self.assertEqual(issue_fail.json()['error']['code'], 'INSUFFICIENT_STOCK')
        self.assertEqual(issue_fail.json()['error']['sqlstate'], 'W0001')

        req_after = self.client.get(f'/api/v1/requests/{req_id}', headers=head_h).json()
        self.assertEqual(req_after['status'], 'APPROVED')
        self.assertIsNone(req_after['issue_id'])
        self.assertEqual(discrepancies(self.owner), [])

        # Confirm 404 only when object is genuinely missing
        missing_rec = self.client.post('/api/v1/receipts/999999/post', headers=store_h)
        self.assertEqual(missing_rec.status_code, 404)
        self.assertEqual(missing_rec.json()['error']['code'], 'NOT_FOUND')

        missing_req = self.client.post('/api/v1/requests/999999/issue', headers=store_h)
        self.assertEqual(missing_req.status_code, 404)
        self.assertEqual(missing_req.json()['error']['code'], 'NOT_FOUND')

    def test_csv_import_multiline_and_atomic_rollback(self):
        store_h = self._login('storekeeper')

        # 1. Valid multi-document CSV succeeds
        csv_multi = (REPO_ROOT / 'examples' / 'receipts_multiline.csv').read_bytes()
        ok = self.client.post(
            '/api/v1/imports/receipts-csv',
            headers=store_h,
            files={'file': ('receipts_multiline.csv', csv_multi, 'text/csv')},
        )
        self.assertEqual(ok.status_code, 201, ok.text)
        body = ok.json()
        self.assertEqual(body['created_receipts'], 2)
        self.assertEqual(body['created_lines'], 3)
        self.assertEqual([(r['number'], r['status'], r['line_count']) for r in body['receipts']], [
            ('R-BATCH-001', 'DRAFT', 2),
            ('R-BATCH-002', 'DRAFT', 1),
        ])

        # 2. Re-uploading duplicate receipt_number rolls back whole batch (even new number R-NEW-999!)
        dup_csv = (
            'receipt_number,sku,location_address,quantity\n'
            'R-NEW-999,ROD,А-02-03,10.000\n'
            'R-BATCH-001,ROD,А-02-03,5.000\n'
        ).encode('utf-8')
        dup = self.client.post(
            '/api/v1/imports/receipts-csv',
            headers=store_h,
            files={'file': ('dup.csv', dup_csv, 'text/csv')},
        )
        self.assertEqual(dup.status_code, 409, dup.text)
        self.assertEqual(dup.json()['error']['code'], 'CSV_DUPLICATE_RECEIPT_NUMBER')
        self.assertEqual(dup.json()['error']['details'][0]['row'], 3)
        self.assertEqual(dup.json()['error']['details'][0]['field'], 'receipt_number')
        # Ensure R-NEW-999 was rolled back!
        self.assertIsNone(
            self.owner.execute("SELECT 1 FROM receipts WHERE number = 'R-NEW-999'").fetchone()
        )

        # 3. Invalid quantity (>3 decimal places, no hidden rounding) & unknown SKU roll back whole batch
        bad_csv = (
            'receipt_number,sku,location_address,quantity\n'
            'R-ROLLBACK-1,ROD,А-02-03,12.500\n'
            'R-ROLLBACK-2,ROD,А-02-03,1.2345\n'
            'R-ROLLBACK-3,NO_SUCH_SKU,А-02-03,5\n'
            'R-ROLLBACK-4,ROD,NO_SUCH_LOC,-2\n'
        ).encode('utf-8')
        bad = self.client.post(
            '/api/v1/imports/receipts-csv',
            headers=store_h,
            files={'file': ('bad.csv', bad_csv, 'text/csv')},
        )
        self.assertEqual(bad.status_code, 422, bad.text)
        self.assertEqual(bad.json()['error']['code'], 'CSV_VALIDATION_ERROR')
        error_pairs = {(e['row'], e['field']) for e in bad.json()['error']['details']}
        self.assertIn((3, 'quantity'), error_pairs)
        self.assertIn((4, 'sku'), error_pairs)
        self.assertIn((5, 'quantity'), error_pairs)
        # Ensure NONE of the rows were inserted!
        self.assertEqual(
            self.owner.execute("SELECT count(*) AS n FROM receipts WHERE number LIKE 'R-ROLLBACK-%'").fetchone()['n'],
            0,
        )

        # 4. Rejects bad header and invalid UTF-8
        bad_hdr = self.client.post(
            '/api/v1/imports/receipts-csv',
            headers=store_h,
            files={'file': ('bad_hdr.csv', b'a,b,c\n1,2,3\n', 'text/csv')},
        )
        self.assertEqual(bad_hdr.status_code, 422)
        self.assertEqual(bad_hdr.json()['error']['code'], 'CSV_INVALID_HEADER')

        bad_enc = self.client.post(
            '/api/v1/imports/receipts-csv',
            headers=store_h,
            files={'file': ('bad_enc.csv', b'\xff\xfe\x00\x01', 'text/csv')},
        )
        self.assertEqual(bad_enc.status_code, 422)
        self.assertEqual(bad_enc.json()['error']['code'], 'CSV_INVALID_ENCODING')

    def test_reject_transition_and_invalid_transfers(self):
        store_h = self._login('storekeeper')
        mech_h = self._login('shop_mech')
        head_h = self._login('head')

        mats = {m['sku']: m['id'] for m in self.client.get('/api/v1/materials', headers=store_h).json()}
        locs = {l['address']: l['id'] for l in self.client.get('/api/v1/locations', headers=store_h).json()}

        # Create request -> cannot approve directly from DRAFT (W0002 -> 409)
        req = self.client.post(
            '/api/v1/requests',
            headers=mech_h,
            json={'number': 'Q-REJ-1', 'lines': [{'material_id': mats['ROD'], 'quantity': '5.000'}]},
        ).json()
        req_id = req['request_id']

        bad_approve = self.client.post(f'/api/v1/requests/{req_id}/approve', headers=head_h)
        self.assertEqual(bad_approve.status_code, 409)
        self.assertEqual(bad_approve.json()['error']['sqlstate'], 'W0002')

        # Submit -> Reject -> cannot approve after reject
        self.assertEqual(
            self.client.post(f'/api/v1/requests/{req_id}/submit', headers=mech_h).status_code, 200
        )
        rej = self.client.post(f'/api/v1/requests/{req_id}/reject', headers=head_h)
        self.assertEqual(rej.status_code, 200, rej.text)
        self.assertEqual(rej.json()['status'], 'REJECTED')
        self.assertIsNotNone(rej.json()['rejected_at'])
        self.assertEqual(
            self.client.post(f'/api/v1/requests/{req_id}/approve', headers=head_h).status_code, 409
        )

        # Invalid transfers: unknown lot -> W0005 (422), >3 decimals -> 422
        unknown_lot = self.client.post(
            '/api/v1/transfers',
            headers=store_h,
            json={
                'lot_id': 99999,
                'from_location_id': locs['А-02-03'],
                'to_location_id': locs['Б-02-03'],
                'quantity': '1.000',
            },
        )
        self.assertEqual(unknown_lot.status_code, 422)
        self.assertEqual(unknown_lot.json()['error']['sqlstate'], 'W0005')

        bad_qty = self.client.post(
            '/api/v1/transfers',
            headers=store_h,
            json={
                'lot_id': 1,
                'from_location_id': locs['А-02-03'],
                'to_location_id': locs['Б-02-03'],
                'quantity': '1.0005',
            },
        )
        self.assertEqual(bad_qty.status_code, 422)


class ApiReportsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = connect()
        cls.addClassCleanup(cls.owner.close)
        cls.schema = f'warehouse_rep_test_{uuid4().hex}'
        migrate(cls.owner, cls.schema)
        cls.addClassCleanup(
            cls.owner.execute,
            sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(cls.schema)),
        )
        set_schema(cls.owner, cls.schema)
        load(cls.owner, control(), legacy=False)
        with cls.owner.transaction():
            with patch.dict(os.environ, {"WAREHOUSE_DEMO_PASSWORD": DEMO_PASSWORD}):
                seed_users(cls.owner)

        api_dsn = os.environ.get('WAREHOUSE_API_DSN') or os.environ.get('WAREHOUSE_DSN', '')
        if os.environ.get('WAREHOUSE_API_DSN'):
            _grant_api_role(cls.owner, cls.schema, api_dsn)

        app = create_app(_build_settings(cls.schema, api_dsn))
        cls.client = TestClient(app)
        cls.client.__enter__()
        cls.addClassCleanup(cls.client.__exit__, None, None, None)

        resp = cls.client.post(
            '/api/v1/auth/login',
            json={'username': 'head', 'password': DEMO_PASSWORD},
        )
        assert resp.status_code == 200, resp.text
        cls.head_headers = {'Authorization': f"Bearer {resp.json()['access_token']}"}

    def test_all_eight_reports_and_decimal_json_types(self):
        # 1. stock_by_sku
        r1 = self.client.get('/api/v1/reports/stock-by-sku?sku=ROD', headers=self.head_headers)
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(len(d1), 1)
        self.assertEqual(d1[0]['address'], 'Б-02-03')
        self.assertEqual(d1[0]['quantity'], '30.000')
        self.assertIsInstance(d1[0]['quantity'], str)
        self.assertIsInstance(d1[0]['lot_id'], int)
        # Empty case
        self.assertEqual(
            self.client.get('/api/v1/reports/stock-by-sku?sku=MISSING', headers=self.head_headers).json(),
            [],
        )

        # 2. below_min_stock
        r2 = self.client.get('/api/v1/reports/below-min-stock', headers=self.head_headers)
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual([(x['sku'], x['quantity'], x['min_stock'], x['shortage']) for x in d2], [
            ('SHEET', '0.000', '2.000', '2.000'),
            ('WIRE', '0', '5.000', '5.000'),
        ])
        self.assertTrue(all(isinstance(x['shortage'], str) and isinstance(x['quantity'], str) for x in d2))

        # 3. approved_queue
        r3 = self.client.get('/api/v1/reports/approved-queue', headers=self.head_headers)
        self.assertEqual(r3.status_code, 200)
        d3 = r3.json()
        self.assertEqual(len(d3), 1)
        self.assertEqual(d3[0]['request_number'], 'Q-0000003')
        self.assertEqual(d3[0]['line_count'], 2)
        self.assertIsInstance(d3[0]['line_count'], int)

        # 4. aged_lots
        r4 = self.client.get(
            '/api/v1/reports/aged-lots',
            params={'sku': 'ROD', 'days': 30, 'as_of': '2025-02-14T10:00:00+03:00'},
            headers=self.head_headers,
        )
        self.assertEqual(r4.status_code, 200, r4.text)
        self.assertEqual([x['lot_id'] for x in r4.json()], [1])

        # 5. consumption_by_shop
        r5 = self.client.get(
            '/api/v1/reports/consumption-by-shop',
            params={
                'sku': 'ROD',
                'start': BASE.isoformat(),
                'end': '2025-02-05T10:00:00+03:00',
            },
            headers=self.head_headers,
        )
        self.assertEqual(r5.status_code, 200, r5.text)
        d5 = r5.json()
        self.assertEqual(d5, [{
            'shop_code': 'MECH',
            'shop_name': 'Механический цех',
            'quantity': '70.000',
            'unit': 'kg',
            'issue_count': 1,
        }])

        # 6. lot_location_history (with open bounds & bounded window)
        r6 = self.client.get(
            '/api/v1/reports/lot-location-history',
            params={'lot_id': 1, 'location_id': 1},
            headers=self.head_headers,
        )
        self.assertEqual(r6.status_code, 200, r6.text)
        self.assertEqual(
            [(x['movement_id'], x['balance_after']) for x in r6.json()],
            [(1, '100.000'), (2, '60.000'), (3, '0.000')],
        )

        # 7. monthly_consumption (check null preservation and Decimal strings)
        r7 = self.client.get(
            '/api/v1/reports/monthly-consumption',
            params={'sku': 'ROD', 'month_from': '2025-01-01', 'month_to': '2025-04-01'},
            headers=self.head_headers,
        )
        self.assertEqual(r7.status_code, 200, r7.text)
        d7 = r7.json()
        self.assertEqual(len(d7), 3)
        self.assertEqual(d7[0]['month'], '2025-01-01')
        self.assertEqual(d7[0]['quantity'], '70.000')
        self.assertIsNone(d7[0]['previous_quantity'])
        self.assertIsNone(d7[0]['change_quantity'])
        self.assertIsNone(d7[0]['change_pct'])
        self.assertEqual(d7[1]['change_pct'], '-100.00')
        self.assertIsNone(d7[2]['change_pct'])

        # 8. shop_fulfillment
        r8 = self.client.get(
            '/api/v1/reports/shop-fulfillment',
            params={
                'start': BASE.isoformat(),
                'end': '2025-03-10T10:00:00+03:00',
            },
            headers=self.head_headers,
        )
        self.assertEqual(r8.status_code, 200, r8.text)
        d8 = r8.json()
        self.assertEqual(
            [(x['shop_code'], x['request_count'], x['fulfilled_count'], x['fulfillment_pct'], x['fulfillment_rank']) for x in d8],
            [('MECH', 2, 1, '50.00', 1), ('ASM', 3, 1, '33.33', 2)],
        )

    def test_report_parameter_validation(self):
        # Inverted half-open interval
        bad_interval = self.client.get(
            '/api/v1/reports/shop-fulfillment',
            params={'start': '2025-02-01T00:00:00+03:00', 'end': '2025-02-01T00:00:00+03:00'},
            headers=self.head_headers,
        )
        self.assertEqual(bad_interval.status_code, 422)

        # Naive datetime (no timezone offset)
        naive_dt = self.client.get(
            '/api/v1/reports/aged-lots',
            params={'sku': 'ROD', 'days': 10, 'as_of': '2025-02-01T00:00:00'},
            headers=self.head_headers,
        )
        self.assertEqual(naive_dt.status_code, 422)

        # Negative days
        neg_days = self.client.get(
            '/api/v1/reports/aged-lots',
            params={'sku': 'ROD', 'days': -1, 'as_of': '2025-02-01T00:00:00+03:00'},
            headers=self.head_headers,
        )
        self.assertEqual(neg_days.status_code, 422)

        # Month not 1st day
        bad_month = self.client.get(
            '/api/v1/reports/monthly-consumption',
            params={'month_from': '2025-01-15', 'month_to': '2025-02-01'},
            headers=self.head_headers,
        )
        self.assertEqual(bad_month.status_code, 422)
        self.assertEqual(bad_month.json()['error']['code'], 'INVALID_MONTH_BOUNDARY')

    def test_daily_consumption_before_and_after_refresh(self):
        # Before first refresh: as_of is NULL, API must return documented uninitialized response
        before = self.client.get('/api/v1/reports/daily-consumption', headers=self.head_headers)
        self.assertEqual(before.status_code, 200, before.text)
        b_body = before.json()
        self.assertFalse(b_body['initialized'])
        self.assertIsNone(b_body['as_of'])
        self.assertEqual(b_body['items'], [])
        self.assertTrue(b_body['message'])

        # Owner runs refresh
        self.owner.execute(read_sql('maintenance', 'refresh_daily_consumption'))

        # After refresh: returns as_of and snapshot rows
        after = self.client.get('/api/v1/reports/daily-consumption?sku=ROD', headers=self.head_headers)
        self.assertEqual(after.status_code, 200, after.text)
        a_body = after.json()
        self.assertTrue(a_body['initialized'])
        self.assertIsNotNone(a_body['as_of'])
        parsed_as_of = datetime.fromisoformat(a_body['as_of'])
        self.assertIsNotNone(parsed_as_of.tzinfo)
        self.assertEqual(len(a_body['items']), 1)
        self.assertEqual(a_body['items'][0]['sku'], 'ROD')
        self.assertEqual(a_body['items'][0]['shop_code'], 'MECH')
        self.assertEqual(a_body['items'][0]['quantity'], '70.000')
        self.assertIsInstance(a_body['items'][0]['quantity'], str)
        self.assertEqual(a_body['items'][0]['issue_count'], 1)


if __name__ == '__main__':
    unittest.main()
