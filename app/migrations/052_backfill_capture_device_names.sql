-- Historical captures without attribution use the built-in machine when it
-- is the only registered machine for the warehouse. Keep recorded names.
DO $$
DECLARE
    site text;
BEGIN
    FOREACH site IN ARRAY ARRAY['cas', 'bgd'] LOOP
        EXECUTE format(
            'UPDATE cv.%I AS parcel
             SET device_name = device.device_name
             FROM cv.xray_device AS device
             WHERE device.warehouse = $1
               AND NULLIF(btrim(parcel.device_name), '''') IS NULL
               AND NOT EXISTS (
                   SELECT 1 FROM cv.xray_machine_catalog AS machine
                   WHERE machine.warehouse = device.warehouse
               )',
            'parcel_identity_' || site
        ) USING site;
    END LOOP;
END
$$;
