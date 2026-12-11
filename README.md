# Склад-МехПром — АИС центрального склада машиностроительного предприятия

Информационная система учёта материалов на центральном складе машиностроительного предприятия:
- **PostgreSQL 16** — схема, миграции `001`–`007`, транзакционные функции `post_receipt`, `transfer_stock`, `post_issue` (FIFO, строгие блокировки, аудит, защита проведённых документов), 8 SQL-отчётов и материализованное представление дневного расхода.
- **FastAPI** — типизированный REST API с OpenAPI, JWT-аутентификацией, ролевым разграничением доступа (RBAC) и изоляцией по цехам, пакетным атомарным CSV-импортом черновиков прихода и всеми 8 готовыми отчётами + кэшем дневного расхода.
- **Docker Compose** — запуск PostgreSQL и FastAPI с чистого и существующего тома с отдельным шагом инициализации (создание роли API, миграции, выдача прав `grant_api.sql`, идемпотентная загрузка базовых справочников и демо-пользователей).

---

## Быстрый старт (Docker Compose)

1. Создайте `.env` из шаблона и задайте свои значения `POSTGRES_PASSWORD`, `WAREHOUSE_API_PASSWORD` и `WAREHOUSE_JWT_SECRET`. Независимые значения можно сгенерировать командой `openssl rand -hex 32`. Для демонстрационного сценария также задайте `WAREHOUSE_SEED_DEMO=true` и собственный `WAREHOUSE_DEMO_PASSWORD`.

```bash
cp .env.example .env
```

2. Запустите стек (PostgreSQL → одноразовый `db-init` с миграциями и правами → FastAPI):

```bash
docker compose up --build -d
```

3. Проверьте готовность сервисов:

```bash
docker compose ps
curl http://localhost:8000/health
```

Ожидаемый ответ `/health`:

```json
{"status":"ok","schema":"warehouse","db_user":"warehouse_api"}
```

4. Документация OpenAPI:
- Swagger UI: **http://localhost:8000/docs**
- ReDoc: **http://localhost:8000/redoc**
- OpenAPI JSON: **http://localhost:8000/openapi.json**

### Повторный запуск и сохранность данных

Данные PostgreSQL хранятся в постоянном томе `postgres_data`.
- Обычный перезапуск (`docker compose down && docker compose up -d`) **сохраняет все данные**, повторно прогоняет `db-init` (применяются только новые/пропущенные миграции, обновляются права `grant_api.sql`, справочники и демо-пользователи добавляются идемпотентно через `ON CONFLICT DO NOTHING`) и запускает API только после успешного завершения `db-init`.
- Полная очистка тома для старта с чистого окружения:

```bash
docker compose down -v
docker compose up --build -d
```

---

## Схемы PostgreSQL: рабочая `warehouse` и фикстурные `warehouse_fixture_*`

> **Важно:** API по умолчанию подключается к рабочей схеме **`warehouse`** (настраивается переменной `WAREHOUSE_SCHEMA`).
> CLI-команда `python -m warehouse_db --schema warehouse_fixture_* load ...` по контракту базы данных принимает **только выделенные схемы `warehouse_fixture_*`** (например, `warehouse_fixture_control`, `warehouse_fixture_study`, `warehouse_fixture_load`).
> Поэтому загрузка фикстур в `warehouse_fixture_control` **не затрагивает** рабочую схему `warehouse`, и обычный запуск API на `warehouse` эти данные не видит.

- В схеме `warehouse` при старте Compose (если `WAREHOUSE_SEED_DEMO=true`) скрипт `warehouse_api.seed` создаёт только **базовые справочники** (`MET`, `kg`, материалы `ROD`/`SHEET`/`WIRE`, цеха `MECH`/`ASM`, ячейки `А-02-03`/`Б-02-03`) и **демо-пользователей**, оставляя операционные таблицы чистыми для прохождения демонстрационного сценария.
- Если требуется подключить API к загруженной фикстурной схеме (например, `warehouse_fixture_control` для просмотра исторических отчётов):
  1. Загрузите фикстуру владельцем БД: `python -m warehouse_db --schema warehouse_fixture_control load control`
  2. Выдайте права роли API на эту схему: `psql "$WAREHOUSE_DSN" -v ON_ERROR_STOP=1 -v schema=warehouse_fixture_control -v api_role=warehouse_api -f db/maintenance/grant_api.sql`
  3. Добавьте демо-пользователей без изменения данных: `python -m warehouse_api.seed --schema warehouse_fixture_control --users-only`
  4. Укажите `WAREHOUSE_SCHEMA=warehouse_fixture_control` при запуске API.

