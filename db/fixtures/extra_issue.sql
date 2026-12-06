-- A further 5 kg from cell Б on the same day and for the same shop as the first issue.
WITH request AS (
    INSERT INTO issue_requests (number, shop_id, status, created_at, submitted_at, approved_at)
    VALUES ('Q-CACHE', 1, 'ISSUED', '2025-01-05 11:00+00', '2025-01-05 12:00+00', '2025-01-05 13:00+00')
    RETURNING id
), request_line AS (
    INSERT INTO issue_request_lines (request_id, material_id, quantity)
    SELECT id, 1, 5 FROM request RETURNING id
), issue AS (
    INSERT INTO issues (number, request_id, posted_at)
    SELECT 'I-CACHE', id, '2025-01-05 14:00+00' FROM request RETURNING id, posted_at
), issue_line AS (
    INSERT INTO issue_lines (issue_id, request_line_id)
    SELECT i.id, ql.id FROM issue i CROSS JOIN request_line ql RETURNING id
), movement AS (
    INSERT INTO stock_movements (movement_type, lot_id, quantity, moved_at, from_location_id, issue_line_id)
    SELECT 'ISSUE', 1, 5, i.posted_at, 2, il.id
    FROM issue i CROSS JOIN issue_line il RETURNING quantity
)
UPDATE stock_balances SET quantity = stock_balances.quantity - movement.quantity
FROM movement WHERE lot_id = 1 AND location_id = 2;
