ALTER TABLE cv.awb_bgd
    DROP CONSTRAINT IF EXISTS awb_status_check,
    DROP CONSTRAINT IF EXISTS awb_bgd_status_check,
    ADD CONSTRAINT awb_bgd_status_check CHECK (status IN ('WAITING', 'PAIRED', 'CANCELLED', 'RESCAN', 'REWAITING')),
    ADD COLUMN rescan_reason TEXT,
    ADD COLUMN rescan_priority TEXT,
    ADD COLUMN rescan_notes TEXT,
    ADD COLUMN rescan_requested_by TEXT,
    ADD COLUMN rescan_requested_at TIMESTAMPTZ,
    ADD COLUMN rescan_queued_at TIMESTAMPTZ;

ALTER TABLE cv.awb_cas
    DROP CONSTRAINT IF EXISTS awb_status_check,
    DROP CONSTRAINT IF EXISTS awb_cas_status_check,
    ADD CONSTRAINT awb_cas_status_check CHECK (status IN ('WAITING', 'PAIRED', 'CANCELLED', 'RESCAN', 'REWAITING')),
    ADD COLUMN rescan_reason TEXT,
    ADD COLUMN rescan_priority TEXT,
    ADD COLUMN rescan_notes TEXT,
    ADD COLUMN rescan_requested_by TEXT,
    ADD COLUMN rescan_requested_at TIMESTAMPTZ,
    ADD COLUMN rescan_queued_at TIMESTAMPTZ;

CREATE OR REPLACE FUNCTION cv.notify_awb_waiting_changed()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status IN ('WAITING', 'RESCAN', 'REWAITING') THEN
            PERFORM pg_notify('cv_awb_waiting_changed', TG_ARGV[0]);
        END IF;
    ELSIF TG_OP = 'DELETE' THEN
        IF OLD.status IN ('WAITING', 'RESCAN', 'REWAITING') THEN
            PERFORM pg_notify('cv_awb_waiting_changed', TG_ARGV[0]);
        END IF;
    ELSIF OLD.status IN ('WAITING', 'RESCAN', 'REWAITING') OR NEW.status IN ('WAITING', 'RESCAN', 'REWAITING') THEN
        PERFORM pg_notify('cv_awb_waiting_changed', TG_ARGV[0]);
    END IF;
    RETURN NULL;
END;
$$;
