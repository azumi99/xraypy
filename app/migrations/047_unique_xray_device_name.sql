CREATE FUNCTION cv.check_xray_device_name() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    normalized_name text;
BEGIN
    IF TG_TABLE_NAME = 'xray_device' THEN
        normalized_name := lower(btrim(NEW.device_name));
        IF normalized_name IS NULL OR
           (TG_OP = 'UPDATE' AND normalized_name IS NOT DISTINCT FROM lower(btrim(OLD.device_name))) THEN
            RETURN NEW;
        END IF;
    ELSE
        normalized_name := lower(btrim(NEW.name));
        IF TG_OP = 'UPDATE' AND normalized_name IS NOT DISTINCT FROM lower(btrim(OLD.name)) THEN
            RETURN NEW;
        END IF;
    END IF;

    PERFORM pg_advisory_xact_lock(845047, CASE NEW.warehouse WHEN 'cas' THEN 1 ELSE 2 END);
    IF TG_TABLE_NAME = 'xray_device' THEN
        IF EXISTS (SELECT 1 FROM cv.xray_machine_catalog
                   WHERE warehouse = NEW.warehouse AND lower(btrim(name)) = normalized_name) THEN
            RAISE unique_violation USING MESSAGE = 'duplicate xray device name', CONSTRAINT = 'unique_xray_device_name';
        END IF;
    ELSIF EXISTS (SELECT 1 FROM cv.xray_device
                  WHERE warehouse = NEW.warehouse AND lower(btrim(device_name)) = normalized_name)
       OR EXISTS (SELECT 1 FROM cv.xray_machine_catalog
                  WHERE warehouse = NEW.warehouse AND machine_id <> NEW.machine_id
                    AND lower(btrim(name)) = normalized_name) THEN
        RAISE unique_violation USING MESSAGE = 'duplicate xray device name', CONSTRAINT = 'unique_xray_device_name';
    END IF;

    RETURN NEW;
END
$$;

CREATE TRIGGER unique_xray_default_device_name
BEFORE INSERT OR UPDATE OF device_name ON cv.xray_device
FOR EACH ROW EXECUTE FUNCTION cv.check_xray_device_name();

CREATE TRIGGER unique_xray_catalog_device_name
BEFORE INSERT OR UPDATE OF name ON cv.xray_machine_catalog
FOR EACH ROW EXECUTE FUNCTION cv.check_xray_device_name();
