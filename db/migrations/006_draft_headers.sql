CREATE FUNCTION protect_draft_header() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'DRAFT' AND (TG_OP = 'DELETE' OR NEW.number IS DISTINCT FROM OLD.number) THEN
        RAISE EXCEPTION 'Document header is frozen' USING ERRCODE = 'W0002';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER draft_header BEFORE UPDATE OF number OR DELETE ON receipts
FOR EACH ROW EXECUTE FUNCTION protect_draft_header();

CREATE TRIGGER draft_header BEFORE UPDATE OF number OR DELETE ON issue_requests
FOR EACH ROW EXECUTE FUNCTION protect_draft_header();

REVOKE EXECUTE ON FUNCTION protect_draft_header() FROM PUBLIC;
