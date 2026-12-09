# Развёртывание и передача части базы данных

Реализация проверена на PostgreSQL 16.15 и Python 3.13. Команды выполняются из корня репозитория. Для локальной работы достаточно существующей отдельной базы с правом создания схем. Docker Compose общего проекта ведёт участник № 3.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-db.txt
$env:WAREHOUSE_DSN = 'host=127.0.0.1 port=5432 dbname=warehouse user=warehouse'
# Пароль при необходимости задаётся стандартными средствами libpq.
.\.venv\Scripts\python.exe -m warehouse_db --schema warehouse migrate
```

Ниже `python` означает Python окружения с установленной зависимостью `requirements-db.txt`. Подключение читается из `WAREHOUSE_DSN` или стандартных переменных libpq. `--schema` задаёт схему PostgreSQL, API использует тот же `search_path`. Номера миграций записываются в `schema_migrations`. Повторный запуск применяет только отсутствующие версии.

## Данные и сверка

```powershell
python -m warehouse_db --schema warehouse_fixture_control load control
python -m warehouse_db --schema warehouse_fixture_study load study --size 120 --seed 42
python -m warehouse_db --schema warehouse_fixture_load load load --size 12000 --seed 42
python -m warehouse_db --schema warehouse_fixture_control reconcile
python -m warehouse_db --schema warehouse_fixture_study reconcile
python -m warehouse_db --schema warehouse_fixture_load reconcile
```

`--size` задаёт число сценариев прихода и заявки. Каждый сценарий включает приход, перемещение между ячейками и заявку. У выполненных заявок отпуск может затрагивать несколько ячеек и более ранние партии. Нагрузочный набор распределён по 240 регулярно используемым материалам и шести цехам на протяжении примерно 500 дней. `THRESHOLD` с остатком и порогом 30 выделен отдельно. Один и тот же размер и seed дают одинаковые данные и ID. Повторно загружай в свежую схему или явно добавь `--replace` для пересоздания данных в выделенной `warehouse_fixture_*`. После замены кэш расхода требуется обновить.

| Таблица | Контрольный | Учебный | Нагрузочный |
|---|---:|---:|---:|
| `material_categories` | 1 | 3 | 3 |
| `units` | 1 | 3 | 3 |
| `materials` | 3 | 16 | 241 |
| `shops` | 2 | 6 | 6 |
| `locations` | 2 | 48 | 48 |
| `receipts` | 2 | 121 | 12 001 |
| `receipt_lines` | 2 | 121 | 12 001 |
| `lots` | 2 | 121 | 12 001 |
| `stock_balances` | 3 | 241 | 24 001 |
| `stock_movements` | 6 | 538 | 49 033 |
| `issue_requests` | 6 | 120 | 12 000 |
| `issue_request_lines` | 7 | 156 | 15 600 |
| `issues` | 2 | 84 | 8 400 |
| `issue_lines` | 2 | 84 | 8 400 |
| **Всего операционных строк** | **32** | **1586** | **153 437** |

Контрольный набор — январь и февраль 2025 г. Партия 1 материала `ROD` приходит на 100 кг в А-02-03. После перемещения 40 кг и отпуска 60 кг из А и 10 кг из Б в А остаётся ноль, в Б — 30 кг. У `WIRE` нет движений, `SHEET` израсходован в феврале до нуля. `Q-0000003` согласована и ожидает отпуск. Подтверждённый результат сверки для каждого набора — `[]`, код выхода 0.

## Обновление наполненной версии 001

```powershell
python -m warehouse_db --schema warehouse_fixture_upgrade load control --legacy
python -m warehouse_db --schema warehouse_fixture_upgrade migrate --target 2
python -m warehouse_db --schema warehouse_fixture_upgrade reconcile
python -m warehouse_db --schema warehouse_fixture_upgrade migrate
python -m unittest discover -s tests -v
```

`--legacy` загружает данные без `min_stock`. Автотест сравнивает все исходные поля 14 таблиц до и после версии 002. Ожидаются те же строки, три новых значения `0.000` и ноль различий при сверке. Отрицательное значение и `NaN` отклоняются. Повторное применение миграций сохраняет все уже применённые версии. Для 002 следует учитывать время получения блокировки `ALTER TABLE` на заполненной системе. [Документация ALTER TABLE](https://www.postgresql.org/docs/16/sql-altertable.html)

## Отчёты, проверка свежести и интеграция

```powershell
python -m warehouse_db --schema warehouse_fixture_control report stock_by_sku '{"sku":"ROD"}'
python -m warehouse_db --schema warehouse_fixture_control report monthly_consumption '{"sku":"ROD","month_from":"2025-01-01","month_to":"2025-04-01"}'
python -m warehouse_db --schema warehouse_fixture_control refresh
python -m unittest discover -s tests -v -k test_materialized_view_refresh
```

Тест обновления поднимает отдельную схему, читает 70 кг в `mv_daily_consumption` за 5 января по `ROD` и цеху `MECH`, добавляет отпуск 5 кг из остатка Б-02-03, проверяет старые 70 кг в кэше и новые 75 кг после `refresh`. Расход в живых отчётах меняется при проведении. В тесте операции откатываются, а тестовая схема удаляется автоматически.

С версии 004 интеграционный тест сам создаёт пустую схему, загружает draft_receipt.sql и выполняет operations.sql. Месяц отчёта определяется по времени фактического отпуска в Москве. Ожидаются 30 кг в Б-02-03, расход 70 кг и пустая сверка. Для исторических снимков load временно отключает только триггеры защиты строк внутри транзакции владельца. Проверки внешних ключей и сверка остаются включёнными.

### Права приложения и показы

Администратор создаёт отдельную роль warehouse_api с LOGIN и настраивает аутентификацию. Владелец схемы применяет миграции и выдаёт права. Для теста роли задайте WAREHOUSE_API_DSN для этого логина в той же базе. Тест выдаёт права в своей временной схеме и открывает второе подключение.

```powershell
psql "$env:WAREHOUSE_DSN" -v ON_ERROR_STOP=1 -v schema=warehouse -v api_role=warehouse_api -f db/maintenance/grant_api.sql
$env:WAREHOUSE_API_DSN = 'host=127.0.0.1 dbname=warehouse user=warehouse_api'
python -m unittest discover -s tests -v
```

| Показ | Команда | Наблюдаемый результат |
|---|---|---|
| Проведение | `python -m unittest discover -s tests -v -k test_team_operations` | Приход 100 кг, перенос 40 кг, отпуск 70 кг, остаток 30 кг |
| Полный откат | `python -m unittest discover -s tests -v -k test_rollback` | Внутри транзакции видны отпуск и аудит. После ошибки деления на ноль второе подключение видит исходные таблицы |
| Конкурентный отпуск | `python -m unittest discover -s tests -v -k test_competing` | pg_blocking_pids подтверждает ожидание. Один отпуск проведён даже при повторе той же заявки |

Индивидуальный вклад участника № 2 включает миграцию 004, права приложения, адаптацию исторического загрузчика, штатный сценарий и проверки блокировок и отката. На PostgreSQL 16.6 исходный набор дал семь успешных тестов и один пропуск. Подробности реализации приведены в [пояснительной записке участника № 2](warehouse-participant-2-note.docx).

Для API доступны [контракт интеграции](contract.md), [параметры и типы результатов](reports.md), [ER-диаграмма](er.md) и [словарь](dictionary.md). [Замеры и планы](performance.md) воспроизводятся командой из отчёта о производительности.
