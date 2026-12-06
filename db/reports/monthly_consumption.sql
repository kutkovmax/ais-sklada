WITH parameters AS (
    SELECT %(month_from)s::date AS month_from, %(month_to)s::date AS month_to
), calendar AS (
    SELECT date_trunc('month', month_start)::date AS month
    FROM parameters p
    CROSS JOIN LATERAL generate_series(p.month_from::timestamp,
        p.month_to::timestamp - interval '1 month', interval '1 month') AS months(month_start)
), selected_materials AS (
    SELECT m.id, m.sku, u.code AS unit
    FROM materials m JOIN units u ON u.id = m.unit_id
    WHERE %(sku)s::text IS NULL OR m.sku = %(sku)s::text
), totals AS (
    SELECT date_trunc('month', mv.moved_at AT TIME ZONE 'Europe/Moscow')::date AS month,
           m.id AS material_id, sum(mv.quantity) AS quantity
    FROM parameters p
    JOIN stock_movements mv ON mv.moved_at >= (p.month_from::timestamp AT TIME ZONE 'Europe/Moscow')
       AND mv.moved_at < (p.month_to::timestamp AT TIME ZONE 'Europe/Moscow')
    JOIN lots l ON l.id = mv.lot_id
    JOIN receipt_lines rl ON rl.id = l.receipt_line_id
    JOIN selected_materials m ON m.id = rl.material_id
    WHERE mv.movement_type = 'ISSUE'
    GROUP BY 1, 2
), dense AS (
    SELECT c.month, m.sku, m.unit, coalesce(t.quantity, 0) AS quantity
    FROM calendar c CROSS JOIN selected_materials m
    LEFT JOIN totals t ON t.month = c.month AND t.material_id = m.id
), changes AS (
    SELECT *, lag(quantity) OVER (PARTITION BY sku ORDER BY month) AS previous_quantity
    FROM dense
)
SELECT month, sku, unit, quantity, previous_quantity,
       quantity - previous_quantity AS change_quantity,
       round(100 * (quantity - previous_quantity) / nullif(previous_quantity, 0), 2) AS change_pct
FROM changes
ORDER BY sku, month;
