"""Idempotent owner-role CLI for seeding demo catalogs and application users."""
from __future__ import annotations

import argparse
import json
import os

from warehouse_db.db import connect, set_schema

from .security import hash_password


def default_demo_users() -> list[dict[str, str | None]]:
    default_pw = os.environ.get('WAREHOUSE_DEMO_PASSWORD', 'DemoPass123!')
    return [
        {
            'username': 'storekeeper',
            'password': os.environ.get('WAREHOUSE_DEMO_STOREKEEPER_PASSWORD', default_pw),
            'full_name': 'Иванов Пётр Сергеевич (Кладовщик)',
            'role': 'STOREKEEPER',
            'shop_code': None,
        },
        {
            'username': 'head',
            'password': os.environ.get('WAREHOUSE_DEMO_HEAD_PASSWORD', default_pw),
            'full_name': 'Смирнова Елена Викторовна (Начальник склада)',
            'role': 'WAREHOUSE_HEAD',
            'shop_code': None,
        },
        {
            'username': 'analyst',
            'password': os.environ.get('WAREHOUSE_DEMO_ANALYST_PASSWORD', default_pw),
            'full_name': 'Козлов Алексей Дмитриевич (Аналитик)',
            'role': 'ANALYST',
            'shop_code': None,
        },
        {
            'username': 'shop_mech',
            'password': os.environ.get('WAREHOUSE_DEMO_SHOP_MECH_PASSWORD', default_pw),
            'full_name': 'Петров Дмитрий Игоревич (Механический цех)',
            'role': 'SHOP_EMPLOYEE',
            'shop_code': 'MECH',
        },
        {
            'username': 'shop_asm',
            'password': os.environ.get('WAREHOUSE_DEMO_SHOP_ASM_PASSWORD', default_pw),
            'full_name': 'Соколов Андрей Николаевич (Сборочный цех)',
            'role': 'SHOP_EMPLOYEE',
            'shop_code': 'ASM',
        },
    ]


def seed_catalogs(conn) -> dict[str, int]:
    """Idempotently ensure base reference data exists for live warehouse operation."""
    inserted = {'material_categories': 0, 'units': 0, 'materials': 0, 'shops': 0, 'locations': 0}

    cur = conn.execute(
        '''
        INSERT INTO material_categories (code, name)
        VALUES ('MET', 'Металлы')
        ON CONFLICT (code) DO NOTHING
        '''
    )
    inserted['material_categories'] += cur.rowcount

    cur = conn.execute(
        '''
        INSERT INTO units (code, name)
        VALUES ('kg', 'Килограмм')
        ON CONFLICT (code) DO NOTHING
        '''
    )
    inserted['units'] += cur.rowcount

    cat_id = conn.execute("SELECT id FROM material_categories WHERE code = 'MET'").fetchone()['id']
    unit_id = conn.execute("SELECT id FROM units WHERE code = 'kg'").fetchone()['id']

    for sku, name, min_stock in (
        ('ROD', 'Пруток', '0.000'),
        ('SHEET', 'Лист стальной', '2.000'),
        ('WIRE', 'Проволока', '5.000'),
    ):
        cur = conn.execute(
            '''
            INSERT INTO materials (sku, name, category_id, unit_id, min_stock)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (sku) DO NOTHING
            ''',
            (sku, name, cat_id, unit_id, min_stock),
        )
        inserted['materials'] += cur.rowcount

    for code, name in (
        ('MECH', 'Механический цех'),
        ('ASM', 'Сборочный цех'),
    ):
        cur = conn.execute(
            '''
            INSERT INTO shops (code, name)
            VALUES (%s, %s)
            ON CONFLICT (code) DO NOTHING
            ''',
            (code, name),
        )
        inserted['shops'] += cur.rowcount

    for address in ('А-02-03', 'Б-02-03'):
        cur = conn.execute(
            '''
            INSERT INTO locations (address)
            VALUES (%s)
            ON CONFLICT (address) DO NOTHING
            ''',
            (address,),
        )
        inserted['locations'] += cur.rowcount

    return inserted


def seed_users(conn, users: list[dict[str, str | None]] | None = None) -> int:
    """Idempotently create application users with scrypt password hashes."""
    created = 0
    for spec in users or default_demo_users():
        shop_id = None
        if spec['shop_code'] is not None:
            row = conn.execute(
                'SELECT id FROM shops WHERE code = %s', (spec['shop_code'],)
            ).fetchone()
            if row is None:
                continue
            shop_id = row['id']
        cur = conn.execute(
            '''
            INSERT INTO app_users (username, password_hash, full_name, role, shop_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (username) DO NOTHING
            ''',
            (
                spec['username'],
                hash_password(str(spec['password'])),
                spec['full_name'],
                spec['role'],
                shop_id,
            ),
        )
        created += cur.rowcount
    return created


def main() -> int:
    parser = argparse.ArgumentParser(description='Seed demo catalogs and users (owner role)')
    parser.add_argument('--schema', default=os.environ.get('WAREHOUSE_SCHEMA', 'warehouse'))
    parser.add_argument(
        '--users-only',
        action='store_true',
        help='Only seed app_users (useful for existing warehouse_fixture_* schemas)',
    )
    args = parser.parse_args()

    with connect() as conn:
        set_schema(conn, args.schema)
        with conn.transaction():
            catalog_counts = {} if args.users_only else seed_catalogs(conn)
            users_created = seed_users(conn)

    print(json.dumps({'schema': args.schema, 'catalogs_inserted': catalog_counts, 'users_inserted': users_created}, indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
