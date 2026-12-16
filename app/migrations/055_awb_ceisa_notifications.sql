-- Tell web clients when CEISA results change, so dashboards refresh without polling.
-- CEISA statuses are written by a separate service; one notification per statement
-- keeps bulk updates cheap (pg_notify also folds identical payloads per transaction).
CREATE OR REPLACE FUNCTION cv.notify_awb_ceisa_changed()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM pg_notify('cv_awb_ceisa_changed', TG_ARGV[0]);
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS awb_ceisa_changed ON cv.awb_bgd;
CREATE TRIGGER awb_ceisa_changed
AFTER UPDATE OF status_ceisa, ceisa_response ON cv.awb_bgd
FOR EACH STATEMENT EXECUTE FUNCTION cv.notify_awb_ceisa_changed('bgd');

DROP TRIGGER IF EXISTS awb_ceisa_changed ON cv.awb_cas;
CREATE TRIGGER awb_ceisa_changed
AFTER UPDATE OF status_ceisa, ceisa_response ON cv.awb_cas
FOR EACH STATEMENT EXECUTE FUNCTION cv.notify_awb_ceisa_changed('cas');
