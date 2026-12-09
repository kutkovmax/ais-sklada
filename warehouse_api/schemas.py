from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, WithJsonSchema

from .security import Role

MAX_NUMERIC_18_3 = Decimal('999999999999999.999')
QUANT_3 = Decimal('0.001')
PLAIN_DECIMAL_RE = re.compile(r'^[+-]?\d+(?:\.\d+)?$')


def serialize_decimal(value: Decimal) -> str:
    return format(value, 'f')


def serialize_optional_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, 'f')


DecimalStr = Annotated[
    Decimal,
    PlainSerializer(serialize_decimal, return_type=str, when_used='json'),
    WithJsonSchema({'type': 'string', 'format': 'decimal', 'example': '100.000'}),
]

OptionalDecimalStr = Annotated[
    Decimal | None,
    PlainSerializer(serialize_optional_decimal, return_type=str | None, when_used='json'),
    WithJsonSchema({'anyOf': [{'type': 'string', 'format': 'decimal'}, {'type': 'null'}]}),
]


def parse_positive_numeric_18_3(value: Any) -> Decimal:
    return _parse_numeric_18_3(value, allow_zero=False)


def parse_nonnegative_numeric_18_3(value: Any) -> Decimal:
    return _parse_numeric_18_3(value, allow_zero=True)


def _parse_numeric_18_3(value: Any, *, allow_zero: bool) -> Decimal:
    if isinstance(value, bool):
        raise ValueError('Количество должно быть числом, а не булевым значением')
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if value != value or value in (float('inf'), float('-inf')):
            raise ValueError('Количество должно быть конечным числом')
        dec = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        if not text or not PLAIN_DECIMAL_RE.fullmatch(text):
            raise ValueError('Количество должно быть десятичным числом с точкой (например, 100.000)')
        try:
            dec = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError('Некорректное десятичное значение количества') from exc
    else:
        raise ValueError('Количество должно быть десятичным числом или строкой')

    if not dec.is_finite():
        raise ValueError('Количество должно быть конечным числом')
    if dec < 0 or (dec == 0 and not allow_zero):
        message = 'Количество должно быть неотрицательным' if allow_zero else 'Количество должно быть строго больше нуля'
        raise ValueError(message)
    if dec > MAX_NUMERIC_18_3:
        raise ValueError('Количество превышает допустимый предел numeric(18,3)')
    quantized = dec.quantize(QUANT_3)
    if quantized != dec:
        raise ValueError('Количество не может содержать более 3 знаков после запятой (без округления)')
    return quantized


PositiveQuantity = Annotated[
    Decimal,
    BeforeValidator(parse_positive_numeric_18_3),
    PlainSerializer(serialize_decimal, return_type=str, when_used='json'),
    WithJsonSchema({'type': 'string', 'format': 'decimal', 'example': '100.000'}),
]


def validate_non_empty_text(value: str) -> str:
    stripped = value.strip()
    if '\x00' in stripped:
        raise ValueError('Поле не может содержать нулевой символ')
    if not stripped:
        raise ValueError('Поле не может быть пустым')
    return stripped


NonEmptyText = Annotated[str, AfterValidator(validate_non_empty_text)]


def require_tz_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Время должно быть передано в формате ISO 8601 со смещением часового пояса')
    return value


AwareDatetime = Annotated[datetime, AfterValidator(require_tz_aware)]


class ApiModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


# --- Auth ---


class LoginRequest(ApiModel):
    username: NonEmptyText
    password: str = Field(min_length=1)


class UserProfile(BaseModel):
    id: int
    username: str
    full_name: str
    role: Role
    shop_id: int | None
    shop_code: str | None
    shop_name: str | None
    is_active: bool


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = 'bearer'
    expires_in: int
    user: UserProfile


# --- Catalogs & Stock ---


class MaterialUpdate(ApiModel):
    sku: NonEmptyText
    name: NonEmptyText
    category_id: int = Field(gt=0)
    min_stock: Annotated[Decimal, BeforeValidator(parse_nonnegative_numeric_18_3)] = Decimal(0)
    is_active: bool = True


class MaterialCreate(MaterialUpdate):
    unit_id: int = Field(gt=0)


class LocationWrite(ApiModel):
    address: NonEmptyText
    is_active: bool = True


class ShopWrite(ApiModel):
    code: NonEmptyText
    name: NonEmptyText


class MaterialItem(BaseModel):
    id: int
    sku: str
    name: str
    category_id: int
    category_code: str
    category_name: str
    unit_id: int
    unit_code: str
    unit_name: str
    is_active: bool
    min_stock: DecimalStr


class LocationItem(BaseModel):
    id: int
    address: str
    is_active: bool


class ShopItem(BaseModel):
    id: int
    code: str
    name: str


class StockBalanceItem(BaseModel):
    location_id: int
    address: str
    material_id: int
    sku: str
    material_name: str
    lot_id: int
    received_at: datetime
    quantity: DecimalStr
    unit: str


# --- Receipts ---


class ReceiptLineCreate(ApiModel):
    material_id: int = Field(gt=0)
    location_id: int = Field(gt=0)
    quantity: PositiveQuantity


class ReceiptLinePatch(ApiModel):
    material_id: int | None = Field(default=None, gt=0)
    location_id: int | None = Field(default=None, gt=0)
    quantity: PositiveQuantity | None = None


class DraftHeaderPatch(ApiModel):
    number: NonEmptyText


