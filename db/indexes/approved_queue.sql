CREATE INDEX ix_issue_requests_approved ON issue_requests (approved_at, id) WHERE status = 'APPROVED';
CREATE INDEX ix_issue_request_lines_request ON issue_request_lines (request_id);
