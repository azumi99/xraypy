CREATE TABLE cv.awb_rescan_archive (
    warehouse TEXT NOT NULL,
    awb_id BIGINT NOT NULL,
    queued_at TIMESTAMPTZ NOT NULL,
    captured_at TIMESTAMPTZ,
    crop_ref TEXT,
    crop_ref_side TEXT,
    PRIMARY KEY (warehouse, awb_id, queued_at)
);

CREATE FUNCTION cv.record_awb_rescan_archive()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE format(
        'INSERT INTO cv.awb_rescan_archive
         SELECT $1, $2, $3, p.created_at, p.crop_ref, p.crop_ref_side
         FROM cv.%I p WHERE p.id = $4
         AND (NULLIF(p.crop_ref, '''') IS NOT NULL OR NULLIF(p.crop_ref_side, '''') IS NOT NULL)
         ON CONFLICT DO NOTHING', 'parcel_identity_' || TG_ARGV[0])
    USING TG_ARGV[0], OLD.id, NEW.rescan_queued_at, OLD.parcel_id;
    RETURN NULL;
END;
$$;

DO $$
DECLARE
    warehouse_name TEXT;
BEGIN
    FOREACH warehouse_name IN ARRAY ARRAY['bgd', 'cas'] LOOP
        EXECUTE format(
            'CREATE TRIGGER record_awb_rescan_archive AFTER UPDATE OF status ON cv.%I
             FOR EACH ROW WHEN (OLD.status = ''RESCAN'' AND NEW.status = ''REWAITING''
                                AND NEW.rescan_queued_at IS NOT NULL)
             EXECUTE FUNCTION cv.record_awb_rescan_archive(%L)',
            'awb_' || warehouse_name, warehouse_name);
        EXECUTE format(
            'INSERT INTO cv.awb_rescan_archive
             SELECT $1, a.id, a.rescan_queued_at, p.created_at, p.crop_ref, p.crop_ref_side
             FROM cv.%I a JOIN cv.%I p ON p.id = a.parcel_id
             WHERE a.status = ''REWAITING'' AND a.rescan_queued_at IS NOT NULL
             AND (NULLIF(p.crop_ref, '''') IS NOT NULL OR NULLIF(p.crop_ref_side, '''') IS NOT NULL)
             ON CONFLICT DO NOTHING', 'awb_' || warehouse_name, 'parcel_identity_' || warehouse_name)
        USING warehouse_name;
    END LOOP;
END;
$$;