---

## Разделение ролей PostgreSQL, аутентификация и матрица доступа

### Две роли PostgreSQL
1. **Владелец схемы (`POSTGRES_USER=warehouse` / `WAREHOUSE_DSN`)** — применяет миграции (`migrate`), выдаёт права (`db/maintenance/grant_api.sql`), создаёт пользователей (`warehouse_api.seed`), загружает фикстуры (`load`), выполняет сверку (`reconcile`) и обновляет материализованное представление (`refresh`).
2. **Непривилегированный логин API (`WAREHOUSE_API_USER=warehouse_api` / `WAREHOUSE_API_DSN`)** — используется сервисом FastAPI. Имеет только права из [db/maintenance/grant_api.sql](db/maintenance/grant_api.sql): `SELECT` по справочникам, документам, представлениям, `app_users`; создание, переименование и удаление черновиков `receipts`/`issue_requests` и правка их строк; запись в справочники материалов, ячеек и цехов; `UPDATE(status)` у `issue_requests`; `EXECUTE` на `post_receipt`, `transfer_stock`, `post_issue`. Прямая запись в `stock_balances`, `stock_movements`, `lots`, `issues`, `operation_audit` и `app_users` **запрещена на уровне PostgreSQL (`42501`)**.

### Аутентификация и JWT
- Пароли пользователей хранятся в таблице `app_users` (миграция `005_app_users.sql`) в виде стойких `scrypt`-хешей (`n=16384, r=8, p=1`, случайная соль 16 байт).
- Выдача токена: `POST /api/v1/auth/login` (JSON `{"username", "password"}`) или `POST /api/v1/auth/token` (OAuth2 form-data для кнопки **Authorize** в Swagger UI).
- Формат: подписанный JWT (`HS256`), секрет задаётся переменной `WAREHOUSE_JWT_SECRET`, срок действия — `WAREHOUSE_JWT_EXPIRE_MINUTES` (по умолчанию **60 минут**).
- Передача в защищённых запросах: заголовок `Authorization: Bearer <access_token>`.
- При каждом запросе сервер проверяет подпись/срок токена и актуальность/активность записи в `app_users`.
- В функции БД (`post_receipt`, `transfer_stock`, `post_issue`) передаётся `conn.info.user` (`warehouse_api`), поэтому в `operation_audit` фиксируется сервисный логин, а индивидуальные действия прикладных пользователей записываются в структурированный лог `warehouse_api.audit` (`app_user_id`, `username`, `role`, `shop_id`, `db_actor`).

### Демонстрационные пользователи

Создаются идемпотентно командой `python -m warehouse_api.seed --schema warehouse` (автоматически в `db-init`). Пароль задаётся через `WAREHOUSE_DEMO_PASSWORD`. Автоматическое создание включается через `WAREHOUSE_SEED_DEMO=true`. Если том уже содержит демо-аккаунты, задайте новый пароль явно командой `python -m warehouse_api.seed --users-only --rotate-demo-passwords` от имени владельца.

| Логин | Роль | Цех | Назначение |
|---|---|---|---|
| `storekeeper` | `STOREKEEPER` | — | Приходы, CSV-импорт, перемещения, проведение отпуска, оперативные отчёты |
| `head` | `WAREHOUSE_HEAD` | — | Согласование/отклонение заявок, просмотр документов, все отчёты и дневной кэш |
| `analyst` | `ANALYST` | — | Просмотр документов и вся аналитика (8 отчётов + дневной кэш) |
| `shop_mech` | `SHOP_EMPLOYEE` | `MECH` | Создание, правка и подача заявок только Механического цеха |
| `shop_asm` | `SHOP_EMPLOYEE` | `ASM` | Создание, правка и подача заявок только Сборочного цеха |

### Матрица доступа «роль → действие → область данных»

