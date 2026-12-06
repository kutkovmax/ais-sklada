WITH parameters AS (
    SELECT %(location_id)s::bigint AS location_id, %(lot_id)s::bigint AS lot_id,
           %(start)s::timestamptz AS date_from, %(end)s::timestamptz AS date_to
), opening AS (
    SELECT coalesce(sum(CASE WHEN mv.to_location_id = p.location_id THEN mv.quantity ELSE -mv.quantity END), 0) AS qty
    FROM parameters p
    JOIN stock_movements mv ON mv.lot_id = p.lot_id
      AND mv.moved_at < p.date_from
      AND (mv.from_location_id = p.location_id OR mv.to_location_id = p.location_id)
), events AS (
    SELECT mv.id AS movement_id, mv.movement_type, mv.moved_at,
           CASE WHEN mv.to_location_id = p.location_id THEN mv.quantity ELSE 0 END AS quantity_in,
           CASE WHEN mv.from_location_id = p.location_id THEN mv.quantity ELSE 0 END AS quantity_out
    FROM parameters p
    JOIN stock_movements mv ON mv.lot_id = p.lot_id
      AND (mv.from_location_id = p.location_id OR mv.to_location_id = p.location_id)
      AND (p.date_from IS NULL OR mv.moved_at >= p.date_from)
      AND (p.date_to IS NULL OR mv.moved_at < p.date_to)
)
SELECT movement_id, movement_type, moved_at, quantity_in, quantity_out,
       qty AS opening_quantity,
       qty + sum(quantity_in - quantity_out) OVER (
           ORDER BY moved_at, movement_id ROWS UNBOUNDED PRECEDING
       ) AS balance_after
FROM events CROSS JOIN opening
ORDER BY moved_at, movement_id;
