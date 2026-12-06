WITH submitted_requests AS (
    SELECT id, shop_id, approved_at
    FROM issue_requests
    WHERE created_at >= %(start)s::timestamptz AND created_at < %(end)s::timestamptz
      AND status IN ('SUBMITTED', 'APPROVED', 'REJECTED', 'ISSUED')
), fulfillment AS (
    SELECT q.shop_id, i.id AS issue_id,
           extract(epoch FROM (i.posted_at - q.approved_at)) / 3600 AS elapsed_hours
    FROM submitted_requests q
    LEFT JOIN issues i ON i.request_id = q.id AND i.posted_at < %(end)s::timestamptz
), totals AS (
    SELECT s.code AS shop_code, s.name AS shop_name, count(f.shop_id) AS request_count,
           count(f.issue_id) AS fulfilled_count, round(avg(f.elapsed_hours), 2) AS avg_hours
    FROM shops s LEFT JOIN fulfillment f ON f.shop_id = s.id
    GROUP BY s.id
), ratios AS (
    SELECT *, fulfilled_count::numeric / nullif(request_count, 0) AS ratio FROM totals
), ranked AS (
    SELECT shop_code, rank() OVER (ORDER BY ratio DESC) AS fulfillment_rank
    FROM ratios WHERE request_count > 0
)
SELECT r.shop_code, r.shop_name, r.request_count, r.fulfilled_count,
       round(r.ratio * 100, 2) AS fulfillment_pct, r.avg_hours, k.fulfillment_rank
FROM ratios r LEFT JOIN ranked k USING (shop_code)
ORDER BY k.fulfillment_rank NULLS LAST, r.shop_code;
