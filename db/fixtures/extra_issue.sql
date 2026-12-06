INSERT INTO issue_requests(number,shop_id) VALUES ('Q-CACHE',1);
INSERT INTO issue_request_lines(request_id,material_id,quantity)
SELECT id,1,5 FROM issue_requests WHERE number='Q-CACHE';
UPDATE issue_requests SET status='SUBMITTED' WHERE number='Q-CACHE';
UPDATE issue_requests SET status='APPROVED' WHERE number='Q-CACHE';
SELECT post_issue(id,session_user::text) FROM issue_requests WHERE number='Q-CACHE';
