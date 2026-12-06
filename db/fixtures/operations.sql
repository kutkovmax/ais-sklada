SELECT post_receipt(1,session_user::text);
SELECT transfer_stock(1,1,2,40,session_user::text);
INSERT INTO issue_requests(number,shop_id) VALUES ('Q1',1);
INSERT INTO issue_request_lines(request_id,material_id,quantity) VALUES (1,1,70);
UPDATE issue_requests SET status='SUBMITTED' WHERE id=1;
UPDATE issue_requests SET status='APPROVED' WHERE id=1;
SELECT post_issue(1,session_user::text);
