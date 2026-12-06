WITH deltas AS (
    SELECT lot_id, to_location_id AS location_id, quantity AS delta
    FROM stock_movements WHERE to_location_id IS NOT NULL
    UNION ALL
    SELECT lot_id, from_location_id, -quantity
    FROM stock_movements WHERE from_location_id IS NOT NULL
), ledger AS (
    SELECT lot_id, location_id, sum(delta) AS quantity
    FROM deltas
    GROUP BY lot_id, location_id
)
SELECT lot_id, location_id, coalesce(b.quantity, 0) AS stored_quantity,
       coalesce(l.quantity, 0) AS journal_quantity
FROM stock_balances b
FULL JOIN ledger l USING (lot_id, location_id)
WHERE coalesce(b.quantity, 0) <> coalesce(l.quantity, 0)
ORDER BY lot_id, location_id;
