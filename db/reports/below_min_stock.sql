SELECT m.sku, m.name AS material_name, u.code AS unit,
       coalesce(sum(b.quantity), 0) AS quantity, m.min_stock,
       m.min_stock - coalesce(sum(b.quantity), 0) AS shortage
FROM materials m
JOIN units u ON u.id = m.unit_id
LEFT JOIN receipt_lines rl ON rl.material_id = m.id
LEFT JOIN lots l ON l.receipt_line_id = rl.id
LEFT JOIN stock_balances b ON b.lot_id = l.id
WHERE m.is_active
GROUP BY m.id, u.code
HAVING coalesce(sum(b.quantity), 0) < m.min_stock
ORDER BY m.sku;
