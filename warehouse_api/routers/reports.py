from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, Query
import psycopg

from warehouse_db.db import read_sql

from ..db import Database
from ..errors import ApiError, map_pg_error
from ..schemas import (
    AgedLotsRow,
    ApprovedQueueRow,
    BelowMinStockRow,
    ConsumptionByShopRow,
    DailyConsumptionResponse,
    DailyConsumptionRow,
    LotLocationHistoryRow,
    MonthlyConsumptionRow,
    ShopFulfillmentRow,
    StockBySkuRow,
)
from ..security import AuthenticatedUser, Role, get_db, require_roles

router = APIRouter(prefix='/api/v1/reports', tags=['Аналитика и отчёты'])

OPERATIONAL_REPORT_ROLES = (Role.STOREKEEPER, Role.WAREHOUSE_HEAD, Role.ANALYST)
ANALYTICAL_REPORT_ROLES = (Role.WAREHOUSE_HEAD, Role.ANALYST)


def _check_tz_aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ApiError(
            status_code=422,
            code='VALIDATION_ERROR',
            message=f'Параметр {field} должен содержать смещение часового пояса (ISO 8601).',
            details=[{'field': field, 'message': 'Требуется timestamptz со смещением'}],
        )
    return value


def _check_half_open_interval(start: datetime, end: datetime) -> None:
    _check_tz_aware(start, 'start')
    _check_tz_aware(end, 'end')
    if not (start < end):
        raise ApiError(
            status_code=422,
            code='INVALID_INTERVAL',
            message='Полуоткрытый интервал [start, end) требует строгого неравенства start < end.',
            details=[{'field': 'start,end', 'message': 'start должно быть строго меньше end'}],
        )


