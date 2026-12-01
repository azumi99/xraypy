CREATE INDEX IF NOT EXISTS ix_clearance_type_warehouse_hawb
    ON cv.clearance_type (warehouse, hawb);
