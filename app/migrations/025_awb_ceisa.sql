ALTER TABLE cv.awb_cas
    ADD COLUMN status_ceisa TEXT NOT NULL DEFAULT 'waiting',
    ADD COLUMN ceisa_response TEXT;

ALTER TABLE cv.awb_bgd
    ADD COLUMN status_ceisa TEXT NOT NULL DEFAULT 'waiting',
    ADD COLUMN ceisa_response TEXT;

UPDATE cv.awb_cas AS awb
SET status_ceisa = 'queued'
WHERE awb.status IN ('PAIRED', 'COMPLETE')
   OR EXISTS (SELECT 1 FROM cv.parcel_identity_cas AS parcel
              WHERE parcel.id = awb.parcel_id OR parcel.awb_id = awb.id);

UPDATE cv.awb_bgd AS awb
SET status_ceisa = 'queued'
WHERE awb.status IN ('PAIRED', 'COMPLETE')
   OR EXISTS (SELECT 1 FROM cv.parcel_identity_bgd AS parcel
              WHERE parcel.id = awb.parcel_id OR parcel.awb_id = awb.id);
