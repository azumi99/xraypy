DO $$
DECLARE
    site text;
    candidate text;
    suffix integer;
BEGIN
    FOR site IN SELECT warehouse FROM cv.xray_device WHERE device_name IS NULL LOOP
        candidate := 'Mesin bawaan';
        suffix := 1;
        WHILE EXISTS (
            SELECT 1 FROM cv.xray_machine_catalog
            WHERE warehouse = site AND lower(btrim(name)) = lower(candidate)
        ) LOOP
            suffix := suffix + 1;
            candidate := 'Mesin bawaan ' || suffix;
        END LOOP;
        UPDATE cv.xray_device SET device_name = candidate WHERE warehouse = site;
    END LOOP;
END
$$;

-- Warehouse remains unique for the single built-in profile and legacy upserts.
ALTER TABLE cv.xray_device
    DROP CONSTRAINT xray_device_pkey,
    ADD CONSTRAINT xray_device_warehouse_key UNIQUE (warehouse),
    ADD CONSTRAINT xray_device_pkey PRIMARY KEY (warehouse, device_name);
