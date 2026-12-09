from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
import psycopg
from psycopg import sql

from ..db import Database
from ..errors import ApiError, map_pg_error
from ..schemas import (
    DraftHeaderPatch,
    ReceiptCreate,
    ReceiptDetail,
    ReceiptLineCreate,
    ReceiptLinePatch,
    ReceiptLineResponse,
    ReceiptLinesReplace,
    ReceiptSummary,
)
from ..security import AuthenticatedUser, Role, get_db, log_app_action, require_roles

from .collections import CollectionQuery

router = APIRouter(prefix='/api/v1/receipts', tags=['Приходные документы'])

READ_ROLES = (Role.STOREKEEPER, Role.WAREHOUSE_HEAD, Role.ANALYST)


def _load_receipt_detail(conn: psycopg.Connection, receipt_id: int) -> ReceiptDetail | None:
    header = conn.execute(
        'SELECT id, number, status, created_at, posted_at FROM receipts WHERE id = %s',
        (receipt_id,),
    ).fetchone()
    if header is None:
        return None
    line_rows = conn.execute(
        '''
        SELECT rl.id, rl.receipt_id, rl.material_id, m.sku, m.name AS material_name,
               u.code AS unit, rl.location_id, loc.address AS location_address,
               rl.quantity, lot.id AS lot_id, lot.received_at
        FROM receipt_lines rl
        JOIN materials m ON m.id = rl.material_id
        JOIN units u ON u.id = m.unit_id
        JOIN locations loc ON loc.id = rl.location_id
        LEFT JOIN lots lot ON lot.receipt_line_id = rl.id
        WHERE rl.receipt_id = %s
        ORDER BY rl.id
        ''',
        (receipt_id,),
    ).fetchall()
    return ReceiptDetail(
        **header,
        lines=[ReceiptLineResponse.model_validate(row) for row in line_rows],
    )


@router.get('', response_model=list[ReceiptSummary], summary='Список приходных документов')
def list_receipts(
    status_filter: str | None = Query(default=None, alias='status', description='DRAFT или POSTED'),
    number: str | None = Query(default=None, description='Точный фильтр по номеру прихода'),
    _user: AuthenticatedUser = Depends(require_roles(*READ_ROLES)),
    db: Database = Depends(get_db),
    page: CollectionQuery = Depends(),
) -> list[ReceiptSummary]:
    clauses: list[str] = []
    params: dict[str, object] = {}
    if status_filter is not None:
        clauses.append('r.status = %(status)s')
        params['status'] = status_filter
    if number is not None:
        clauses.append('r.number = %(number)s')
        params['number'] = number
    page_sql = page.sql(
        {'id': 'r.id', 'number': 'r.number', 'status': 'r.status', 'created_at': 'r.created_at'},
        'id', 'r.id', descending=True,
    )
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    query = f'''
        SELECT r.id, r.number, r.status, r.created_at, r.posted_at,
               (SELECT count(*) FROM receipt_lines rl WHERE rl.receipt_id = r.id) AS line_count
        FROM receipts r
        {where_sql}
        {page_sql}
    '''
    with db.connection() as conn:
        rows = conn.execute(query, {**params, **page.params()}).fetchall()
    return [ReceiptSummary.model_validate(r) for r in rows]


