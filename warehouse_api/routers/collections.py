from typing import Literal

from fastapi import Query

from ..errors import ApiError


class CollectionQuery:
    def __init__(
        self,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0, le=9223372036854775807),
        sort_by: str | None = Query(default=None, description='Поле сортировки'),
        sort_order: Literal['asc', 'desc'] | None = Query(default=None),
    ) -> None:
        self.limit = limit
        self.offset = offset
        self.sort_by = sort_by
        self.sort_order = sort_order

    def sql(self, fields: dict[str, str], default: str, *tie_breakers: str, descending: bool = False) -> str:
        field = default if self.sort_by is None else self.sort_by
        if field not in fields:
            raise ApiError(
                status_code=422,
                code='INVALID_SORT_FIELD',
                message=f'Допустимые поля сортировки: {", ".join(fields)}.',
            )
        default_order = 'desc' if descending and self.sort_by is None else 'asc'
        order = self.sort_order or default_order
        columns = dict.fromkeys((fields[field], *tie_breakers))
        ordering = ', '.join(f'{column} {order}' for column in columns)
        return f'ORDER BY {ordering} LIMIT %(limit)s OFFSET %(offset)s'

    def params(self) -> dict[str, int]:
        return {'limit': self.limit, 'offset': self.offset}
