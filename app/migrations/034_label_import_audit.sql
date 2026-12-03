ALTER TABLE cv.clearance_import_log
    ADD COLUMN import_type TEXT NOT NULL DEFAULT 'clearance'
    CHECK (import_type IN ('clearance', 'label'));

ALTER TABLE cv.clearance_import_log_row
    ADD COLUMN part INTEGER NOT NULL DEFAULT 0 CHECK (part >= 0),
    DROP CONSTRAINT clearance_import_log_row_pkey,
    ADD PRIMARY KEY (import_id, row_number, part);

CREATE INDEX clearance_import_log_type_order_idx
    ON cv.clearance_import_log (import_type, uploaded_at DESC, id DESC);