| Роль | Справочники и остатки | Приход и CSV-импорт | Перемещение | Заявки | Отпуск и разбивка | Отчёты |
|---|---|---|---|---|---|---|
| `SHOP_EMPLOYEE` | Материалы, ячейки, остатки, **только свой цех** | Нет | Нет | CRUD черновика, подача, чтение **только своего цеха** | Чтение **только своего цеха** | Нет |
| `WAREHOUSE_HEAD` | Чтение остатков, управление материалами, ячейками и цехами | Чтение | Нет | Чтение всех; согласование (`approve`), отклонение (`reject`) | Чтение всех | Все 8 отчётов + `daily-consumption` |
| `STOREKEEPER` | Все | CRUD черновиков и строк, CSV-импорт, `post` | `POST /api/v1/transfers` | Чтение всех | Проведение (`issue`), чтение всех | `stock-by-sku`, `below-min-stock`, `approved-queue`, `aged-lots`, `lot-location-history` |
| `ANALYST` | Все | Чтение | Нет | Чтение всех | Чтение всех | Все 8 отчётов + `daily-consumption` |

---

## Формат пакетного CSV-импорта (`POST /api/v1/imports/receipts-csv`)

- **Роль:** `STOREKEEPER`.
- **Кодировка:** `UTF-8` (поддерживается BOM).
- **Разделитель:** запятая `,`.
- **Обязательные колонки:** `receipt_number,sku,location_address,quantity`.
- **Лимиты:** до 5 МиБ (`WAREHOUSE_CSV_MAX_BYTES`) и до 10 000 строк (`WAREHOUSE_CSV_MAX_ROWS`).
- **Количества:** разбираются как `Decimal`; неположительные значения, нечисловые строки и значения с более чем 3 знаками после запятой или выше `999999999999999.999` отклоняются без округления.
- **Группировка и статус:** несколько строк с одним `receipt_number` создают один приходный документ со статусом `DRAFT`. Партии, движения и остатки появляются только после штатного проведения (`POST /api/v1/receipts/{id}/post`).
- **Атомарность и повторная загрузка:** весь пакет выполняется в одной транзакции `READ COMMITTED`. Ошибка в любой строке (`422` с массивом `{row, field, reason}`) или совпадение с уже существующим `receipt_number` (`409 Conflict`, `CSV_DUPLICATE_RECEIPT_NUMBER`) полностью откатывает пакет.

Готовые примеры CSV:
- [examples/receipts_demo.csv](examples/receipts_demo.csv) — контрольный приход 100 кг `ROD` в `А-02-03`:
  ```csv
  receipt_number,sku,location_address,quantity
  R-DEMO-001,ROD,А-02-03,100.000
  ```
- [examples/receipts_multiline.csv](examples/receipts_multiline.csv) — пакет из двух документов (один многострочный, один однострочный).

---

## Маппинг ошибок PostgreSQL (`SQLSTATE`) в HTTP-ответы

Формат тела ошибки:

```json
{
  "error": {
    "code": "INSUFFICIENT_STOCK",
    "message": "Недостаточно доступного остатка.",
    "sqlstate": "W0001",
    "details": null
  }
}
```

| `SQLSTATE` | HTTP | Код (`error.code`) | Пояснение |
|---|---:|---|---|
| `W0001` | `409` | `INSUFFICIENT_STOCK` | Недостаточно доступного остатка (заявка остаётся `APPROVED`). |
| `W0002` | `404` / `409` | `NOT_FOUND` / `INVALID_DOCUMENT_STATE` | `404` только при подтверждённом отсутствии объекта; `409` если документ пуст или недопустим переход/состояние. |
| `W0003` | `409` | `ALREADY_POSTED` | Документ уже проведён; в `details.read_url` возвращается путь чтения сохранённого результата. |
| `W0004` | `422` | `INVALID_LOCATION` | Ячейки отсутствуют, неактивны или совпадают при перемещении. |
| `W0005` | `422` | `INVALID_LOT_OR_MATERIAL` | Партия отсутствует или материал неактивен. |
| `22003` | `422` | `INVALID_QUANTITY` | Количество некорректно (`numeric(18,3)` > 0). |
| `42501` | `403` | `DB_PERMISSION_DENIED` | Действие запрещено / неверно настроен логин БД (детали только в серверном логе). |
| `55P03`, `40P01`, `40001` | `503` | `TRANSIENT_CONFLICT` | Временный конфликт после ограниченного числа повторов всей транзакции. |

---

## Демонстрационный сценарий (контрольный прогон до 30 кг в `Б-02-03`)

