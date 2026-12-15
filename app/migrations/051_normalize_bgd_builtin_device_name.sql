DO $$
DECLARE
    device_number integer := 1;
    candidate text := 'BGD-XRAY-01';
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM cv.xray_device
        WHERE warehouse = 'bgd' AND lower(btrim(device_name)) = 'mesin bawaan'
    ) THEN
        RETURN;
    END IF;

    WHILE EXISTS (
        SELECT 1 FROM cv.xray_device WHERE lower(btrim(device_name)) = lower(candidate)
    ) OR EXISTS (
        SELECT 1 FROM cv.xray_machine_catalog
        WHERE warehouse = 'bgd' AND lower(btrim(name)) = lower(candidate)
    ) LOOP
        device_number := device_number + 1;
        candidate := 'BGD-XRAY-' || lpad(device_number::text, greatest(2, length(device_number::text)), '0');
    END LOOP;

    UPDATE cv.xray_device
    SET device_name = candidate
    WHERE warehouse = 'bgd' AND lower(btrim(device_name)) = 'mesin bawaan';
END
$$;
