-- Oversized cargo cannot pass through the X-ray machine. Operators photograph the
-- physical goods with a phone; the two photos are stored like an X-ray capture
-- (top = crop_ref, side = crop_ref_side) on a parcel paired with the koli.

-- An earlier draft kept these photos on AWB rows; it only reached dev databases.
ALTER TABLE cv.awb_cas DROP CONSTRAINT IF EXISTS awb_cas_oversized_cargo;
ALTER TABLE cv.awb_bgd DROP CONSTRAINT IF EXISTS awb_bgd_oversized_cargo;
ALTER TABLE cv.awb_cas
    DROP COLUMN IF EXISTS oversized_cargo, DROP COLUMN IF EXISTS oversized_photo_ref,
    DROP COLUMN IF EXISTS oversized_photo_ref_side, DROP COLUMN IF EXISTS oversized_photo_source,
    DROP COLUMN IF EXISTS oversized_photo_source_side, DROP COLUMN IF EXISTS oversized_by,
    DROP COLUMN IF EXISTS oversized_at;
ALTER TABLE cv.awb_bgd
    DROP COLUMN IF EXISTS oversized_cargo, DROP COLUMN IF EXISTS oversized_photo_ref,
    DROP COLUMN IF EXISTS oversized_photo_ref_side, DROP COLUMN IF EXISTS oversized_photo_source,
    DROP COLUMN IF EXISTS oversized_photo_source_side, DROP COLUMN IF EXISTS oversized_by,
    DROP COLUMN IF EXISTS oversized_at;

ALTER TABLE cv.parcel_identity_cas
    ADD COLUMN oversized_cargo BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN photo_source TEXT,
    ADD COLUMN photo_source_side TEXT,
    ADD COLUMN captured_by TEXT;
ALTER TABLE cv.parcel_identity_bgd
    ADD COLUMN oversized_cargo BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN photo_source TEXT,
    ADD COLUMN photo_source_side TEXT,
    ADD COLUMN captured_by TEXT;

-- Phone photos have both views, no embedding (never searched for duplicates) and an operator.
ALTER TABLE cv.parcel_identity_cas ADD CONSTRAINT parcel_identity_cas_oversized_cargo CHECK (
    NOT oversized_cargo OR (
        status = 'NEW' AND embedding IS NULL AND crop_ref IS NOT NULL AND crop_ref_side IS NOT NULL
        AND photo_source IN ('camera', 'gallery') AND photo_source_side IN ('camera', 'gallery')
        AND captured_by IS NOT NULL
    )
);
ALTER TABLE cv.parcel_identity_bgd ADD CONSTRAINT parcel_identity_bgd_oversized_cargo CHECK (
    NOT oversized_cargo OR (
        status = 'NEW' AND embedding IS NULL AND crop_ref IS NOT NULL AND crop_ref_side IS NOT NULL
        AND photo_source IN ('camera', 'gallery') AND photo_source_side IN ('camera', 'gallery')
        AND captured_by IS NOT NULL
    )
);

CREATE INDEX parcel_identity_cas_oversized ON cv.parcel_identity_cas (awb_id) WHERE oversized_cargo;
CREATE INDEX parcel_identity_bgd_oversized ON cv.parcel_identity_bgd (awb_id) WHERE oversized_cargo;
