from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
import psycopg
from psycopg import sql

from ..db import Database
from ..errors import ApiError, map_pg_error
from ..schemas import (
    DraftHeaderPatch,
    IssueDetail,
    IssueRequestCreate,
    IssueRequestDetail,
    IssueRequestLineCreate,
    IssueRequestLinePatch,
    IssueRequestLineResponse,
    IssueRequestLinesReplace,
    IssueRequestSummary,
)
from ..security import (
    AuthenticatedUser,
    Role,
    get_current_user,
    get_db,
    log_app_action,
    require_roles,
)
from .issues import load_issue_detail

from .collections import CollectionQuery

router = APIRouter(prefix='/api/v1/requests', tags=['Заявки на отпуск'])


def _assert_shop_access(user: AuthenticatedUser, shop_id: int) -> None:
    if user.role == Role.SHOP_EMPLOYEE and shop_id != user.shop_id:
        raise ApiError(
            status_code=403,
            code='SHOP_ACCESS_DENIED',
            message='Доступ к заявкам другого цеха запрещён.',
        )


def _load_request_detail(conn: psycopg.Connection, request_id: int) -> IssueRequestDetail | None:
    header = conn.execute(
        '''
        SELECT request_id, request_number, shop_id, shop_name, status,
               created_at, submitted_at, approved_at, rejected_at,
               issue_id, issue_number, posted_at
        FROM v_issue_request_progress
        WHERE request_id = %s
        ''',
        (request_id,),
    ).fetchone()
    if header is None:
        return None
    line_rows = conn.execute(
        '''
        SELECT ql.id, ql.request_id, ql.material_id, m.sku, m.name AS material_name,
               u.code AS unit, ql.quantity
        FROM issue_request_lines ql
        JOIN materials m ON m.id = ql.material_id
        JOIN units u ON u.id = m.unit_id
        WHERE ql.request_id = %s
        ORDER BY ql.id
        ''',
        (request_id,),
    ).fetchall()
    return IssueRequestDetail(
        **header,
        lines=[IssueRequestLineResponse.model_validate(row) for row in line_rows],
    )


@router.get('', response_model=list[IssueRequestSummary], summary='Список заявок на отпуск')
def list_requests(
    status_filter: str | None = Query(default=None, alias='status', description='Фильтр по статусу заявки'),
    shop_id: int | None = Query(default=None, gt=0, description='Фильтр по ID цеха'),
    user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
    page: CollectionQuery = Depends(),
) -> list[IssueRequestSummary]:
    clauses: list[str] = []
    params: dict[str, object] = {}

    if user.role == Role.SHOP_EMPLOYEE:
        if shop_id is not None and shop_id != user.shop_id:
            raise ApiError(
                status_code=403,
                code='SHOP_ACCESS_DENIED',
                message='Сотрудник цеха может просматривать только заявки своего цеха.',
            )
        clauses.append('shop_id = %(shop_id)s')
        params['shop_id'] = user.shop_id
    elif shop_id is not None:
        clauses.append('shop_id = %(shop_id)s')
        params['shop_id'] = shop_id

    if status_filter is not None:
        clauses.append('status = %(status)s')
        params['status'] = status_filter

    page_sql = page.sql(
        {'id': 'request_id', 'number': 'request_number', 'status': 'status', 'created_at': 'created_at'},
        'id', 'request_id', descending=True,
    )
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'''
        SELECT request_id, request_number, shop_id, shop_name, status,
               created_at, submitted_at, approved_at, rejected_at,
               issue_id, issue_number, posted_at
        FROM v_issue_request_progress
        {where_sql}
        {page_sql}
    '''
    with db.connection() as conn:
        rows = conn.execute(query, {**params, **page.params()}).fetchall()
    return [IssueRequestSummary.model_validate(r) for r in rows]


