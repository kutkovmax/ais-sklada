SELECT q.number AS request_number, s.name AS shop_name, q.approved_at,
       (SELECT count(*) FROM issue_request_lines ql WHERE ql.request_id = q.id) AS line_count
FROM issue_requests q
JOIN shops s ON s.id = q.shop_id
WHERE q.status = 'APPROVED'
  AND NOT EXISTS (SELECT 1 FROM issues i WHERE i.request_id = q.id)
ORDER BY q.approved_at, q.id;
