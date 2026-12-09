from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from ..db import Database
from ..schemas import LocationItem, MaterialItem, ShopItem, StockBalanceItem
from ..security import AuthenticatedUser, Role, get_current_user, get_db

router = APIRouter(prefix='/api/v1', tags=['Справочники и остатки'])


@router.get('/materials', response_model=list[MaterialItem], summary='Список материалов')
def list_materials(
    sku: str | None = Query(default=None, description='Точный фильтр по артикулу SKU'),
    is_active: bool | None = Query(default=None, description='Фильтр активности материала'),
    q: str | None = Query(default=None, description='Поиск по подстроке в SKU или названии'),
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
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

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'''
        SELECT m.id, m.sku, m.name,
               c.id AS category_id, c.code AS category_code, c.name AS category_name,
               u.id AS unit_id, u.code AS unit_code, u.name AS unit_name,
               m.is_active, m.min_stock
        FROM materials m
        JOIN material_categories c ON c.id = m.category_id
        JOIN units u ON u.id = m.unit_id
        {where_sql}
        ORDER BY m.sku, m.id
    '''
    with db.connection() as conn:
        rows = conn.execute(query, params or None).fetchall()
    return [MaterialItem.model_validate(r) for r in rows]


@router.get('/locations', response_model=list[LocationItem], summary='Список складских ячеек')
def list_locations(
    is_active: bool | None = Query(default=None, description='Фильтр активности ячейки'),
    address: str | None = Query(default=None, description='Точный фильтр по адресу ячейки'),
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[LocationItem]:
    clauses: list[str] = []
    params: dict[str, object] = {}
    if is_active is not None:
        clauses.append('is_active = %(is_active)s')
        params['is_active'] = is_active
    if address is not None:
        clauses.append('address = %(address)s')
        params['address'] = address

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'SELECT id, address, is_active FROM locations {where_sql} ORDER BY address, id'
    with db.connection() as conn:
        rows = conn.execute(query, params or None).fetchall()
    return [LocationItem.model_validate(r) for r in rows]


@router.get('/shops', response_model=list[ShopItem], summary='Список цехов')
def list_shops(
    user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[ShopItem]:
    with db.connection() as conn:
        if user.role == Role.SHOP_EMPLOYEE:
            rows = conn.execute(
                'SELECT id, code, name FROM shops WHERE id = %s ORDER BY code, id',
                (user.shop_id,),
            ).fetchall()
        else:
            rows = conn.execute('SELECT id, code, name FROM shops ORDER BY code, id').fetchall()
    return [ShopItem.model_validate(r) for r in rows]


@router.get('/stock', response_model=list[StockBalanceItem], summary='Текущие остатки по ячейкам и партиям')
def list_stock(
    sku: str | None = Query(default=None, description='Фильтр по артикулу материала'),
    location_id: int | None = Query(default=None, gt=0, description='Фильтр по ID ячейки'),
    lot_id: int | None = Query(default=None, gt=0, description='Фильтр по ID партии'),
    positive_only: bool = Query(default=True, description='Показывать только положительные остатки'),
    _user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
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

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'''
        SELECT location_id, address, material_id, sku, material_name,
               lot_id, received_at, quantity, unit
        FROM v_stock_by_location
        {where_sql}
        ORDER BY sku, address, received_at, lot_id
    '''
    with db.connection() as conn:
        rows = conn.execute(query, params or None).fetchall()
    return [StockBalanceItem.model_validate(r) for r in rows]
