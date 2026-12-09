from __future__ import annotations

from contextlib import asynccontextmanager
import logging

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
import psycopg

from .config import Settings
from .db import Database
from .errors import ApiError, api_error_handler, pg_error_handler, validation_error_handler
from .routers import auth, catalog, imports, issues, receipts, reports, requests, transfers
from .security import get_db

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s %(message)s',
)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    database = Database(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.open()
        try:
            yield
        finally:
            database.close()

    app = FastAPI(
        title='Склад-МехПром API',
        version='1.0.0',
        description=(
            'REST API информационной системы центрального склада машиностроительного предприятия '
            '«Склад-МехПром»: приход, перемещение, заявки цехов, FIFO-отпуск, пакетный CSV-импорт и аналитика.'
        ),
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.db = database

    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(psycopg.Error, pg_error_handler)

    @app.get('/health', tags=['Система'], summary='Проверка состояния API и подключения к PostgreSQL')
    def health(db: Database = Depends(get_db)) -> dict[str, str]:
        with db.connection() as conn:
            conn.execute('SELECT 1').fetchone()
            db_user = conn.info.user
        return {'status': 'ok', 'schema': db.schema, 'db_user': db_user}

    app.include_router(auth.router)
    app.include_router(catalog.router)
    app.include_router(receipts.router)
    app.include_router(imports.router)
    app.include_router(transfers.router)
    app.include_router(requests.router)
    app.include_router(issues.router)
    app.include_router(reports.router)

    return app
