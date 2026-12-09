from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from psycopg import Connection, errors, sql

from ..db import Database
from ..errors import ApiError
from ..schemas import (
    LocationItem,
    LocationWrite,
    MaterialCreate,
    MaterialItem,
    MaterialUpdate,
    ShopItem,
    ShopWrite,
    StockBalanceItem,
)
from ..security import AuthenticatedUser, Role, get_current_user, get_db, require_roles

from .collections import CollectionQuery

router = APIRouter(prefix='/api/v1', tags=['Справочники и остатки'])


MATERIAL_SELECT = '''
    SELECT m.id, m.sku, m.name,
           c.id AS category_id, c.code AS category_code, c.name AS category_name,
           u.id AS unit_id, u.code AS unit_code, u.name AS unit_name,
           m.is_active, m.min_stock
    FROM materials m
    JOIN material_categories c ON c.id = m.category_id
    JOIN units u ON u.id = m.unit_id
'''


@router.get('/materials', response_model=list[MaterialItem], summary='Список материалов')
def list_materials(
    sku: str | None = Query(default=None, description='Точный фильтр по артикулу SKU'),
    is_active: bool | None = Query(default=None, description='Фильтр активности материала'),
    q: str | None = Query(default=None, description='Поиск по подстроке в SKU или названии'),
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
    page: CollectionQuery = Depends(),
) -> list[MaterialItem]:
    clauses: list[str] = []
    params: dict[str, object] = {}
    if sku is not None:
        clauses.append('m.sku = %(sku)s')
        params['sku'] = sku
    if is_active is not None:
        clauses.append('m.is_active = %(is_active)s')
        params['is_active'] = is_active
    if q is not None and q.strip():
        clauses.append('(m.sku ILIKE %(pattern)s OR m.name ILIKE %(pattern)s)')
        params['pattern'] = f'%{q.strip()}%'

    page_sql = page.sql({'id': 'm.id', 'sku': 'm.sku', 'name': 'm.name', 'min_stock': 'm.min_stock'}, 'sku', 'm.id')
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'''
        {MATERIAL_SELECT}
        {where_sql}
        {page_sql}
    '''
    with db.connection() as conn:
        rows = conn.execute(query, {**params, **page.params()}).fetchall()
    return [MaterialItem.model_validate(r) for r in rows]


@router.get('/locations', response_model=list[LocationItem], summary='Список складских ячеек')
def list_locations(
    is_active: bool | None = Query(default=None, description='Фильтр активности ячейки'),
    address: str | None = Query(default=None, description='Точный фильтр по адресу ячейки'),
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
    page: CollectionQuery = Depends(),
) -> list[LocationItem]:
    clauses: list[str] = []
    params: dict[str, object] = {}
    if is_active is not None:
        clauses.append('is_active = %(is_active)s')
        params['is_active'] = is_active
    if address is not None:
        clauses.append('address = %(address)s')
        params['address'] = address

    page_sql = page.sql({'id': 'id', 'address': 'address', 'is_active': 'is_active'}, 'address', 'id')
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'SELECT id, address, is_active FROM locations {where_sql} {page_sql}'
    with db.connection() as conn:
        rows = conn.execute(query, {**params, **page.params()}).fetchall()
    return [LocationItem.model_validate(r) for r in rows]


@router.get('/shops', response_model=list[ShopItem], summary='Список цехов')
def list_shops(
    shop_id: int | None = Query(default=None, gt=0),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
    page: CollectionQuery = Depends(),
) -> list[ShopItem]:
    page_sql = page.sql({'id': 'id', 'code': 'code', 'name': 'name'}, 'code', 'id')
    where_sql = 'WHERE id = %(shop_id)s' if shop_id is not None else ''
    params = {'shop_id': shop_id, **page.params()}
    if user.role == Role.SHOP_EMPLOYEE:
        where_sql += (' AND ' if where_sql else 'WHERE ') + 'id = %(own_shop_id)s'
        params['own_shop_id'] = user.shop_id
    with db.connection() as conn:
        rows = conn.execute(
            f'SELECT id, code, name FROM shops {where_sql} {page_sql}',
            params,
        ).fetchall()
    return [ShopItem.model_validate(r) for r in rows]


