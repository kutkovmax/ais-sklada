SELECT l.id AS lot_id, l.received_at
FROM materials m
JOIN receipt_lines rl ON rl.material_id = m.id
JOIN lots l ON l.receipt_line_id = rl.id
WHERE m.sku = %(sku)s
  AND l.received_at < %(as_of)s::timestamptz - %(days)s::integer * interval '24 hours'
  AND EXISTS (SELECT 1 FROM stock_balances b WHERE b.lot_id = l.id AND b.quantity > 0)
ORDER BY l.received_at, l.id;
