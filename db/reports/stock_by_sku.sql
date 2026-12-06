SELECT address, lot_id, received_at, quantity, unit
FROM v_stock_by_location
WHERE sku = %(sku)s AND quantity > 0
ORDER BY address, received_at, lot_id;
