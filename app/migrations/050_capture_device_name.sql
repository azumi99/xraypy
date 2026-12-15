ALTER TABLE cv.parcel_identity_cas ADD COLUMN device_name TEXT;
ALTER TABLE cv.parcel_identity_bgd ADD COLUMN device_name TEXT;
ALTER TABLE cv.awb_rescan_archive ADD COLUMN device_name TEXT;

CREATE OR REPLACE FUNCTION cv.record_awb_rescan_archive()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE format(
        'INSERT INTO cv.awb_rescan_archive
            (warehouse, awb_id, queued_at, captured_at, crop_ref, crop_ref_side, device_name)
         SELECT $1, $2, $3, p.created_at, p.crop_ref, p.crop_ref_side, p.device_name
         FROM cv.%I p WHERE p.id = $4
         AND (NULLIF(p.crop_ref, '''') IS NOT NULL OR NULLIF(p.crop_ref_side, '''') IS NOT NULL)
         ON CONFLICT DO NOTHING', 'parcel_identity_' || TG_ARGV[0])
    USING TG_ARGV[0], OLD.id, NEW.rescan_queued_at, OLD.parcel_id;
    RETURN NULL;
END;
$$;
