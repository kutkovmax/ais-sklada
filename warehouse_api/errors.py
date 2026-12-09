from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import psycopg

logger = logging.getLogger('warehouse_api.errors')

TRANSIENT_SQLSTATES = frozenset({'55P03', '40P01', '40001'})


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        sqlstate: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.sqlstate = sqlstate
        self.details = details

    def to_payload(self) -> dict[str, Any]:
        return {
            'error': {
                'code': self.code,
                'message': self.message,
                'sqlstate': self.sqlstate,
                'details': self.details,
            }
        }


def map_pg_error(
    exc: psycopg.Error,
    *,
    object_missing: bool = False,
    missing_message: str | None = None,
    already_posted_details: dict[str, Any] | None = None,
) -> ApiError:
    sqlstate = exc.sqlstate

    if sqlstate == 'W0001':
        return ApiError(
            status_code=409,
            code='INSUFFICIENT_STOCK',
            message='Недостаточно доступного остатка.',
            sqlstate=sqlstate,
        )

    if sqlstate == 'W0002':
        if object_missing:
            return ApiError(
                status_code=404,
                code='NOT_FOUND',
                message=missing_message or 'Запрошенный документ не найден.',
                sqlstate=sqlstate,
            )
        return ApiError(
            status_code=409,
            code='INVALID_DOCUMENT_STATE',
            message='Документ пуст или находится в состоянии, которое не допускает действие.',
            sqlstate=sqlstate,
        )

    if sqlstate == 'W0003':
        return ApiError(
            status_code=409,
            code='ALREADY_POSTED',
            message='Документ уже проведён. Используйте GET-запрос для чтения ранее проведённого результата.',
            sqlstate=sqlstate,
            details=already_posted_details,
        )

    if sqlstate == 'W0004':
        return ApiError(
            status_code=422,
            code='INVALID_LOCATION',
            message='Ячейки отсутствуют, неактивны или имеют недопустимое сочетание.',
            sqlstate=sqlstate,
        )

    if sqlstate == 'W0005':
        return ApiError(
            status_code=422,
            code='INVALID_LOT_OR_MATERIAL',
            message='Партия отсутствует или материал неактивен.',
            sqlstate=sqlstate,
        )

    if sqlstate == '22003':
        return ApiError(
            status_code=422,
            code='INVALID_QUANTITY',
            message='Количество некорректно. Допустимы только положительные значения формата numeric(18,3).',
            sqlstate=sqlstate,
        )

    if sqlstate == '42501':
        # Never expose raw PostgreSQL privilege diagnostics to API clients.
        logger.error(
            'PostgreSQL permission denied (42501): %s',
            exc.diag.message_primary if exc.diag else str(exc),
        )
        return ApiError(
            status_code=403,
            code='DB_PERMISSION_DENIED',
            message='Действие запрещено либо сервисный логин настроен неверно.',
            sqlstate=sqlstate,
        )

    if sqlstate in TRANSIENT_SQLSTATES:
        logger.warning('PostgreSQL transient conflict (%s): %s', sqlstate, exc)
        return ApiError(
            status_code=503,
            code='TRANSIENT_CONFLICT',
            message='Временный конфликт блокировки или транзакции. Повторите запрос.',
            sqlstate=sqlstate,
        )

    if sqlstate == '23505':
        return ApiError(
            status_code=409,
            code='DUPLICATE_RESOURCE',
            message='Запись с таким уникальным значением уже существует.',
            sqlstate=sqlstate,
        )

    if sqlstate == '23503':
        return ApiError(
            status_code=422,
            code='INVALID_REFERENCE',
            message='Указана несуществующая связанная сущность.',
            sqlstate=sqlstate,
        )

    if sqlstate == '23514':
        return ApiError(
            status_code=422,
            code='CONSTRAINT_VIOLATION',
            message='Нарушено ограничение целостности данных.',
            sqlstate=sqlstate,
        )

    logger.exception('Unhandled PostgreSQL error (sqlstate=%s)', sqlstate)
    return ApiError(
        status_code=500,
        code='DATABASE_ERROR',
        message='Внутренняя ошибка базы данных.',
        sqlstate=sqlstate,
    )


async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.to_payload())


async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    details = []
    for err in exc.errors():
        loc = '.'.join(str(part) for part in err.get('loc', ()))
        details.append({'field': loc, 'message': err.get('msg', 'Некорректное значение')})
    api_err = ApiError(
        status_code=422,
        code='VALIDATION_ERROR',
        message='Ошибка валидации входных данных.',
        details=details,
    )
    return JSONResponse(status_code=422, content=api_err.to_payload())


async def pg_error_handler(_request: Request, exc: psycopg.Error) -> JSONResponse:
    api_err = map_pg_error(exc)
    return JSONResponse(status_code=api_err.status_code, content=api_err.to_payload())
