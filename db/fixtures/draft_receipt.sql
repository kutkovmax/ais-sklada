INSERT INTO material_categories(code,name) VALUES ('MET','Металлы');
INSERT INTO units(code,name) VALUES ('kg','Килограмм');
INSERT INTO materials(sku,name,category_id,unit_id) VALUES ('ROD','Пруток',1,1);
INSERT INTO shops(code,name) VALUES ('MECH','Механический цех');
INSERT INTO locations(address) VALUES ('А-02-03'),('Б-02-03');
INSERT INTO receipts(number) VALUES ('R1');
INSERT INTO receipt_lines(receipt_id,material_id,quantity,location_id) VALUES (1,1,100,1);
