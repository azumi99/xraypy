DO $$
DECLARE
    duplicate record;
    base_name text;
    candidate text;
    suffix integer;
BEGIN
    FOR duplicate IN
        SELECT warehouse, device_name
        FROM (
            SELECT warehouse, device_name,
                   row_number() OVER (PARTITION BY lower(btrim(device_name)) ORDER BY warehouse) AS name_rank
            FROM cv.xray_device
        ) AS names
        WHERE name_rank > 1
    LOOP
        base_name := duplicate.device_name || ' (' || upper(duplicate.warehouse) || ')';
        candidate := base_name;
        suffix := 1;
        WHILE EXISTS (SELECT 1 FROM cv.xray_device WHERE lower(btrim(device_name)) = lower(candidate))
           OR EXISTS (SELECT 1 FROM cv.xray_machine_catalog
                      WHERE warehouse = duplicate.warehouse AND lower(btrim(name)) = lower(candidate)) LOOP
            suffix := suffix + 1;
            candidate := base_name || ' ' || suffix;
        END LOOP;
        UPDATE cv.xray_device SET device_name = candidate WHERE warehouse = duplicate.warehouse;
        RAISE NOTICE 'Renamed duplicate built-in X-ray device for warehouse %', duplicate.warehouse;
    END LOOP;
END
$$;

ALTER TABLE cv.xray_device
    DROP CONSTRAINT xray_device_pkey,
    ADD CONSTRAINT xray_device_pkey PRIMARY KEY (device_name);

CREATE UNIQUE INDEX unique_xray_device_normalized_name
    ON cv.xray_device (lower(btrim(device_name)));