@router.get(
    '/stock-by-sku',
    response_model=list[StockBySkuRow],
    summary='Отчёт 1: Остатки по артикулу (stock_by_sku)',
)
def report_stock_by_sku(
    sku: str = Query(..., min_length=1, description='Артикул материала'),
    _user: AuthenticatedUser = Depends(require_roles(*OPERATIONAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[StockBySkuRow]:
    query = read_sql('reports', 'stock_by_sku')
    try:
        with db.connection() as conn:
            rows = conn.execute(query, {'sku': sku}).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [StockBySkuRow.model_validate(r) for r in rows]


@router.get(
    '/below-min-stock',
    response_model=list[BelowMinStockRow],
    summary='Отчёт 2: Материалы ниже минимального остатка (below_min_stock)',
)
def report_below_min_stock(
    _user: AuthenticatedUser = Depends(require_roles(*OPERATIONAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[BelowMinStockRow]:
    query = read_sql('reports', 'below_min_stock')
    try:
        with db.connection() as conn:
            rows = conn.execute(query).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [BelowMinStockRow.model_validate(r) for r in rows]


@router.get(
    '/approved-queue',
    response_model=list[ApprovedQueueRow],
    summary='Отчёт 3: Очередь согласованных заявок на отпуск (approved_queue)',
)
def report_approved_queue(
    _user: AuthenticatedUser = Depends(require_roles(*OPERATIONAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[ApprovedQueueRow]:
    query = read_sql('reports', 'approved_queue')
    try:
        with db.connection() as conn:
            rows = conn.execute(query).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [ApprovedQueueRow.model_validate(r) for r in rows]


@router.get(
    '/aged-lots',
    response_model=list[AgedLotsRow],
    summary='Отчёт 4: Залежавшиеся партии (aged_lots)',
)
def report_aged_lots(
    sku: str = Query(..., min_length=1, description='Артикул материала'),
    days: int = Query(..., ge=0, description='Возраст в сутках (целое ≥ 0)'),
    as_of: datetime = Query(..., description='Момент отсечки (ISO 8601 со смещением)'),
    _user: AuthenticatedUser = Depends(require_roles(*OPERATIONAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[AgedLotsRow]:
    _check_tz_aware(as_of, 'as_of')
    query = read_sql('reports', 'aged_lots')
    try:
        with db.connection() as conn:
            rows = conn.execute(query, {'sku': sku, 'days': days, 'as_of': as_of}).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [AgedLotsRow.model_validate(r) for r in rows]


@router.get(
    '/consumption-by-shop',
    response_model=list[ConsumptionByShopRow],
    summary='Отчёт 5: Фактический расход материала по цехам (consumption_by_shop)',
)
def report_consumption_by_shop(
    sku: str = Query(..., min_length=1, description='Артикул материала'),
    start: datetime = Query(..., description='Начало периода [start, end) в ISO 8601 со смещением'),
    end: datetime = Query(..., description='Конец периода [start, end) в ISO 8601 со смещением'),
    _user: AuthenticatedUser = Depends(require_roles(*ANALYTICAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[ConsumptionByShopRow]:
    _check_half_open_interval(start, end)
    query = read_sql('reports', 'consumption_by_shop')
    try:
        with db.connection() as conn:
            rows = conn.execute(query, {'sku': sku, 'start': start, 'end': end}).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [ConsumptionByShopRow.model_validate(r) for r in rows]


@router.get(
    '/lot-location-history',
    response_model=list[LotLocationHistoryRow],
    summary='Отчёт 6: История движений партии в ячейке (lot_location_history)',
)
def report_lot_location_history(
    lot_id: int = Query(..., gt=0, description='ID партии'),
    location_id: int = Query(..., gt=0, description='ID ячейки'),
    start: datetime | None = Query(default=None, description='Необязательное начало окна [start, end)'),
    end: datetime | None = Query(default=None, description='Необязательный конец окна [start, end)'),
    _user: AuthenticatedUser = Depends(require_roles(*OPERATIONAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[LotLocationHistoryRow]:
    if start is not None:
        _check_tz_aware(start, 'start')
    if end is not None:
        _check_tz_aware(end, 'end')
    if start is not None and end is not None and not (start < end):
        raise ApiError(
            status_code=422,
            code='INVALID_INTERVAL',
            message='Полуоткрытый интервал [start, end) требует строгого неравенства start < end.',
        )

    query = read_sql('reports', 'lot_location_history')
    params = {'lot_id': lot_id, 'location_id': location_id, 'start': start, 'end': end}
    try:
        with db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [LotLocationHistoryRow.model_validate(r) for r in rows]


@router.get(
    '/monthly-consumption',
    response_model=list[MonthlyConsumptionRow],
    summary='Отчёт 7: Помесячный расход и динамика (monthly_consumption)',
)
def report_monthly_consumption(
    month_from: date = Query(..., description='Начальный месяц (YYYY-MM-01, первое число месяца)'),
    month_to: date = Query(..., description='Конечный месяц, не включается (YYYY-MM-01, первое число месяца)'),
    sku: str | None = Query(default=None, min_length=1, description='Необязательный артикул материала'),
    _user: AuthenticatedUser = Depends(require_roles(*ANALYTICAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[MonthlyConsumptionRow]:
    if month_from.day != 1 or month_to.day != 1:
        raise ApiError(
            status_code=422,
            code='INVALID_MONTH_BOUNDARY',
            message='Границы month_from и month_to должны быть первым числом месяца (YYYY-MM-01).',
            details=[{'field': 'month_from,month_to', 'message': 'Требуется первое число месяца'}],
        )
    if not (month_from < month_to):
        raise ApiError(
            status_code=422,
            code='INVALID_INTERVAL',
            message='Интервал месяцев [month_from, month_to) требует month_from < month_to.',
        )

    query = read_sql('reports', 'monthly_consumption')
    try:
        with db.connection() as conn:
            rows = conn.execute(
                query,
                {'month_from': month_from, 'month_to': month_to, 'sku': sku},
            ).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [MonthlyConsumptionRow.model_validate(r) for r in rows]


@router.get(
    '/shop-fulfillment',
    response_model=list[ShopFulfillmentRow],
    summary='Отчёт 8: Исполнение заявок по цехам (shop_fulfillment)',
)
def report_shop_fulfillment(
    start: datetime = Query(..., description='Начало периода [start, end) в ISO 8601 со смещением'),
    end: datetime = Query(..., description='Конец периода [start, end) в ISO 8601 со смещением'),
    _user: AuthenticatedUser = Depends(require_roles(*ANALYTICAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> list[ShopFulfillmentRow]:
    _check_half_open_interval(start, end)
    query = read_sql('reports', 'shop_fulfillment')
    try:
        with db.connection() as conn:
            rows = conn.execute(query, {'start': start, 'end': end}).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc
    return [ShopFulfillmentRow.model_validate(r) for r in rows]


@router.get(
    '/daily-consumption',
    response_model=DailyConsumptionResponse,
    summary='Кэш дневного расхода (mv_daily_consumption + метка as_of)',
)
def report_daily_consumption(
    day_from: date | None = Query(default=None, description='Начальная дата (включительно, YYYY-MM-DD)'),
    day_to: date | None = Query(default=None, description='Конечная дата (исключительно, YYYY-MM-DD)'),
    sku: str | None = Query(default=None, min_length=1, description='Фильтр по артикулу материала'),
    shop_code: str | None = Query(default=None, min_length=1, description='Фильтр по коду цеха'),
    _user: AuthenticatedUser = Depends(require_roles(*ANALYTICAL_REPORT_ROLES)),
    db: Database = Depends(get_db),
) -> DailyConsumptionResponse:
    if day_from is not None and day_to is not None and not (day_from < day_to):
        raise ApiError(
            status_code=422,
            code='INVALID_INTERVAL',
            message='Интервал дат [day_from, day_to) требует day_from < day_to.',
        )

    try:
        with db.connection() as conn:
            with conn.transaction():
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                watermark = conn.execute(
                    'SELECT as_of FROM refresh_daily_consumption WHERE singleton'
                ).fetchone()
                as_of = None if watermark is None else watermark['as_of']
                if as_of is None:
                    # Do NOT query mv_daily_consumption when created WITH NO DATA.
                    return DailyConsumptionResponse(
                        initialized=False,
                        as_of=None,
                        message=(
                            'Кэш дневного расхода ещё не обновлялся (as_of = NULL). '
                            'Выполните обновление от имени владельца схемы: '
                            'python -m warehouse_db --schema warehouse refresh'
                        ),
                        items=[],
                    )

                clauses: list[str] = []
                params: dict[str, object] = {}
                if day_from is not None:
                    clauses.append('mv.day >= %(day_from)s::date')
                    params['day_from'] = day_from
                if day_to is not None:
                    clauses.append('mv.day < %(day_to)s::date')
                    params['day_to'] = day_to
                if sku is not None:
                    clauses.append('m.sku = %(sku)s')
                    params['sku'] = sku
                if shop_code is not None:
                    clauses.append('s.code = %(shop_code)s')
                    params['shop_code'] = shop_code

                where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
                rows = conn.execute(
                    f'''
                    SELECT mv.day, mv.material_id, m.sku, u.code AS unit,
                           mv.shop_id, s.code AS shop_code, s.name AS shop_name,
                           mv.quantity, mv.issue_count
                    FROM mv_daily_consumption mv
                    JOIN materials m ON m.id = mv.material_id
                    JOIN units u ON u.id = m.unit_id
                    JOIN shops s ON s.id = mv.shop_id
                    {where_sql}
                    ORDER BY mv.day, m.sku, s.code
                    ''',
                    params or None,
                ).fetchall()
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    return DailyConsumptionResponse(
        initialized=True,
        as_of=as_of,
        message=None,
        items=[DailyConsumptionRow.model_validate(r) for r in rows],
    )