@router.get('/stock', response_model=list[StockBalanceItem], summary='Текущие остатки по ячейкам и партиям')
def list_stock(
    sku: str | None = Query(default=None, description='Фильтр по артикулу материала'),
    location_id: int | None = Query(default=None, gt=0, description='Фильтр по ID ячейки'),
    lot_id: int | None = Query(default=None, gt=0, description='Фильтр по ID партии'),
    positive_only: bool = Query(default=True, description='Показывать только положительные остатки'),
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
    page: CollectionQuery = Depends(),
) -> list[StockBalanceItem]:
    clauses: list[str] = []
    params: dict[str, object] = {}
    if positive_only:
        clauses.append('quantity > 0')
    if sku is not None:
        clauses.append('sku = %(sku)s')
        params['sku'] = sku
    if location_id is not None:
        clauses.append('location_id = %(location_id)s')
        params['location_id'] = location_id
    if lot_id is not None:
        clauses.append('lot_id = %(lot_id)s')
        params['lot_id'] = lot_id

    page_sql = page.sql(
        {'sku': 'sku', 'address': 'address', 'received_at': 'received_at', 'quantity': 'quantity', 'lot_id': 'lot_id'},
        'sku', 'sku', 'address', 'received_at', 'lot_id', 'location_id',
    )
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'''
        SELECT location_id, address, material_id, sku, material_name,
               lot_id, received_at, quantity, unit
        FROM v_stock_by_location
        {where_sql}
        {page_sql}
    '''
    with db.connection() as conn:
        rows = conn.execute(query, {**params, **page.params()}).fetchall()
    return [StockBalanceItem.model_validate(r) for r in rows]


def _get_catalog_item(conn: Connection, query: str, item_id: int) -> dict:
    item = conn.execute(query, (item_id,)).fetchone()
    if item is None:
        raise ApiError(status_code=404, code='NOT_FOUND', message='Запись справочника не найдена.')
    return item


def _delete_catalog_item(db: Database, table: str, item_id: int) -> None:
    def delete(conn: Connection) -> None:
        query = sql.SQL('DELETE FROM {} WHERE id = %s RETURNING id').format(sql.Identifier(table))
        if conn.execute(query, (item_id,)).fetchone() is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Запись справочника не найдена.')

    try:
        db.run_tx(delete)
    except errors.ForeignKeyViolation as exc:
        raise ApiError(
            status_code=409,
            code='RESOURCE_IN_USE',
            message='Запись используется в других данных склада.',
            sqlstate=exc.sqlstate,
        ) from exc


MATERIAL_BY_ID = MATERIAL_SELECT + " WHERE m.id = %s"