Сценарий рассчитан на чистую схему `warehouse` с включённым демонаполнением после `docker compose up --build -d`.
**вход → CSV-импорт черновика (100 кг `ROD` в `А-02-03`) → проведение прихода → перемещение 40 кг в `Б-02-03` → заявка цеха на 70 кг и согласование → отпуск → просмотр разбивки и остатка (30 кг в `Б-02-03`) → сверка `reconcile` (`[]`) → обновление кэша и отчёты.**

```bash
BASE="http://localhost:8000"

# 1. Вход кладовщика, сотрудника цеха MECH и начальника склада
read -rs -p 'Пароль демо-пользователей: ' WAREHOUSE_DEMO_PASSWORD
printf '\n'
export WAREHOUSE_DEMO_PASSWORD

login() {
  python3 -c 'import json, os, sys; print(json.dumps({"username": sys.argv[1], "password": os.environ["WAREHOUSE_DEMO_PASSWORD"]}))' "$1" |
    curl -fsS -X POST "$BASE/api/v1/auth/login" -H "Content-Type: application/json" --data-binary @- |
    python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])'
}
STORE_TOKEN=$(login storekeeper)
MECH_TOKEN=$(login shop_mech)
HEAD_TOKEN=$(login head)
unset WAREHOUSE_DEMO_PASSWORD

# 2. CSV-импорт черновика прихода (100 кг ROD в А-02-03)
RECEIPT_ID=$(curl -sS -X POST "$BASE/api/v1/imports/receipts-csv" \
  -H "Authorization: Bearer $STORE_TOKEN" \
  -F "file=@examples/receipts_demo.csv" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d["receipts"][0]["id"])')

# 3. Проведение прихода через post_receipt
LOT_ID=$(curl -sS -X POST "$BASE/api/v1/receipts/$RECEIPT_ID/post" \
  -H "Authorization: Bearer $STORE_TOKEN" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d["lines"][0]["lot_id"])')

# Узнаем ID ячеек А-02-03, Б-02-03 и материала ROD
LOC_A=$(curl -sS "$BASE/api/v1/locations?address=%D0%90-02-03" -H "Authorization: Bearer $STORE_TOKEN" | python3 -c 'import sys,json; print(json.load(sys.stdin)[0]["id"])')
LOC_B=$(curl -sS "$BASE/api/v1/locations?address=%D0%91-02-03" -H "Authorization: Bearer $STORE_TOKEN" | python3 -c 'import sys,json; print(json.load(sys.stdin)[0]["id"])')
MAT_ROD=$(curl -sS "$BASE/api/v1/materials?sku=ROD" -H "Authorization: Bearer $STORE_TOKEN" | python3 -c 'import sys,json; print(json.load(sys.stdin)[0]["id"])')

# 4. Перемещение 40 кг из А-02-03 в Б-02-03 через transfer_stock
curl -sS -X POST "$BASE/api/v1/transfers" \
  -H "Authorization: Bearer $STORE_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"lot_id\":$LOT_ID,\"from_location_id\":$LOC_A,\"to_location_id\":$LOC_B,\"quantity\":\"40.000\"}"

# 5. Сотрудник цеха MECH создаёт черновик заявки на 70 кг ROD и подаёт его
REQ_ID=$(curl -sS -X POST "$BASE/api/v1/requests" \
  -H "Authorization: Bearer $MECH_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"number\":\"Q-DEMO-001\",\"lines\":[{\"material_id\":$MAT_ROD,\"quantity\":\"70.000\"}]}" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["request_id"])')

curl -sS -X POST "$BASE/api/v1/requests/$REQ_ID/submit" \
  -H "Authorization: Bearer $MECH_TOKEN"

# 6. Начальник склада согласовывает заявку
curl -sS -X POST "$BASE/api/v1/requests/$REQ_ID/approve" \
  -H "Authorization: Bearer $HEAD_TOKEN"

# 7. Кладовщик проводит отпуск по FIFO через post_issue
ISSUE_ID=$(curl -sS -X POST "$BASE/api/v1/requests/$REQ_ID/issue" \
  -H "Authorization: Bearer $STORE_TOKEN" | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')

# 8. Просмотр фактической разбивки отпуска (60 кг из А-02-03 и 10 кг из Б-02-03)
curl -sS "$BASE/api/v1/issues/$ISSUE_ID" -H "Authorization: Bearer $STORE_TOKEN" | python3 -m json.tool

# 9. Просмотр остатка по артикулу ROD (ожидается 30.000 кг в Б-02-03)
curl -sS "$BASE/api/v1/reports/stock-by-sku?sku=ROD" -H "Authorization: Bearer $STORE_TOKEN" | python3 -m json.tool

# 10. Проверка дневного кэша до обновления (initialized: false, as_of: null)
curl -sS "$BASE/api/v1/reports/daily-consumption" -H "Authorization: Bearer $HEAD_TOKEN" | python3 -m json.tool
```