@router.post(
    '',
    response_model=IssueRequestDetail,
    status_code=status.HTTP_201_CREATED,
    summary='Создать черновик заявки цеха с несколькими строками',
)
def create_request(
    payload: IssueRequestCreate,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    target_shop_id = user.shop_id if payload.shop_id is None else payload.shop_id
    assert target_shop_id is not None
    _assert_shop_access(user, target_shop_id)

    def _op(conn: psycopg.Connection) -> tuple[IssueRequestDetail, str]:
        row = conn.execute(
            'INSERT INTO issue_requests (number, shop_id) VALUES (%s, %s) RETURNING id',
            (payload.number, target_shop_id),
        ).fetchone()
        request_id = row['id']
        for line in payload.lines:
            conn.execute(
                '''
                INSERT INTO issue_request_lines (request_id, material_id, quantity)
                VALUES (%s, %s, %s)
                ''',
                (request_id, line.material_id, line.quantity),
            )
        detail = _load_request_detail(conn, request_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user,
        'request.create_draft',
        db_actor=db_actor,
        entity='issue_requests',
        entity_id=detail.request_id,
    )
    return detail


@router.get('/{request_id}', response_model=IssueRequestDetail, summary='Детали и статус заявки')
def get_request(
    request_id: int,
    user: AuthenticatedUser = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    with db.connection() as conn:
        detail = _load_request_detail(conn, request_id)
    if detail is None:
        raise ApiError(status_code=404, code='NOT_FOUND', message='Заявка не найдена.')
    _assert_shop_access(user, detail.shop_id)
    return detail


def _lock_draft_header(conn: psycopg.Connection, request_id: int, user: AuthenticatedUser) -> None:
    header = conn.execute(
        'SELECT status, shop_id FROM issue_requests WHERE id = %s FOR NO KEY UPDATE',
        (request_id,),
    ).fetchone()
    if header is None:
        raise ApiError(status_code=404, code='NOT_FOUND', message='Заявка не найдена.')
    _assert_shop_access(user, header['shop_id'])
    if header['status'] != 'DRAFT':
        raise ApiError(
            status_code=409,
            code='INVALID_DOCUMENT_STATE',
            message='Изменять или удалять можно только черновик заявки.',
            sqlstate='W0002',
        )


@router.patch('/{request_id}', response_model=IssueRequestDetail, summary='Изменить номер черновика заявки')
def update_request_header(
    request_id: int,
    payload: DraftHeaderPatch,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    def _op(conn: psycopg.Connection) -> tuple[IssueRequestDetail, str]:
        _lock_draft_header(conn, request_id, user)
        conn.execute('UPDATE issue_requests SET number = %s WHERE id = %s', (payload.number, request_id))
        detail = _load_request_detail(conn, request_id)
        assert detail is not None
        return detail, conn.info.user

    detail, db_actor = db.run_tx(_op)
    log_app_action(user, 'request.update_draft', db_actor=db_actor, entity='issue_requests', entity_id=request_id)
    return detail


@router.delete('/{request_id}', status_code=status.HTTP_204_NO_CONTENT, summary='Удалить черновик заявки')
def delete_request(
    request_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> None:
    def _op(conn: psycopg.Connection) -> str:
        _lock_draft_header(conn, request_id, user)
        conn.execute('DELETE FROM issue_request_lines WHERE request_id = %s', (request_id,))
        conn.execute('DELETE FROM issue_requests WHERE id = %s', (request_id,))
        return conn.info.user

    db_actor = db.run_tx(_op)
    log_app_action(user, 'request.delete_draft', db_actor=db_actor, entity='issue_requests', entity_id=request_id)


@router.put(
    '/{request_id}/lines',
    response_model=IssueRequestDetail,
    summary='Заменить все строки черновика заявки (без изменения статуса)',
)
def replace_request_lines(
    request_id: int,
    payload: IssueRequestLinesReplace,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    def _op(conn: psycopg.Connection) -> tuple[IssueRequestDetail, str]:
        header = conn.execute(
            'SELECT id, shop_id, status FROM issue_requests WHERE id = %s FOR NO KEY UPDATE',
            (request_id,),
        ).fetchone()
        if header is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Заявка не найдена.')
        _assert_shop_access(user, header['shop_id'])
        if header['status'] != 'DRAFT':
            raise ApiError(
                status_code=409,
                code='INVALID_DOCUMENT_STATE',
                message='Редактировать строки можно только у заявки в статусе DRAFT.',
                sqlstate='W0002',
            )
        conn.execute('DELETE FROM issue_request_lines WHERE request_id = %s', (request_id,))
        for line in payload.lines:
            conn.execute(
                '''
                INSERT INTO issue_request_lines (request_id, material_id, quantity)
                VALUES (%s, %s, %s)
                ''',
                (request_id, line.material_id, line.quantity),
            )
        detail = _load_request_detail(conn, request_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'request.replace_lines', db_actor=db_actor, entity='issue_requests', entity_id=request_id
    )
    return detail


@router.post(
    '/{request_id}/lines',
    response_model=IssueRequestDetail,
    status_code=status.HTTP_201_CREATED,
    summary='Добавить строку в черновик заявки',
)
def add_request_line(
    request_id: int,
    payload: IssueRequestLineCreate,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    def _op(conn: psycopg.Connection) -> tuple[IssueRequestDetail, str]:
        header = conn.execute(
            'SELECT id, shop_id FROM issue_requests WHERE id = %s FOR NO KEY UPDATE',
            (request_id,),
        ).fetchone()
        if header is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Заявка не найдена.')
        _assert_shop_access(user, header['shop_id'])
        conn.execute(
            '''
            INSERT INTO issue_request_lines (request_id, material_id, quantity)
            VALUES (%s, %s, %s)
            ''',
            (request_id, payload.material_id, payload.quantity),
        )
        detail = _load_request_detail(conn, request_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'request.add_line', db_actor=db_actor, entity='issue_requests', entity_id=request_id
    )
    return detail


@router.patch(
    '/{request_id}/lines/{line_id}',
    response_model=IssueRequestDetail,
    summary='Изменить строку черновика заявки',
)
def patch_request_line(
    request_id: int,
    line_id: int,
    payload: IssueRequestLinePatch,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    updates = payload.model_dump(exclude_none=True)
    if not updates:
        raise ApiError(
            status_code=422,
            code='VALIDATION_ERROR',
            message='Необходимо указать хотя бы одно поле для обновления строки.',
        )

    def _op(conn: psycopg.Connection) -> tuple[IssueRequestDetail, str]:
        header = conn.execute(
            'SELECT id, shop_id FROM issue_requests WHERE id = %s FOR NO KEY UPDATE',
            (request_id,),
        ).fetchone()
        if header is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Заявка не найдена.')
        _assert_shop_access(user, header['shop_id'])
        existing = conn.execute(
            'SELECT id FROM issue_request_lines WHERE id = %s AND request_id = %s',
            (line_id, request_id),
        ).fetchone()
        if existing is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Строка заявки не найдена.')
        set_sql = sql.SQL(', ').join(
            sql.SQL('{} = {}').format(sql.Identifier(col), sql.Placeholder(col))
            for col in updates
        )
        params = dict(updates)
        params['line_id'] = line_id
        params['request_id'] = request_id
        conn.execute(
            sql.SQL(
                'UPDATE issue_request_lines SET {} WHERE id = %(line_id)s AND request_id = %(request_id)s'
            ).format(set_sql),
            params,
        )
        detail = _load_request_detail(conn, request_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'request.patch_line', db_actor=db_actor, entity='issue_requests', entity_id=request_id
    )
    return detail


@router.delete(
    '/{request_id}/lines/{line_id}',
    response_model=IssueRequestDetail,
    summary='Удалить строку черновика заявки',
)
def delete_request_line(
    request_id: int,
    line_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    def _op(conn: psycopg.Connection) -> tuple[IssueRequestDetail, str]:
        header = conn.execute(
            'SELECT id, shop_id FROM issue_requests WHERE id = %s FOR NO KEY UPDATE',
            (request_id,),
        ).fetchone()
        if header is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Заявка не найдена.')
        _assert_shop_access(user, header['shop_id'])
        cur = conn.execute(
            'DELETE FROM issue_request_lines WHERE id = %s AND request_id = %s',
            (line_id, request_id),
        )
        if cur.rowcount == 0:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Строка заявки не найдена.')
        detail = _load_request_detail(conn, request_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'request.delete_line', db_actor=db_actor, entity='issue_requests', entity_id=request_id
    )
    return detail


def _transition_request(
    request_id: int,
    target_status: str,
    user: AuthenticatedUser,
    db: Database,
    *,
    require_lines: bool = False,
) -> IssueRequestDetail:
    def _op(conn: psycopg.Connection) -> tuple[IssueRequestDetail, str]:
        header = conn.execute(
            'SELECT id, shop_id, status FROM issue_requests WHERE id = %s FOR NO KEY UPDATE',
            (request_id,),
        ).fetchone()
        if header is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Заявка не найдена.')
        _assert_shop_access(user, header['shop_id'])
        if header['status'] == target_status:
            raise ApiError(
                status_code=409,
                code='INVALID_DOCUMENT_STATE',
                message=f'Заявка уже находится в статусе {target_status}.',
                sqlstate='W0002',
            )
        if require_lines:
            has_line = conn.execute(
                'SELECT 1 FROM issue_request_lines WHERE request_id = %s LIMIT 1',
                (request_id,),
            ).fetchone()
            if has_line is None:
                raise ApiError(
                    status_code=409,
                    code='INVALID_DOCUMENT_STATE',
                    message='Нельзя подать пустую заявку без строк.',
                    sqlstate='W0002',
                )
        conn.execute(
            'UPDATE issue_requests SET status = %s WHERE id = %s',
            (target_status, request_id),
        )
        detail = _load_request_detail(conn, request_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user,
        f'request.transition.{target_status.lower()}',
        db_actor=db_actor,
        entity='issue_requests',
        entity_id=request_id,
    )
    return detail


@router.post(
    '/{request_id}/submit',
    response_model=IssueRequestDetail,
    summary='Подать заявку цеха (DRAFT → SUBMITTED)',
)
def submit_request(
    request_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.SHOP_EMPLOYEE)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    return _transition_request(request_id, 'SUBMITTED', user, db, require_lines=True)


@router.post(
    '/{request_id}/approve',
    response_model=IssueRequestDetail,
    summary='Согласовать заявку (SUBMITTED → APPROVED)',
)
def approve_request(
    request_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    return _transition_request(request_id, 'APPROVED', user, db)


@router.post(
    '/{request_id}/reject',
    response_model=IssueRequestDetail,
    summary='Отклонить заявку (SUBMITTED → REJECTED)',
)
def reject_request(
    request_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.WAREHOUSE_HEAD)),
    db: Database = Depends(get_db),
) -> IssueRequestDetail:
    return _transition_request(request_id, 'REJECTED', user, db)


@router.post(
    '/{request_id}/issue',
    response_model=IssueDetail,
    status_code=status.HTTP_201_CREATED,
    summary='Провести отпуск по согласованной заявке через post_issue',
)
def post_issue_action(
    request_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> IssueDetail:
    stmt = db.qualified_function('post_issue', '%s, %s')

    def _op(conn: psycopg.Connection) -> tuple[IssueDetail, str]:
        actor = conn.info.user
        row = conn.execute(stmt, (request_id, actor)).fetchone()
        assert row is not None
        issue_id = next(iter(row.values()))
        detail = load_issue_detail(conn, issue_id)
        assert detail is not None
        return detail, actor

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        if exc.sqlstate == 'W0002':
            with db.connection() as conn:
                exists = conn.execute(
                    'SELECT 1 FROM issue_requests WHERE id = %s', (request_id,)
                ).fetchone()
            raise map_pg_error(
                exc,
                object_missing=exists is None,
                missing_message='Заявка не найдена.',
            ) from exc
        if exc.sqlstate == 'W0003':
            already_details: dict[str, object] = {'request_id': request_id}
            with db.connection() as conn:
                existing_issue = conn.execute(
                    'SELECT id, number FROM issues WHERE request_id = %s', (request_id,)
                ).fetchone()
            if existing_issue is not None:
                already_details['issue_id'] = existing_issue['id']
                already_details['issue_number'] = existing_issue['number']
                already_details['read_url'] = f"/api/v1/issues/{existing_issue['id']}"
            raise map_pg_error(exc, already_posted_details=already_details) from exc
        raise map_pg_error(exc) from exc

    log_app_action(
        user,
        'issue.post',
        db_actor=db_actor,
        entity='issues',
        entity_id=detail.id,
        extra={'request_id': request_id},
    )
    return detail
