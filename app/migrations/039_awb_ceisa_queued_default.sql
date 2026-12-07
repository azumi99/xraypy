ALTER TABLE cv.awb_bgd ALTER COLUMN status_ceisa SET DEFAULT 'queued';
ALTER TABLE cv.awb_cas ALTER COLUMN status_ceisa SET DEFAULT 'queued';

UPDATE cv.awb_bgd SET status_ceisa = 'queued' WHERE status_ceisa = 'waiting';
UPDATE cv.awb_cas SET status_ceisa = 'queued' WHERE status_ceisa = 'waiting';
