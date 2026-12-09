from __future__ import annotations

from fastapi import APIRouter, Depends, status
import psycopg

from ..db import Database
from ..errors import map_pg_error
from ..schemas import TransferCreate, TransferResponse
from ..security import AuthenticatedUser, Role, get_db, log_app_action, require_roles

router = APIRouter(prefix='/api/v1/transfers', tags=['Перемещения'])


@router.post(
    '',
    response_model=TransferResponse,
    status_code=status.HTTP_201_CREATED,
    summary='Провести перемещение партии между ячейками через transfer_stock',
)
def create_transfer(
    payload: TransferCreate,
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
) -> TransferResponse:
    stmt = db.qualified_function('transfer_stock', '%s, %s, %s, %s, %s')

    def _op(conn: psycopg.Connection) -> tuple[TransferResponse, str]:
        actor = conn.info.user
        conn.execute(
            stmt,
            (
                payload.lot_id,
                payload.from_location_id,
                payload.to_location_id,
                payload.quantity,
                actor,
            ),
        )
        movement = conn.execute(
            '''
            SELECT mv.id AS movement_id, mv.lot_id,
                   mv.from_location_id, lf.address AS from_address,
                   mv.to_location_id, lt.address AS to_address,
                   mv.quantity, mv.moved_at
            FROM stock_movements mv
            JOIN locations lf ON lf.id = mv.from_location_id
            JOIN locations lt ON lt.id = mv.to_location_id
            WHERE mv.movement_type = 'TRANSFER'
              AND mv.lot_id = %s
              AND mv.from_location_id = %s
              AND mv.to_location_id = %s
            ORDER BY mv.id DESC
            LIMIT 1
            ''',
            (payload.lot_id, payload.from_location_id, payload.to_location_id),
        ).fetchone()
        assert movement is not None
        return TransferResponse.model_validate(movement), actor

    try:
        result, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user,
        'stock.transfer',
        db_actor=db_actor,
        entity='stock_movements',
        entity_id=result.movement_id,
        extra={
            'lot_id': payload.lot_id,
            'from_location_id': payload.from_location_id,
            'to_location_id': payload.to_location_id,
            'quantity': str(payload.quantity),
        },
    )
    return result