@router.get('/materials/{material_id}', response_model=MaterialItem)
def get_material(
    material_id: int,
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    with db.connection() as conn:
        return _get_catalog_item(conn, MATERIAL_BY_ID, material_id)


@router.post('/materials', response_model=MaterialItem, status_code=status.HTTP_201_CREATED)
def create_material(
    payload: MaterialCreate,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> dict:
    def create(conn: Connection) -> dict:
        item = conn.execute(
            '''
            INSERT INTO materials(sku, name, category_id, unit_id, min_stock, is_active)
            VALUES (%(sku)s, %(name)s, %(category_id)s, %(unit_id)s, %(min_stock)s, %(is_active)s)
            RETURNING id
            ''',
            payload.model_dump(),
        ).fetchone()
        return _get_catalog_item(conn, MATERIAL_BY_ID, item['id'])

    return db.run_tx(create)


@router.put('/materials/{material_id}', response_model=MaterialItem)
def update_material(
    material_id: int,
    payload: MaterialUpdate,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> dict:
    def update(conn: Connection) -> dict:
        conn.execute(
            '''
            UPDATE materials
            SET sku = %(sku)s, name = %(name)s, category_id = %(category_id)s,
                min_stock = %(min_stock)s, is_active = %(is_active)s
            WHERE id = %(id)s
            ''',
            {**payload.model_dump(), 'id': material_id},
        )
        return _get_catalog_item(conn, MATERIAL_BY_ID, material_id)

    return db.run_tx(update)


@router.delete('/materials/{material_id}', status_code=status.HTTP_204_NO_CONTENT)
def delete_material(
    material_id: int,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> None:
    _delete_catalog_item(db, 'materials', material_id)


LOCATION_BY_ID = 'SELECT id, address, is_active FROM locations WHERE id = %s'


@router.get('/locations/{location_id}', response_model=LocationItem)
def get_location(
    location_id: int,
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    with db.connection() as conn:
        return _get_catalog_item(conn, LOCATION_BY_ID, location_id)


@router.post('/locations', response_model=LocationItem, status_code=status.HTTP_201_CREATED)
def create_location(
    payload: LocationWrite,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> dict:
    def create(conn: Connection) -> dict:
        item = conn.execute(
            'INSERT INTO locations(address,is_active) VALUES (%(address)s,%(is_active)s) RETURNING id',
            payload.model_dump(),
        ).fetchone()
        return _get_catalog_item(conn, LOCATION_BY_ID, item['id'])

    return db.run_tx(create)


@router.put('/locations/{location_id}', response_model=LocationItem)
def update_location(
    location_id: int,
    payload: LocationWrite,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> dict:
    def update(conn: Connection) -> dict:
        conn.execute(
            'UPDATE locations SET address=%(address)s,is_active=%(is_active)s WHERE id=%(id)s',
            {**payload.model_dump(), 'id': location_id},
        )
        return _get_catalog_item(conn, LOCATION_BY_ID, location_id)

    return db.run_tx(update)


@router.delete('/locations/{location_id}', status_code=status.HTTP_204_NO_CONTENT)
def delete_location(
    location_id: int,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> None:
    _delete_catalog_item(db, 'locations', location_id)


SHOP_BY_ID = 'SELECT id, code, name FROM shops WHERE id = %s'


@router.get('/shops/{shop_id}', response_model=ShopItem)
def get_shop(
    shop_id: int,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    if user.role == Role.SHOP_EMPLOYEE and user.shop_id != shop_id:
        raise ApiError(status_code=403, code='SHOP_ACCESS_DENIED', message='Доступ к чужому цеху запрещён.')
    with db.connection() as conn:
        return _get_catalog_item(conn, SHOP_BY_ID, shop_id)


@router.post('/shops', response_model=ShopItem, status_code=status.HTTP_201_CREATED)
def create_shop(
    payload: ShopWrite,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> dict:
    def create(conn: Connection) -> dict:
        item = conn.execute(
            'INSERT INTO shops(code,name) VALUES (%(code)s,%(name)s) RETURNING id',
            payload.model_dump(),
        ).fetchone()
        return _get_catalog_item(conn, SHOP_BY_ID, item['id'])

    return db.run_tx(create)


@router.put('/shops/{shop_id}', response_model=ShopItem)
def update_shop(
    shop_id: int,
    payload: ShopWrite,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> dict:
    def update(conn: Connection) -> dict:
        conn.execute(
            'UPDATE shops SET code=%(code)s,name=%(name)s WHERE id=%(id)s',
            {**payload.model_dump(), 'id': shop_id},
        )
        return _get_catalog_item(conn, SHOP_BY_ID, shop_id)

    return db.run_tx(update)


@router.delete('/shops/{shop_id}', status_code=status.HTTP_204_NO_CONTENT)
def delete_shop(
    shop_id: int,
    _user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> None:
    _delete_catalog_item(db, 'shops', shop_id)