class ReceiptCreate(ApiModel):
    number: NonEmptyText
    lines: list[ReceiptLineCreate] = Field(min_length=1)


class ReceiptLinesReplace(ApiModel):
    lines: list[ReceiptLineCreate] = Field(min_length=1)


class ReceiptLineResponse(BaseModel):
    id: int
    receipt_id: int
    material_id: int
    sku: str
    material_name: str
    unit: str
    location_id: int
    location_address: str
    quantity: DecimalStr
    lot_id: int | None = None
    received_at: datetime | None = None


class ReceiptSummary(BaseModel):
    id: int
    number: str
    status: str
    created_at: datetime
    posted_at: datetime | None
    line_count: int


class ReceiptDetail(BaseModel):
    id: int
    number: str
    status: str
    created_at: datetime
    posted_at: datetime | None
    lines: list[ReceiptLineResponse]


# --- CSV Import ---


class ImportedReceiptInfo(BaseModel):
    id: int
    number: str
    status: str
    line_count: int


class CsvImportResponse(BaseModel):
    created_receipts: int
    created_lines: int
    receipts: list[ImportedReceiptInfo]


# --- Transfers ---


class TransferCreate(ApiModel):
    lot_id: int = Field(gt=0)
    from_location_id: int = Field(gt=0)
    to_location_id: int = Field(gt=0)
    quantity: PositiveQuantity


class TransferResponse(BaseModel):
    movement_id: int
    lot_id: int
    from_location_id: int
    from_address: str
    to_location_id: int
    to_address: str
    quantity: DecimalStr
    moved_at: datetime


# --- Issue Requests ---


class IssueRequestLineCreate(ApiModel):
    material_id: int = Field(gt=0)
    quantity: PositiveQuantity


class IssueRequestLinePatch(ApiModel):
    material_id: int | None = Field(default=None, gt=0)
    quantity: PositiveQuantity | None = None


class IssueRequestCreate(ApiModel):
    number: NonEmptyText
    shop_id: int | None = Field(default=None, gt=0)
    lines: list[IssueRequestLineCreate] = Field(min_length=1)


class IssueRequestLinesReplace(ApiModel):
    lines: list[IssueRequestLineCreate] = Field(min_length=1)


class IssueRequestLineResponse(BaseModel):
    id: int
    request_id: int
    material_id: int
    sku: str
    material_name: str
    unit: str
    quantity: DecimalStr


class IssueRequestSummary(BaseModel):
    request_id: int
    request_number: str
    shop_id: int
    shop_name: str
    status: str
    created_at: datetime
    submitted_at: datetime | None
    approved_at: datetime | None
    rejected_at: datetime | None
    issue_id: int | None
    issue_number: str | None
    posted_at: datetime | None


class IssueRequestDetail(IssueRequestSummary):
    lines: list[IssueRequestLineResponse]


# --- Issues & Breakdown ---


class IssueAllocationItem(BaseModel):
    movement_id: int
    lot_id: int
    material_id: int
    sku: str
    material_name: str
    unit: str
    from_location_id: int
    address: str
    quantity: DecimalStr
    moved_at: datetime


class IssueLineBreakdown(BaseModel):
    issue_line_id: int
    request_line_id: int
    requested_material_id: int
    requested_sku: str
    requested_material_name: str
    requested_unit: str
    requested_quantity: DecimalStr
    allocations: list[IssueAllocationItem]


class IssueSummary(BaseModel):
    id: int
    number: str
    request_id: int
    request_number: str
    shop_id: int
    shop_name: str
    posted_at: datetime


class IssueDetail(IssueSummary):
    lines: list[IssueLineBreakdown]


# --- Reports ---


class StockBySkuRow(BaseModel):
    address: str
    lot_id: int
    received_at: datetime
    quantity: DecimalStr
    unit: str


class BelowMinStockRow(BaseModel):
    sku: str
    material_name: str
    unit: str
    quantity: DecimalStr
    min_stock: DecimalStr
    shortage: DecimalStr


class ApprovedQueueRow(BaseModel):
    request_number: str
    shop_name: str
    approved_at: datetime
    line_count: int


class AgedLotsRow(BaseModel):
    lot_id: int
    received_at: datetime


class ConsumptionByShopRow(BaseModel):
    shop_code: str
    shop_name: str
    quantity: DecimalStr
    unit: str
    issue_count: int


class LotLocationHistoryRow(BaseModel):
    movement_id: int
    movement_type: str
    moved_at: datetime
    quantity_in: DecimalStr
    quantity_out: DecimalStr
    opening_quantity: DecimalStr
    balance_after: DecimalStr


class MonthlyConsumptionRow(BaseModel):
    month: date
    sku: str
    unit: str
    quantity: DecimalStr
    previous_quantity: OptionalDecimalStr
    change_quantity: OptionalDecimalStr
    change_pct: OptionalDecimalStr


class ShopFulfillmentRow(BaseModel):
    shop_code: str
    shop_name: str
    request_count: int
    fulfilled_count: int
    fulfillment_pct: OptionalDecimalStr
    avg_hours: OptionalDecimalStr
    fulfillment_rank: int | None


class DailyConsumptionRow(BaseModel):
    day: date
    material_id: int
    sku: str
    unit: str
    shop_id: int
    shop_code: str
    shop_name: str
    quantity: DecimalStr
    issue_count: int


class DailyConsumptionResponse(BaseModel):
    initialized: bool
    as_of: datetime | None
    message: str | None = None
    items: list[DailyConsumptionRow]
