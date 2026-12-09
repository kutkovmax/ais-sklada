-- psql -v schema=warehouse -v api_role=warehouse_api -f db/maintenance/grant_api.sql
BEGIN;
SET LOCAL search_path TO :"schema", pg_catalog;
GRANT USAGE ON SCHEMA :"schema" TO :"api_role";
GRANT SELECT ON material_categories,units,materials,shops,locations,receipts,receipt_lines,lots,
 stock_balances,issue_requests,issue_request_lines,issues,issue_lines,stock_movements,
 v_stock_by_location,v_issue_request_progress,mv_daily_consumption,refresh_daily_consumption,
 app_users TO :"api_role";
GRANT INSERT(sku,name,category_id,unit_id,min_stock,is_active),
 UPDATE(sku,name,category_id,min_stock,is_active), DELETE ON materials TO :"api_role";
GRANT INSERT(address,is_active), UPDATE(address,is_active), DELETE ON locations TO :"api_role";
GRANT INSERT(code,name), UPDATE(code,name), DELETE ON shops TO :"api_role";
GRANT INSERT(number), UPDATE(number), DELETE ON receipts TO :"api_role";
GRANT INSERT(number,shop_id), UPDATE(status,number), DELETE ON issue_requests TO :"api_role";
GRANT INSERT(receipt_id,material_id,quantity,location_id), UPDATE(receipt_id,material_id,quantity,location_id),
 DELETE ON receipt_lines TO :"api_role";
GRANT INSERT(request_id,material_id,quantity), UPDATE(request_id,material_id,quantity),
 DELETE ON issue_request_lines TO :"api_role";
GRANT EXECUTE ON FUNCTION post_receipt(bigint,text),transfer_stock(bigint,bigint,bigint,numeric,text),
 post_issue(bigint,text) TO :"api_role";
COMMIT;
