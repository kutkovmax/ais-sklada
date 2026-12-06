SELECT s.code AS shop_code, s.name AS shop_name, sum(mv.quantity) AS quantity, u.code AS unit,
       count(DISTINCT i.id) AS issue_count
FROM stock_movements mv
JOIN lots l ON l.id = mv.lot_id
JOIN receipt_lines rl ON rl.id = l.receipt_line_id
JOIN materials m ON m.id = rl.material_id
JOIN units u ON u.id = m.unit_id
JOIN issue_lines il ON il.id = mv.issue_line_id
JOIN issues i ON i.id = il.issue_id
JOIN issue_requests q ON q.id = i.request_id
JOIN shops s ON s.id = q.shop_id
WHERE mv.movement_type = 'ISSUE' AND m.sku = %(sku)s
  AND mv.moved_at >= %(start)s::timestamptz AND mv.moved_at < %(end)s::timestamptz
GROUP BY s.id, u.code
ORDER BY s.code;