Проверка сверки остатков с журналом и обновление материализованного представления (от имени владельца БД):

```bash
# Сверка остатков с журналом движений (ожидается [])
docker compose run --rm --no-deps \
  -e WAREHOUSE_DSN="host=db port=5432 dbname=warehouse user=warehouse password=${POSTGRES_PASSWORD}" \
  db-init python -m warehouse_db --schema warehouse reconcile

# Обновление кэша дневного расхода
docker compose run --rm --no-deps \
  -e WAREHOUSE_DSN="host=db port=5432 dbname=warehouse user=warehouse password=${POSTGRES_PASSWORD}" \
  db-init python -m warehouse_db --schema warehouse refresh

# Повторный запрос дневного кэша (initialized: true, as_of != null, 70.000 кг по ROD/MECH)
curl -sS "$BASE/api/v1/reports/daily-consumption" -H "Authorization: Bearer $HEAD_TOKEN" | python3 -m json.tool
```

---

## Локальный запуск, миграции, фикстуры, отчёты и тесты

Установка зависимостей (БД + API):

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-api.txt
```

Настройте пароли обеих ролей в локальном `.pgpass` и экспортируйте `WAREHOUSE_DEMO_PASSWORD`, если нужны демо-пользователи. Затем задайте параметры подключения.

```bash
export WAREHOUSE_DSN="host=127.0.0.1 port=5432 dbname=warehouse user=warehouse"
export WAREHOUSE_API_DSN="host=127.0.0.1 port=5432 dbname=warehouse user=warehouse_api"
export WAREHOUSE_SCHEMA="warehouse"
export WAREHOUSE_JWT_SECRET="$(openssl rand -hex 32)"
```

Основные команды управления БД (из корня репозитория):

```bash
# Миграции, выдача прав и загрузка базовых справочников + демо-пользователей
python -m warehouse_db --schema warehouse migrate
psql "$WAREHOUSE_DSN" -v ON_ERROR_STOP=1 -v schema=warehouse -v api_role=warehouse_api -f db/maintenance/grant_api.sql
python -m warehouse_api.seed --schema warehouse

# Загрузка контрольного набора в отдельную фикстурную схему и сверка
python -m warehouse_db --schema warehouse_fixture_control load control
python -m warehouse_db --schema warehouse_fixture_control reconcile

# Обновление материализованного представления дневного расхода (от владельца)
python -m warehouse_db --schema warehouse refresh

# Запуск всех автотестов (БД + операции + API + RBAC + CSV + все 8 отчётов)
python -m unittest discover -s tests -v

