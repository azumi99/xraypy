ALTER TABLE cv.clearance_import_log
    ADD COLUMN client_ip TEXT,
    ADD COLUMN browser TEXT,
    ADD COLUMN device TEXT,
    ADD COLUMN user_agent TEXT;
