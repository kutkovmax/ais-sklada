CREATE TABLE operation_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity text NOT NULL, entity_id bigint NOT NULL, operation text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_id text NOT NULL DEFAULT session_user, old_values jsonb, new_values jsonb
);

CREATE FUNCTION audit_header() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    INSERT INTO operation_audit(entity, entity_id, operation, old_values, new_values)
    VALUES (TG_TABLE_NAME, coalesce(NEW.id, OLD.id), TG_OP, to_jsonb(OLD), to_jsonb(NEW));
    RETURN NULL;
END $$;

CREATE TRIGGER audit_receipt AFTER INSERT OR UPDATE OR DELETE ON receipts
FOR EACH ROW EXECUTE FUNCTION audit_header();
CREATE TRIGGER audit_request AFTER INSERT OR UPDATE OR DELETE ON issue_requests
FOR EACH ROW EXECUTE FUNCTION audit_header();

CREATE FUNCTION protect_lines() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE parent record;
BEGIN
    FOR parent IN EXECUTE format('SELECT status FROM %I WHERE id IN ($1,$2) ORDER BY id FOR NO KEY UPDATE', TG_ARGV[0])
        USING (to_jsonb(OLD)->>TG_ARGV[1])::bigint, (to_jsonb(NEW)->>TG_ARGV[1])::bigint
    LOOP
        IF parent.status <> 'DRAFT' THEN RAISE EXCEPTION 'Document is frozen' USING ERRCODE='W0002'; END IF;
    END LOOP;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER draft_lines BEFORE INSERT OR UPDATE OR DELETE ON receipt_lines
FOR EACH ROW EXECUTE FUNCTION protect_lines('receipts','receipt_id');
CREATE TRIGGER draft_lines BEFORE INSERT OR UPDATE OR DELETE ON issue_request_lines
FOR EACH ROW EXECUTE FUNCTION protect_lines('issue_requests','request_id');

CREATE FUNCTION request_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status = OLD.status THEN RETURN NEW; END IF;
    IF (OLD.status,NEW.status)=('DRAFT','SUBMITTED') THEN NEW.submitted_at := clock_timestamp();
    ELSIF (OLD.status,NEW.status)=('SUBMITTED','APPROVED') THEN NEW.approved_at := clock_timestamp();
    ELSIF (OLD.status,NEW.status)=('SUBMITTED','REJECTED') THEN NEW.rejected_at := clock_timestamp();
    ELSIF (OLD.status,NEW.status)=('APPROVED','ISSUED') AND EXISTS
        (SELECT FROM issues WHERE request_id=OLD.id) THEN RETURN NEW;
    ELSE RAISE EXCEPTION 'Invalid transition' USING ERRCODE='W0002';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER transition BEFORE UPDATE ON issue_requests FOR EACH ROW EXECUTE FUNCTION request_transition();