# Запуск FastAPI локально
uvicorn warehouse_api.asgi:app --host 0.0.0.0 --port 8000 --reload
```

---

## Список API-эндпоинтов

- **Система и аутентификация:** `GET /health`, `POST /api/v1/auth/login`, `POST /api/v1/auth/token`, `GET /api/v1/auth/me`
- **Справочники и остатки:** списки `/api/v1/materials`, `/api/v1/locations`, `/api/v1/shops`, `GET /api/v1/stock`. Для трёх справочников есть `GET /{id}`, а начальник склада может использовать `POST`, `PUT /{id}` и `DELETE /{id}`. Ссылки из складских документов блокируют удаление.
- **Приход:** `GET /api/v1/receipts`, `POST /api/v1/receipts`, `GET/PATCH/DELETE /api/v1/receipts/{id}`, `PUT/POST /api/v1/receipts/{id}/lines`, `PATCH/DELETE /api/v1/receipts/{id}/lines/{line_id}`, `POST /api/v1/receipts/{id}/post`
- **Пакетный CSV-импорт:** `POST /api/v1/imports/receipts-csv`
- **Перемещение:** `POST /api/v1/transfers`
- **Заявки:** `GET /api/v1/requests`, `POST /api/v1/requests`, `GET/PATCH/DELETE /api/v1/requests/{id}`, `PUT/POST /api/v1/requests/{id}/lines`, `PATCH/DELETE /api/v1/requests/{id}/lines/{line_id}`, `POST /api/v1/requests/{id}/submit`, `POST /api/v1/requests/{id}/approve`, `POST /api/v1/requests/{id}/reject`, `POST /api/v1/requests/{id}/issue`
- **Отпуски:** `GET /api/v1/issues`, `GET /api/v1/issues/{id}`
- **8 SQL-отчётов и кэш:** `GET /api/v1/reports/stock-by-sku`, `below-min-stock`, `approved-queue`, `aged-lots`, `consumption-by-shop`, `lot-location-history`, `monthly-consumption`, `shop-fulfillment`, `daily-consumption`


Списки справочников, остатков, приходов, заявок и отпусков принимают `limit` (от 1 до 500, по умолчанию 100), `offset` (по умолчанию 0), `sort_by` и `sort_order=asc|desc`. Допустимые поля зависят от списка. Например, `GET /api/v1/materials?sort_by=sku&sort_order=desc&limit=10&offset=0`. Заголовок документа можно переименовать или удалить только в статусе `DRAFT`. При удалении заголовка строки удаляются в той же транзакции.

---

## Индивидуальный вклад участников команды

Вклад приведён по изменениям в истории Git. Имена в скобках соответствуют полю автора коммита.

### Участник № 1 — Егор (`Egor`)

- Спроектировал модель PostgreSQL, добавил исходную схему, миграцию порога запасов, ER-диаграмму и контракт интеграции. [`725cdaa`](https://github.com/kutkovmax/ais-sklada/commit/725cdaa)
- Реализовал генератор контрольных и нагрузочных данных, восемь SQL-отчётов, представления, сверку остатков и тесты БД. Провёл замеры трёх запросов до и после добавления индексов. [`490bbda`](https://github.com/kutkovmax/ais-sklada/commit/490bbda)
- Подготовил индивидуальную пояснительную записку по проектированию, аналитике и оптимизации БД. [`40050ad`](https://github.com/kutkovmax/ais-sklada/commit/40050ad)

### Участник № 2 — Максим Кутков (`Maxim Kutkov`)

- Реализовал транзакционные функции прихода, перемещения и FIFO-отпуска, защиту строк документов, аудит и права роли API. Добавил тесты конкурентного отпуска, полного отката и конфликтов блокировок. [`4985cd7`](https://github.com/kutkovmax/ais-sklada/commit/4985cd7)
- Описал контракт вызова операций, порядок блокировок, права роли API и воспроизведение проверок на двух подключениях. [`7dd7041`](https://github.com/kutkovmax/ais-sklada/commit/7dd7041)
- В итоговой доработке добавил пагинацию, сортировку и CRUD, исправил обработку некорректного CSV и настройки демодоступа, включил индексы отчётов в миграции и добавил проверки новых сценариев. Коммит `cd9a798`.

### Участник № 3 — Антон (`anton`)

- Добавил таблицу прикладных пользователей, права чтения для роли API и поддержку новой миграции в CLI. [`3b7bb80`](https://github.com/kutkovmax/ais-sklada/commit/3b7bb80)
- Реализовал FastAPI и OpenAPI, JWT, разграничение ролей и доступа по цехам, пакетный CSV-импорт, маршруты складских операций и отчётов. Добавил интеграционные API-тесты и примеры CSV. [`105b96c`](https://github.com/kutkovmax/ais-sklada/commit/105b96c)
- Подготовил Docker Compose, инициализацию PostgreSQL и роли API, общий README и описание интеграции. [`e19383f`](https://github.com/kutkovmax/ais-sklada/commit/e19383f)

Индивидуальные пояснительные записки доступны для [участника № 1](docs/database/warehouse-db-note.docx), [участника № 2](docs/database/warehouse-participant-2-note.docx) и [участника № 3](docs/database/warehouse-participant-3-note.docx).

[Краткое описание предметной области](docs/database/er.md) и [ER-диаграмма (PDF)](docs/database/warehouse-er.pdf) находятся в документации проекта. Подробная документация по базе данных находится в [docs/database/contract.md](docs/database/contract.md), [docs/database/reports.md](docs/database/reports.md) и [docs/database/setup.md](docs/database/setup.md).
