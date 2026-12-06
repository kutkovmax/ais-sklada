# SQL-отчёты и контракты API

Файлы находятся в `db/reports`. Пример Python – `conn.execute(read_sql('reports', 'stock_by_sku'), {'sku': 'ROD'})`. Для запроса без параметров вызови `conn.execute(query)`. `text` передаётся строкой, `bigint` и `integer` — целым, `numeric` — строкой с десятичной точкой, `timestamptz` — строкой ISO 8601 со смещением, `date` — строкой `YYYY-MM-DD`. `NULL` передаётся как `null`. Окна времени полуоткрытые `[start, end)`. Для диапазона указывай `start < end`, а границы календарных месяцев — первым числом месяца. Расход учитывается только по `ISSUE`.

| Файл | Пользователь, параметры | Поля ответа |
|---|---|---|
| `stock_by_sku.sql` | Кладовщик. `sku text` | `address text` — адрес, `lot_id bigint` — партия, `received_at timestamptz` — поступление, `quantity numeric` — положительный остаток, `unit text` — код единицы |
| `below_min_stock.sql` | Начальник склада. Без параметров | `sku text`, `material_name text`, `unit text`, `quantity numeric` — остаток по складу, `min_stock numeric` — порог, `shortage numeric` — недостающее до порога количество |
| `approved_queue.sql` | Кладовщик. Без параметров | `request_number text` — номер заявки, `shop_name text` — цех, `approved_at timestamptz` — согласование, `line_count bigint` — число строк заявки |
| `aged_lots.sql` | Начальник склада. `sku text`, `days integer` (≥ 0), `as_of timestamptz` | `lot_id bigint` — партия, `received_at timestamptz` — поступление |
| `consumption_by_shop.sql` | Начальник склада и аналитик. `sku text`, `start/end timestamptz` | `shop_code text`, `shop_name text`, `quantity numeric` — фактический расход, `unit text`, `issue_count bigint` — число разных документов отпуска |
| `lot_location_history.sql` | Кладовщик и аудитор. `lot_id bigint`, `location_id bigint`, `start/end timestamptz` (`NULL` для открытой границы, ключи передаются явно) | `movement_id bigint`, `movement_type text`, `moved_at timestamptz`, `quantity_in numeric`, `quantity_out numeric`, `opening_quantity numeric` — остаток перед началом окна, `balance_after numeric` — остаток после события |
| `monthly_consumption.sql` | Аналитик. `month_from/month_to date`, `sku text` (`NULL` для всех материалов) | `month date` — начало месяца, `sku text`, `unit text`, `quantity numeric` — расход, `previous_quantity numeric` — расход прошлого месяца, `change_quantity numeric` — абсолютное изменение, `change_pct numeric` — изменение в процентах |
| `shop_fulfillment.sql` | Начальник склада. `start/end timestamptz` | `shop_code text`, `shop_name text`, `request_count bigint` — поданные заявки, `fulfilled_count bigint` — выполненные к концу периода, `fulfillment_pct numeric` — процент, `avg_hours numeric` — среднее часов между согласованием и проведением, `fulfillment_rank bigint` — место |

## Границы, пустые случаи и единицы измерения

1. Остатки по артикулу возвращают `[]` для неизвестного артикула, нулевых остатков и материала без истории. Архивный материал с положительным остатком виден.
2. Отчёт ниже минимума включает только активные материалы. Отсутствующие остатки считаются нулём. Равенство порогу исключается. При отсутствии дефицита возвращается `[]`.
3. Очередь включает текущий статус `APPROVED` и отсутствие документа независимо от записей в истории. При пустой очереди возвращается `[]`. Сортировка по времени согласования и ID заявки.
4. Возраст измеряется интервалами по 24 часа. Порог строгий, остаток проверяется на момент выполнения запроса. `as_of` задаёт отсечку возраста и не восстанавливает исторический остаток. Без подходящей партии возвращается `[]`.
5. В расходе по цехам документы считаются один раз, даже если отпуск набран из нескольких ячеек или партий. Цехи без фактического расхода отсутствуют. При отсутствии расхода возвращается `[]`.
6. История считает начальный остаток по движениям строго до `start`, при открытом начале используется ноль. При одинаковом времени события сортируются по `movement_id`. Если в окне нет событий, возвращается `[]`, в том числе при ненулевом входящем остатке.
7. Месяцы в `Europe/Moscow`; сетка включает каждый выбранный материал, в том числе архивный. Пропуск заполняется нулём. У первого месяца `previous_quantity`, `change_quantity` и `change_pct` равны `NULL`. Если прошлый расход нулевой, абсолютная разница считается, а процент равен `NULL`. Неизвестный артикул или пустая сетка дают `[]`.
8. Заявка входит в период по `created_at`. Знаменатель включает текущие `SUBMITTED`, `APPROVED`, `REJECTED`, `ISSUED`. Факт считается по `issues.posted_at < end`. Статусы читаются в текущем состоянии, поэтому отчёт по прошлому периоду может измениться при поздней подаче ранее созданного черновика. Среднее считается только по выполненным заявкам. `RANK` использует долю до округления и пропускает места при равенстве. У цеха без заявок счётчики равны нулю, среднее, процент и ранг равны `NULL`. Если справочник цехов пуст, результат `[]`.

## Представления и свежесть

`v_stock_by_location` возвращает `location_id bigint`, `address text`, `material_id bigint`, `sku text`, `material_name text`, `lot_id bigint`, `received_at timestamptz`, `quantity numeric`, `unit text`. Включены нулевые строки.

`v_issue_request_progress` возвращает `request_id bigint`, `request_number text`, `shop_id bigint`, `shop_name text`, `status text`, `created_at/submitted_at/approved_at/rejected_at timestamptz`, `issue_id bigint`, `issue_number text`, `posted_at timestamptz`. Поля отпуска равны `NULL` до появления документа.

`mv_daily_consumption` возвращает `day date`, `material_id bigint`, `shop_id bigint`, `quantity numeric`, `issue_count bigint`. Код единицы для каждого `material_id` можно получить через `materials.unit_id → units.id`. Дату дня вычисляют по московскому времени.

Первое заполнение выполняется командой `python -m warehouse_db --schema warehouse refresh`. До него `refresh_daily_consumption.as_of` равен `NULL` и API отдаёт состояние «отчёт не обновлялся» без обращения к представлению. Следующие обновления используют `REFRESH ... CONCURRENTLY`. Момент `as_of` записывается непосредственно перед пересчётом и фиксируется вместе с новыми строками. Он обозначает начало обновления, а не время последнего отпуска или гарантию включения произвольной параллельной транзакции. API возвращает `as_of` и данные в одном ответе, читая их одной SQL-командой после инициализации или в транзакции `REPEATABLE READ`.
