from __future__ import annotations

from collections import OrderedDict
import csv
from decimal import Decimal
import io
from typing import Any

from fastapi import APIRouter, Depends, File, UploadFile, status
import psycopg

from ..config import Settings
from ..db import Database
from ..errors import ApiError, map_pg_error
from ..schemas import CsvImportResponse, ImportedReceiptInfo, parse_positive_numeric_18_3
from ..security import AuthenticatedUser, Role, get_db, get_settings, log_app_action, require_roles

router = APIRouter(prefix='/api/v1/imports', tags=['Пакетный CSV-импорт'])

REQUIRED_COLUMNS = ('receipt_number', 'sku', 'location_address', 'quantity')


def _row_error(row_num: int, field: str, reason: str) -> dict[str, Any]:
    return {'row': row_num, 'field': field, 'reason': reason}


def _csv_rows(text: str):
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=',', strict=True)
    try:
        yield from reader
    except csv.Error as exc:
        raise ApiError(
            status_code=422,
            code='CSV_INVALID_FORMAT',
            message='Некорректный формат CSV.',
            details=[_row_error(max(1, reader.line_num), 'row', str(exc))],
        ) from exc


@router.post(
    '/receipts-csv',
    response_model=CsvImportResponse,
    status_code=status.HTTP_201_CREATED,
    summary='Пакетный атомарный CSV-импорт черновиков прихода (DRAFT)',
)
async def import_receipts_csv(
    file: UploadFile = File(..., description='UTF-8 CSV с разделителем «,» и колонками receipt_number,sku,location_address,quantity'),
    user: AuthenticatedUser = Depends(require_roles(Role.STOREKEEPER)),
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CsvImportResponse:
    raw = await file.read(settings.csv_max_bytes + 1)
    if len(raw) > settings.csv_max_bytes:
        raise ApiError(
            status_code=413,
            code='CSV_TOO_LARGE',
            message=f'Размер CSV-файла превышает допустимый лимит ({settings.csv_max_bytes} байт).',
        )
    if not raw:
        raise ApiError(
            status_code=422,
            code='CSV_EMPTY',
            message='Передан пустой CSV-файл.',
        )

    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ApiError(
            status_code=422,
            code='CSV_INVALID_ENCODING',
            message='Файл должен быть в кодировке UTF-8.',
        ) from exc

    if '\x00' in text:
        raise ApiError(status_code=422, code='CSV_INVALID_FORMAT', message='CSV содержит нулевой символ.')

    reader = _csv_rows(text)
    try:
        raw_header = next(reader)
    except StopIteration:
        raise ApiError(status_code=422, code='CSV_EMPTY', message='Отсутствует строка заголовка CSV.')

    header = [col.strip() for col in raw_header]
    if len(header) != len(set(header)):
        raise ApiError(
            status_code=422,
            code='CSV_INVALID_HEADER',
            message='В заголовке CSV присутствуют дублирующиеся колонки.',
            details=[_row_error(1, 'header', f'Получены колонки: {header}')],
        )

    missing_cols = [c for c in REQUIRED_COLUMNS if c not in header]
    extra_cols = [c for c in header if c not in REQUIRED_COLUMNS]
    if missing_cols or extra_cols:
        reasons = []
        if missing_cols:
            reasons.append(f'отсутствуют обязательные колонки: {", ".join(missing_cols)}')
        if extra_cols:
            reasons.append(f'недопустимые лишние колонки: {", ".join(extra_cols)}')
        raise ApiError(
            status_code=422,
            code='CSV_INVALID_HEADER',
            message='Неверный заголовок CSV. Ожидаются колонки: receipt_number, sku, location_address, quantity.',
            details=[_row_error(1, 'header', '; '.join(reasons))],
        )

    col_idx = {name: idx for idx, name in enumerate(header)}
    expected_len = len(header)

    parsed_rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for row_num, row in enumerate(reader, start=2):
        if row_num - 1 > settings.csv_max_rows:
            raise ApiError(
                status_code=422,
                code='CSV_TOO_MANY_ROWS',
                message=f'Число строк в пакете превышает лимит ({settings.csv_max_rows}).',
            )
        if not row or all(cell.strip() == '' for cell in row):
            errors.append(_row_error(row_num, 'row', 'Пустая строка в CSV-файле недопустима.'))
            continue
        if len(row) != expected_len:
            errors.append(
                _row_error(
                    row_num,
                    'row',
                    f'Ожидалось {expected_len} колонок, получено {len(row)}.',
                )
            )
            continue

        receipt_number = row[col_idx['receipt_number']].strip()
        sku = row[col_idx['sku']].strip()
        location_address = row[col_idx['location_address']].strip()
        qty_raw = row[col_idx['quantity']].strip()

        row_has_error = False
        if not receipt_number:
            errors.append(_row_error(row_num, 'receipt_number', 'Номер прихода обязателен и не может быть пустым.'))
            row_has_error = True
        if not sku:
            errors.append(_row_error(row_num, 'sku', 'Артикул (sku) обязателен и не может быть пустым.'))
            row_has_error = True
        if not location_address:
            errors.append(_row_error(row_num, 'location_address', 'Адрес ячейки обязателен и не может быть пустым.'))
            row_has_error = True

        qty_dec: Decimal | None = None
        if not qty_raw:
            errors.append(_row_error(row_num, 'quantity', 'Количество обязательно и не может быть пустым.'))
            row_has_error = True
        else:
            try:
                qty_dec = parse_positive_numeric_18_3(qty_raw)
            except ValueError as exc:
                errors.append(_row_error(row_num, 'quantity', str(exc)))
                row_has_error = True

        if not row_has_error:
            parsed_rows.append(
                {
                    'row_num': row_num,
                    'receipt_number': receipt_number,
                    'sku': sku,
                    'location_address': location_address,
                    'quantity': qty_dec,
                }
            )

    if not parsed_rows and not errors:
        raise ApiError(
            status_code=422,
            code='CSV_NO_DATA_ROWS',
            message='CSV-файл не содержит ни одной строки данных.',
        )

    def _op(conn: psycopg.Connection) -> tuple[CsvImportResponse, str]:
        validation_errors = list(errors)

        skus = sorted({r['sku'] for r in parsed_rows})
        addresses = sorted({r['location_address'] for r in parsed_rows})
        receipt_numbers = sorted({r['receipt_number'] for r in parsed_rows})

        materials_map: dict[str, dict[str, Any]] = {}
        if skus:
            for row in conn.execute(
                'SELECT id, sku, is_active FROM materials WHERE sku = ANY(%s)', (skus,)
            ).fetchall():
                materials_map[row['sku']] = row

        locations_map: dict[str, dict[str, Any]] = {}
        if addresses:
            for row in conn.execute(
                'SELECT id, address, is_active FROM locations WHERE address = ANY(%s)', (addresses,)
            ).fetchall():
                locations_map[row['address']] = row

        for r in parsed_rows:
            mat = materials_map.get(r['sku'])
            if mat is None:
                validation_errors.append(
                    _row_error(r['row_num'], 'sku', f"Материал с артикулом '{r['sku']}' не найден.")
                )
            elif not mat['is_active']:
                validation_errors.append(
                    _row_error(r['row_num'], 'sku', f"Материал '{r['sku']}' неактивен.")
                )

            loc = locations_map.get(r['location_address'])
            if loc is None:
                validation_errors.append(
                    _row_error(
                        r['row_num'],
                        'location_address',
                        f"Ячейка с адресом '{r['location_address']}' не найдена.",
                    )
                )
            elif not loc['is_active']:
                validation_errors.append(
                    _row_error(
                        r['row_num'],
                        'location_address',
                        f"Ячейка '{r['location_address']}' неактивна.",
                    )
                )

        if validation_errors:
            validation_errors.sort(key=lambda item: (item['row'], item['field']))
            raise ApiError(
                status_code=422,
                code='CSV_VALIDATION_ERROR',
                message='Пакет отклонён из-за ошибок валидации. Ни один документ не создан.',
                details=validation_errors,
            )

        existing_numbers = {
            row['number']
            for row in conn.execute(
                'SELECT number FROM receipts WHERE number = ANY(%s)', (receipt_numbers,)
            ).fetchall()
        }
        if existing_numbers:
            dup_errors = [
                _row_error(
                    r['row_num'],
                    'receipt_number',
                    f"Приходный документ с номером '{r['receipt_number']}' уже существует.",
                )
                for r in parsed_rows
                if r['receipt_number'] in existing_numbers
            ]
            raise ApiError(
                status_code=409,
                code='CSV_DUPLICATE_RECEIPT_NUMBER',
                message='Повторная загрузка отклонена: один или несколько номеров прихода уже существуют. Пакет откатан.',
                details=dup_errors,
            )

        grouped: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        for r in parsed_rows:
            grouped.setdefault(r['receipt_number'], []).append(r)

        created_docs: list[ImportedReceiptInfo] = []
        total_lines = 0
        for number, lines in grouped.items():
            header_row = conn.execute(
                'INSERT INTO receipts (number) VALUES (%s) RETURNING id, number, status',
                (number,),
            ).fetchone()
            receipt_id = header_row['id']
            for line in lines:
                conn.execute(
                    '''
                    INSERT INTO receipt_lines (receipt_id, material_id, location_id, quantity)
                    VALUES (%s, %s, %s, %s)
                    ''',
                    (
                        receipt_id,
                        materials_map[line['sku']]['id'],
                        locations_map[line['location_address']]['id'],
                        line['quantity'],
                    ),
                )
                total_lines += 1
            created_docs.append(
                ImportedReceiptInfo(
                    id=receipt_id,
                    number=header_row['number'],
                    status=header_row['status'],
                    line_count=len(lines),
                )
            )

        return (
            CsvImportResponse(
                created_receipts=len(created_docs),
                created_lines=total_lines,
                receipts=created_docs,
            ),
            conn.info.user,
        )

    try:
        result, db_actor = db.run_tx(_op)
    except psycopg.Error as exc:
        raise map_pg_error(exc) from exc

    log_app_action(
        user,
        'import.receipts_csv',
        db_actor=db_actor,
        entity='receipts',
        extra={
            'filename': file.filename,
            'created_receipts': result.created_receipts,
            'created_lines': result.created_lines,
        },
    )
    return result
