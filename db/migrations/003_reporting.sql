CREATE VIEW v_stock_by_location AS
SELECT l.id AS location_id, l.address, m.id AS material_id, m.sku, m.name AS material_name,
       lot.id AS lot_id, lot.received_at, b.quantity, u.code AS unit
FROM stock_balances b
JOIN locations l ON l.id = b.location_id
JOIN lots lot ON lot.id = b.lot_id
JOIN receipt_lines rl ON rl.id = lot.receipt_line_id
JOIN materials m ON m.id = rl.material_id
JOIN units u ON u.id = m.unit_id;

CREATE VIEW v_issue_request_progress AS
SELECT q.id AS request_id, q.number AS request_number, q.shop_id, s.name AS shop_name,
       q.status, q.created_at, q.submitted_at, q.approved_at, q.rejected_at,
       i.id AS issue_id, i.number AS issue_number, i.posted_at
FROM issue_requests q
JOIN shops s ON s.id = q.shop_id
LEFT JOIN issues i ON i.request_id = q.id;

CREATE MATERIALIZED VIEW mv_daily_consumption AS
SELECT (mv.moved_at AT TIME ZONE 'Europe/Moscow')::date AS day,
       rl.material_id, q.shop_id, sum(mv.quantity) AS quantity,
       count(DISTINCT i.id) AS issue_count
FROM stock_movements mv
JOIN lots l ON l.id = mv.lot_id
JOIN receipt_lines rl ON rl.id = l.receipt_line_id
JOIN issue_lines il ON il.id = mv.issue_line_id
JOIN issues i ON i.id = il.issue_id
JOIN issue_requests q ON q.id = i.request_id
WHERE mv.movement_type = 'ISSUE'
GROUP BY 1, 2, 3
WITH NO DATA;

CREATE UNIQUE INDEX mv_daily_consumption_key ON mv_daily_consumption (day, material_id, shop_id);

CREATE TABLE refresh_daily_consumption (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    as_of timestamptz
);
INSERT INTO refresh_daily_consumption (as_of) VALUES (NULL);
