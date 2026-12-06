# ER-диаграмма склада

```mermaid
erDiagram
    material_categories ||--o{ materials : categorizes
    units ||--o{ materials : measures
    shops ||--o{ issue_requests : submits
    receipts ||--o{ receipt_lines : contains
    materials ||--o{ receipt_lines : received_as
    locations ||--o{ receipt_lines : targets
    receipt_lines ||--o| lots : creates
    lots ||--o{ stock_balances : stored_as
    locations ||--o{ stock_balances : holds
    lots ||--o{ stock_movements : moves
    locations o|--o{ stock_movements : source
    locations o|--o{ stock_movements : destination
    issue_requests ||--o{ issue_request_lines : contains
    materials ||--o{ issue_request_lines : requested_as
    issue_requests ||--o| issues : fulfilled_by
    issues ||--o{ issue_lines : contains
    issue_request_lines ||--o| issue_lines : fulfilled_as
    issue_lines o|--o{ stock_movements : allocated_by
```

Связи строки прихода с партией, заявки с отпуском и строки заявки со строкой отпуска имеют мощность 1:0..1. Черновики и ожидающие заявки существуют до проведения. После успешного проведения обязательное наличие связанных строк гарантирует транзакция. Связь партий и ячеек M:N реализована через `stock_balances`. Для одной пары партия и ячейка хранится максимум одна запись остатка. В журнале у перемещения две связи с ячейками, первая определяет убытие, вторая — прибытие.