CREATE FUNCTION check_actor(actor_id text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF actor_id IS DISTINCT FROM session_user::text THEN
        RAISE EXCEPTION 'Actor differs from login' USING ERRCODE='42501';
    END IF;
END $$;

CREATE FUNCTION lock_materials(ids bigint[]) RETURNS void LANGUAGE plpgsql AS $$
DECLARE m record;
BEGIN
    IF coalesce(cardinality(ids),0)=0 THEN
        RAISE EXCEPTION 'Document has no lines' USING ERRCODE='W0002';
    END IF;
    FOR m IN SELECT is_active FROM materials WHERE id=ANY(ids) ORDER BY id FOR NO KEY UPDATE LOOP
        IF NOT m.is_active THEN RAISE EXCEPTION 'Inactive material' USING ERRCODE='W0005'; END IF;
    END LOOP;
END $$;

CREATE FUNCTION post_receipt(receipt_id bigint, actor_id text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE state text; line record; lot bigint; stamp timestamptz; cell record;
BEGIN
    PERFORM check_actor(actor_id);
    SELECT status INTO state FROM receipts WHERE id=$1 FOR NO KEY UPDATE;
    IF state='POSTED' THEN RAISE EXCEPTION 'Already posted' USING ERRCODE='W0003'; END IF;
    IF state IS DISTINCT FROM 'DRAFT' THEN RAISE EXCEPTION 'Expected draft' USING ERRCODE='W0002'; END IF;
    PERFORM lock_materials(array_agg(r.material_id)) FROM receipt_lines r WHERE r.receipt_id=$1;
    FOR cell IN SELECT is_active FROM locations WHERE id IN
        (SELECT r.location_id FROM receipt_lines r WHERE r.receipt_id=$1) ORDER BY id FOR SHARE LOOP
        IF NOT cell.is_active THEN RAISE EXCEPTION 'Inactive location' USING ERRCODE='W0004'; END IF;
    END LOOP;
    stamp := clock_timestamp();
    FOR line IN SELECT r.* FROM receipt_lines r WHERE r.receipt_id=$1 ORDER BY id LOOP
        INSERT INTO lots(receipt_line_id,received_at) VALUES(line.id,stamp) RETURNING id INTO lot;
        INSERT INTO stock_balances VALUES(lot,line.location_id,line.quantity);
        INSERT INTO stock_movements(movement_type,lot_id,quantity,moved_at,to_location_id)
        VALUES('RECEIPT',lot,line.quantity,stamp,line.location_id);
    END LOOP;
    UPDATE receipts SET status='POSTED',posted_at=stamp WHERE id=$1;
END $$;

CREATE FUNCTION transfer_stock(lot_id bigint, from_location_id bigint, to_location_id bigint, quantity numeric, actor_id text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE material bigint; stamp timestamptz; available numeric;
BEGIN
    PERFORM check_actor(actor_id);
    IF $4 IS NULL OR $4<=0 OR $4>'999999999999999.999'::numeric OR round($4,3)<>$4 THEN
        RAISE EXCEPTION 'Invalid quantity' USING ERRCODE='22003';
    END IF;
    SELECT r.material_id INTO material FROM lots l JOIN receipt_lines r ON r.id=l.receipt_line_id WHERE l.id=$1;
    IF NOT FOUND THEN RAISE EXCEPTION 'Unknown lot' USING ERRCODE='W0005'; END IF;
    PERFORM lock_materials(ARRAY[material]);
    IF (SELECT count(*) FROM (SELECT id FROM locations WHERE id IN ($2,$3) AND is_active ORDER BY id FOR SHARE) c)<>2 THEN
        RAISE EXCEPTION 'Expected two active locations' USING ERRCODE='W0004';
    END IF;
    SELECT b.quantity INTO available FROM stock_balances b WHERE b.lot_id=$1 AND b.location_id=$2;
    IF coalesce(available,0)<$4 THEN RAISE EXCEPTION 'Insufficient stock' USING ERRCODE='W0001'; END IF;
    stamp := clock_timestamp();
    UPDATE stock_balances b SET quantity=b.quantity-$4 WHERE b.lot_id=$1 AND b.location_id=$2;
    INSERT INTO stock_balances VALUES($1,$3,$4) ON CONFLICT ON CONSTRAINT stock_balances_pkey
    DO UPDATE SET quantity=stock_balances.quantity+excluded.quantity;
    INSERT INTO stock_movements(movement_type,lot_id,quantity,moved_at,from_location_id,to_location_id)
    VALUES('TRANSFER',$1,$4,stamp,$2,$3);
END $$;

CREATE FUNCTION post_issue(request_id bigint, actor_id text) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE state text; doc_number text; doc bigint; line record; part record; detail bigint; remaining numeric; take numeric; stamp timestamptz;
BEGIN
    PERFORM check_actor(actor_id);
    SELECT status INTO state FROM issue_requests WHERE id=$1 FOR NO KEY UPDATE;
    IF state='ISSUED' OR EXISTS(SELECT FROM issues i WHERE i.request_id=$1) THEN
        RAISE EXCEPTION 'Already issued' USING ERRCODE='W0003';
    END IF;
    IF state IS DISTINCT FROM 'APPROVED' THEN RAISE EXCEPTION 'Expected approved request' USING ERRCODE='W0002'; END IF;
    PERFORM lock_materials(array_agg(q.material_id)) FROM issue_request_lines q WHERE q.request_id=$1;
    PERFORM c.id FROM locations c WHERE c.id IN (
        SELECT b.location_id FROM stock_balances b JOIN lots l ON l.id=b.lot_id
        JOIN receipt_lines r ON r.id=l.receipt_line_id WHERE b.quantity>0 AND r.material_id IN
        (SELECT q.material_id FROM issue_request_lines q WHERE q.request_id=$1)
    ) ORDER BY c.id FOR SHARE;
    IF EXISTS (
        SELECT FROM issue_request_lines q WHERE q.request_id=$1 GROUP BY q.material_id
        HAVING sum(q.quantity)>coalesce((SELECT sum(b.quantity) FROM stock_balances b
            JOIN locations c ON c.id=b.location_id AND c.is_active JOIN lots l ON l.id=b.lot_id
            JOIN receipt_lines r ON r.id=l.receipt_line_id WHERE r.material_id=q.material_id),0)
    ) THEN RAISE EXCEPTION 'Insufficient stock' USING ERRCODE='W0001'; END IF;
    -- Historical imports may already use the generated number.
    doc_number := 'WH-ISSUE-'||$1;
    WHILE EXISTS (SELECT FROM issues WHERE number=doc_number) LOOP
        doc_number := doc_number||'#';
    END LOOP;
    stamp := clock_timestamp();
    INSERT INTO issues(number,request_id,posted_at) VALUES(doc_number,$1,stamp) RETURNING id INTO doc;
    FOR line IN SELECT q.* FROM issue_request_lines q WHERE q.request_id=$1 ORDER BY id LOOP
        INSERT INTO issue_lines(issue_id,request_line_id) VALUES(doc,line.id) RETURNING id INTO detail;
        remaining := line.quantity;
        FOR part IN SELECT b.* FROM stock_balances b JOIN locations c ON c.id=b.location_id AND c.is_active
            JOIN lots l ON l.id=b.lot_id JOIN receipt_lines r ON r.id=l.receipt_line_id
            WHERE r.material_id=line.material_id AND b.quantity>0 ORDER BY l.received_at,l.id,c.id LOOP
            take := least(part.quantity,remaining);
            UPDATE stock_balances b SET quantity=b.quantity-take WHERE (b.lot_id,b.location_id)=(part.lot_id,part.location_id);
            INSERT INTO stock_movements(movement_type,lot_id,from_location_id,quantity,moved_at,issue_line_id)
            VALUES('ISSUE',part.lot_id,part.location_id,take,stamp,detail);
            remaining := remaining-take;
            EXIT WHEN remaining=0;
        END LOOP;
    END LOOP;
    UPDATE issue_requests SET status='ISSUED' WHERE id=$1;
    RETURN doc;
END $$;

-- Pin trusted object lookup to the installation schema, even in per-test schemas.
DO $$
DECLARE fn regprocedure;
BEGIN
    FOR fn IN SELECT p.oid::regprocedure FROM pg_proc p WHERE p.pronamespace=current_schema()::regnamespace
        AND p.proname IN ('post_receipt','transfer_stock','post_issue','audit_header','check_actor',
                          'request_transition','protect_lines','lock_materials') LOOP
        EXECUTE format('ALTER FUNCTION %s SET search_path=pg_catalog,%I,pg_temp',fn,current_schema());
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',fn);
    END LOOP;
END $$;