@router.post(
    '',
    response_model=ReceiptDetail,
    status_code=status.HTTP_201_CREATED,
    summary='Создать черновик прихода с несколькими строками',
)
def create_receipt(
    payload: ReceiptCreate,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    def _op(conn: psycopg.Connection) -> tuple[ReceiptDetail, str]:
        row = conn.execute(
            'INSERT INTO receipts (number) VALUES (%s) RETURNING id',
            (payload.number,),
        ).fetchone()
        receipt_id = row['id']
        for line in payload.lines:
            conn.execute(
                '''
                INSERT INTO receipt_lines (receipt_id, material_id, location_id, quantity)
                VALUES (%s, %s, %s, %s)
                ''',
                (receipt_id, line.material_id, line.location_id, line.quantity),
            )
        detail = _load_receipt_detail(conn, receipt_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'receipt.create_draft', db_actor=db_actor, entity='receipts', entity_id=detail.id
    )
    return detail


@router.get('/{receipt_id}', response_model=ReceiptDetail, summary='Детали приходного документа')
def get_receipt(
    receipt_id: int,
    _user: AuthenticatedUser = Depends(require_roles(*READ_ROLES)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    with db.connection() as conn:
        detail = _load_receipt_detail(conn, receipt_id)
    if detail is None:
        raise ApiError(status_code=404, code='NOT_FOUND', message='Приходный документ не найден.')
    return detail


def _lock_draft_header(conn: psycopg.Connection, receipt_id: int) -> None:
    header = conn.execute(
        'SELECT status FROM receipts WHERE id = %s FOR NO KEY UPDATE',
        (receipt_id,),
    ).fetchone()
    if header is None:
        raise ApiError(status_code=404, code='NOT_FOUND', message='Приходный документ не найден.')
    if header['status'] != 'DRAFT':
        raise ApiError(
            status_code=409,
            code='INVALID_DOCUMENT_STATE',
            message='Изменять или удалять можно только черновик прихода.',
            sqlstate='W0002',
        )


@router.patch('/{receipt_id}', response_model=ReceiptDetail, summary='Изменить номер черновика прихода')
def update_receipt_header(
    receipt_id: int,
    payload: DraftHeaderPatch,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    def _op(conn: psycopg.Connection) -> tuple[ReceiptDetail, str]:
        _lock_draft_header(conn, receipt_id)
        conn.execute('UPDATE receipts SET number = %s WHERE id = %s', (payload.number, receipt_id))
        detail = _load_receipt_detail(conn, receipt_id)
        assert detail is not None
        return detail, conn.info.user

    detail, db_actor = db.run_tx(_op)
    log_app_action(user, 'receipt.update_draft', db_actor=db_actor, entity='receipts', entity_id=receipt_id)
    return detail


@router.delete('/{receipt_id}', status_code=status.HTTP_204_NO_CONTENT, summary='Удалить черновик прихода')
def delete_receipt(
    receipt_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> None:
    def _op(conn: psycopg.Connection) -> str:
        _lock_draft_header(conn, receipt_id)
        conn.execute('DELETE FROM receipt_lines WHERE receipt_id = %s', (receipt_id,))
        conn.execute('DELETE FROM receipts WHERE id = %s', (receipt_id,))
        return conn.info.user

    db_actor = db.run_tx(_op)
    log_app_action(user, 'receipt.delete_draft', db_actor=db_actor, entity='receipts', entity_id=receipt_id)


@router.put(
    '/{receipt_id}/lines',
    response_model=ReceiptDetail,
    summary='Заменить все строки черновика прихода',
)
def replace_receipt_lines(
    receipt_id: int,
    payload: ReceiptLinesReplace,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    def _op(conn: psycopg.Connection) -> tuple[ReceiptDetail, str]:
        header = conn.execute(
            'SELECT id, status FROM receipts WHERE id = %s FOR NO KEY UPDATE',
            (receipt_id,),
        ).fetchone()
        if header is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Приходный документ не найден.')
        if header['status'] != 'DRAFT':
            raise ApiError(
                status_code=409,
                code='INVALID_DOCUMENT_STATE',
                message='Нельзя изменять строки проведённого приходного документа.',
                sqlstate='W0002',
            )
        conn.execute('DELETE FROM receipt_lines WHERE receipt_id = %s', (receipt_id,))
        for line in payload.lines:
            conn.execute(
                '''
                INSERT INTO receipt_lines (receipt_id, material_id, location_id, quantity)
                VALUES (%s, %s, %s, %s)
                ''',
                (receipt_id, line.material_id, line.location_id, line.quantity),
            )
        detail = _load_receipt_detail(conn, receipt_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'receipt.replace_lines', db_actor=db_actor, entity='receipts', entity_id=receipt_id
    )
    return detail


@router.post(
    '/{receipt_id}/lines',
    response_model=ReceiptDetail,
    status_code=status.HTTP_201_CREATED,
    summary='Добавить строку в черновик прихода',
)
def add_receipt_line(
    receipt_id: int,
    payload: ReceiptLineCreate,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    def _op(conn: psycopg.Connection) -> tuple[ReceiptDetail, str]:
        header = conn.execute(
            'SELECT id FROM receipts WHERE id = %s FOR NO KEY UPDATE', (receipt_id,)
        ).fetchone()
        if header is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Приходный документ не найден.')
        conn.execute(
            '''
            INSERT INTO receipt_lines (receipt_id, material_id, location_id, quantity)
            VALUES (%s, %s, %s, %s)
            ''',
            (receipt_id, payload.material_id, payload.location_id, payload.quantity),
        )
        detail = _load_receipt_detail(conn, receipt_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'receipt.add_line', db_actor=db_actor, entity='receipts', entity_id=receipt_id
    )
    return detail


@router.patch(
    '/{receipt_id}/lines/{line_id}',
    response_model=ReceiptDetail,
    summary='Изменить строку черновика прихода',
)
def patch_receipt_line(
    receipt_id: int,
    line_id: int,
    payload: ReceiptLinePatch,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    updates = payload.model_dump(exclude_none=True)
    if not updates:
        raise ApiError(
            status_code=422,
            code='VALIDATION_ERROR',
            message='Необходимо указать хотя бы одно поле для обновления строки.',
        )

    def _op(conn: psycopg.Connection) -> tuple[ReceiptDetail, str]:
        existing = conn.execute(
            'SELECT id FROM receipt_lines WHERE id = %s AND receipt_id = %s',
            (line_id, receipt_id),
        ).fetchone()
        if existing is None:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Строка прихода не найдена.')
        set_sql = sql.SQL(', ').join(
            sql.SQL('{} = {}').format(sql.Identifier(col), sql.Placeholder(col))
            for col in updates
        )
        params = dict(updates)
        params['line_id'] = line_id
        params['receipt_id'] = receipt_id
        conn.execute(
            sql.SQL(
                'UPDATE receipt_lines SET {} WHERE id = %(line_id)s AND receipt_id = %(receipt_id)s'
            ).format(set_sql),
            params,
        )
        detail = _load_receipt_detail(conn, receipt_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'receipt.patch_line', db_actor=db_actor, entity='receipts', entity_id=receipt_id
    )
    return detail


@router.delete(
    '/{receipt_id}/lines/{line_id}',
    response_model=ReceiptDetail,
    summary='Удалить строку черновика прихода',
)
def delete_receipt_line(
    receipt_id: int,
    line_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    def _op(conn: psycopg.Connection) -> tuple[ReceiptDetail, str]:
        cur = conn.execute(
            'DELETE FROM receipt_lines WHERE id = %s AND receipt_id = %s',
            (line_id, receipt_id),
        )
        if cur.rowcount == 0:
            raise ApiError(status_code=404, code='NOT_FOUND', message='Строка прихода не найдена.')
        detail = _load_receipt_detail(conn, receipt_id)
        assert detail is not None
        return detail, conn.info.user

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'receipt.delete_line', db_actor=db_actor, entity='receipts', entity_id=receipt_id
    )
    return detail


@router.post(
    '/{receipt_id}/post',
    response_model=ReceiptDetail,
    summary='Провести приходный документ через post_receipt',
)
def post_receipt_action(
    receipt_id: int,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> ReceiptDetail:
    stmt = db.qualified_function('post_receipt', '%s, %s')

    def _op(conn: psycopg.Connection) -> tuple[ReceiptDetail, str]:
        actor = conn.info.user
        conn.execute(stmt, (receipt_id, actor))
        detail = _load_receipt_detail(conn, receipt_id)
        assert detail is not None
        return detail, actor

    try:
        detail, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        if exc.sqlstate == 'W0002':
            with db.connection() as conn:
                exists = conn.execute('SELECT 1 FROM receipts WHERE id = %s', (receipt_id,)).fetchone()
            raise map_pg_error(
                exc,
                object_missing=exists is None,
                missing_message='Приходный документ не найден.',
            ) from exc
        if exc.sqlstate == 'W0003':
            raise map_pg_error(
                exc,
                already_posted_details={
                    'receipt_id': receipt_id,
                    'read_url': f'/api/v1/receipts/{receipt_id}',
                },
            ) from exc
        raise map_pg_error(exc) from exc

    log_app_action(
        user, 'receipt.post', db_actor=db_actor, entity='receipts', entity_id=receipt_id
    )
    return detail
