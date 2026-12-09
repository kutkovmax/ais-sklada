from __future__ import annotations

from collections import OrderedDict

from fastapi import APIRouter, Depends, Query
import psycopg

from ..db import Database
from ..errors import ApiError
from ..schemas import IssueAllocationItem, IssueDetail, IssueLineBreakdown, IssueSummary
from ..security import AuthenticatedUser, Role, get_current_user, get_db

from .collections import CollectionQuery

router = APIRouter(prefix='/api/v1/issues', tags=['Отпуски и разбивка по партиям'])


def load_issue_detail(conn: psycopg.Connection, issue_id: int) -> IssueDetail | None:
    header = conn.execute(
        '''
        SELECT i.id, i.number, i.request_id, q.number AS request_number,
               q.shop_id, s.name AS shop_name, i.posted_at
        FROM issues i
        JOIN issue_requests q ON q.id = i.request_id
        JOIN shops s ON s.id = q.shop_id
        WHERE i.id = %s
        ''',
        (issue_id,),
    ).fetchone()
    if header is None:
        return None

    rows = conn.execute(
        '''
        SELECT il.id AS issue_line_id,
               il.request_line_id,
               ql.material_id AS requested_material_id,
               qm.sku AS requested_sku,
               qm.name AS requested_material_name,
               qu.code AS requested_unit,
               ql.quantity AS requested_quantity,
               mv.id AS movement_id,
               mv.lot_id,
               rl.material_id AS actual_material_id,
               am.sku AS actual_sku,
               am.name AS actual_material_name,
               au.code AS actual_unit,
               mv.from_location_id,
               loc.address,
               mv.quantity,
               mv.moved_at
        FROM issues i
        JOIN issue_lines il ON il.issue_id = i.id
        JOIN issue_request_lines ql ON ql.id = il.request_line_id
        JOIN materials qm ON qm.id = ql.material_id
        JOIN units qu ON qu.id = qm.unit_id
        JOIN stock_movements mv ON mv.issue_line_id = il.id AND mv.movement_type = 'ISSUE'
        JOIN locations loc ON loc.id = mv.from_location_id
        JOIN lots lot ON lot.id = mv.lot_id
        JOIN receipt_lines rl ON rl.id = lot.receipt_line_id
        JOIN materials am ON am.id = rl.material_id
        JOIN units au ON au.id = am.unit_id
        WHERE i.id = %s
        ORDER BY il.id, mv.id
        ''',
        (issue_id,),
    ).fetchall()

    grouped: OrderedDict[int, IssueLineBreakdown] = OrderedDict()
    for row in rows:
        il_id = row['issue_line_id']
        if il_id not in grouped:
            grouped[il_id] = IssueLineBreakdown(
                issue_line_id=il_id,
                request_line_id=row['request_line_id'],
                requested_material_id=row['requested_material_id'],
                requested_sku=row['requested_sku'],
                requested_material_name=row['requested_material_name'],
                requested_unit=row['requested_unit'],
                requested_quantity=row['requested_quantity'],
                allocations=[],
            )
        grouped[il_id].allocations.append(
            IssueAllocationItem(
                movement_id=row['movement_id'],
                lot_id=row['lot_id'],
                material_id=row['actual_material_id'],
                sku=row['actual_sku'],
                material_name=row['actual_material_name'],
                unit=row['actual_unit'],
                from_location_id=row['from_location_id'],
                address=row['address'],
                quantity=row['quantity'],
                moved_at=row['moved_at'],
            )
        )

    return IssueDetail(**header, lines=list(grouped.values()))


@router.get('', response_model=list[IssueSummary], summary='Список проведённых отпусков')
def list_issues(
    request_id: int | None = Query(default=None, gt=0, description='Фильтр по ID заявки'),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
    page: CollectionQuery = Depends(),
) -> list[IssueSummary]:
    clauses: list[str] = []
    params: dict[str, object] = {}
    if user.role == Role.SHOP_EMPLOYEE:
        clauses.append('q.shop_id = %(shop_id)s')
        params['shop_id'] = user.shop_id
    if request_id is not None:
        clauses.append('i.request_id = %(request_id)s')
        params['request_id'] = request_id

    page_sql = page.sql(
        {'id': 'i.id', 'number': 'i.number', 'posted_at': 'i.posted_at'},
        'id', 'i.id', descending=True,
    )
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'''
        SELECT i.id, i.number, i.request_id, q.number AS request_number,
               q.shop_id, s.name AS shop_name, i.posted_at
        FROM issues i
        JOIN issue_requests q ON q.id = i.request_id
        JOIN shops s ON s.id = q.shop_id
        {where_sql}
        {page_sql}
    '''
    with db.connection() as conn:
        rows = conn.execute(query, {**params, **page.params()}).fetchall()
    return [IssueSummary.model_validate(r) for r in rows]


@router.get(
    '/{issue_id}',
    response_model=IssueDetail,
    summary='Фактическая разбивка отпуска по партиям и ячейкам',
)
def get_issue(
    issue_id: int,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> IssueDetail:
    with db.connection() as conn:
        detail = load_issue_detail(conn, issue_id)
    if detail is None:
        raise ApiError(status_code=404, code='NOT_FOUND', message='Документ отпуска не найден.')
    if user.role == Role.SHOP_EMPLOYEE and detail.shop_id != user.shop_id:
        raise ApiError(
            status_code=403,
            code='SHOP_ACCESS_DENIED',
            message='Доступ к документам отпуска другого цеха запрещён.',
        )
    return detail
