-- Execute at READ COMMITTED. Serialize refreshes and commit data with the watermark.
DO $$
DECLARE
    snapshot_started timestamptz;
    previous_refresh timestamptz;
BEGIN
    SELECT as_of INTO previous_refresh FROM refresh_daily_consumption WHERE singleton FOR UPDATE;
    snapshot_started := clock_timestamp();
    IF previous_refresh IS NULL THEN
        REFRESH MATERIALIZED VIEW mv_daily_consumption;
    ELSE
        REFRESH MATERIALIZED VIEW CONCURRENTLY mv_daily_consumption;
    END IF;
    UPDATE refresh_daily_consumption SET as_of = snapshot_started WHERE singleton;
END;
$$;
