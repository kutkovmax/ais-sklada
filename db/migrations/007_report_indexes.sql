CREATE INDEX IF NOT EXISTS ix_receipt_lines_material ON receipt_lines (material_id, id);

CREATE INDEX IF NOT EXISTS ix_issue_requests_approved ON issue_requests (approved_at, id) WHERE status = 'APPROVED';
CREATE INDEX IF NOT EXISTS ix_issue_request_lines_request ON issue_request_lines (request_id);

CREATE INDEX IF NOT EXISTS ix_stock_movements_lot_time ON stock_movements (lot_id, moved_at, id);
