-- Each X-ray machine has its own AWB queue. NULL keeps legacy rows pairable by
-- any machine of the warehouse; new rows always name their machine.
ALTER TABLE cv.awb_cas ADD COLUMN machine_id TEXT;
ALTER TABLE cv.awb_bgd ADD COLUMN machine_id TEXT;
-- The capturing machine lets review promotion pair from the same queue.
ALTER TABLE cv.parcel_identity_cas ADD COLUMN machine_id TEXT;
ALTER TABLE cv.parcel_identity_bgd ADD COLUMN machine_id TEXT;

CREATE INDEX awb_cas_waiting_machine ON cv.awb_cas (machine_id)
    WHERE status IN ('WAITING', 'REWAITING');
CREATE INDEX awb_bgd_waiting_machine ON cv.awb_bgd (machine_id)
    WHERE status IN ('WAITING', 'REWAITING');
