CREATE TABLE cv.notification (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    warehouse TEXT NOT NULL CHECK (warehouse IN ('cas', 'bgd')),
    kind TEXT NOT NULL,
    awb_id BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    push_after TIMESTAMPTZ,
    push_attempts INTEGER NOT NULL DEFAULT 0,
    UNIQUE (warehouse, kind, awb_id, created_at)
);
CREATE INDEX notification_inbox_idx ON cv.notification (warehouse, id DESC);
CREATE INDEX notification_pending_idx ON cv.notification (push_after) WHERE push_after IS NOT NULL;

CREATE TABLE cv.notification_device (
    token TEXT PRIMARY KEY,
    platform TEXT NOT NULL CHECK (platform IN ('web', 'android')),
    email TEXT NOT NULL,
    warehouse TEXT NOT NULL CHECK (warehouse IN ('cas', 'bgd')),
    session_id TEXT NOT NULL,
    session_version INTEGER NOT NULL,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX notification_device_warehouse_idx ON cv.notification_device (warehouse, expires_at);
CREATE INDEX notification_device_session_idx ON cv.notification_device (session_id);

CREATE TABLE cv.notification_delivery (
    notification_id BIGINT NOT NULL REFERENCES cv.notification(id) ON DELETE CASCADE,
    token TEXT NOT NULL REFERENCES cv.notification_device(token) ON DELETE CASCADE,
    PRIMARY KEY (notification_id, token)
);

INSERT INTO cv.notification (warehouse, kind, awb_id, created_at)
SELECT 'bgd', 'awb.rescan_requested', id, rescan_requested_at FROM cv.awb_bgd
WHERE status IN ('RESCAN', 'REWAITING') AND rescan_requested_at IS NOT NULL
UNION ALL
SELECT 'cas', 'awb.rescan_requested', id, rescan_requested_at FROM cv.awb_cas
WHERE status IN ('RESCAN', 'REWAITING') AND rescan_requested_at IS NOT NULL;

CREATE FUNCTION cv.record_rescan_notification()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO cv.notification (warehouse, kind, awb_id, created_at, push_after)
    VALUES (TG_ARGV[0], 'awb.rescan_requested', NEW.id, NEW.rescan_requested_at, now())
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END;
$$;

CREATE TRIGGER record_rescan_notification AFTER UPDATE OF status ON cv.awb_bgd
FOR EACH ROW WHEN (OLD.status <> 'RESCAN' AND NEW.status = 'RESCAN' AND NEW.rescan_requested_at IS NOT NULL)
EXECUTE FUNCTION cv.record_rescan_notification('bgd');

CREATE TRIGGER record_rescan_notification AFTER UPDATE OF status ON cv.awb_cas
FOR EACH ROW WHEN (OLD.status <> 'RESCAN' AND NEW.status = 'RESCAN' AND NEW.rescan_requested_at IS NOT NULL)
EXECUTE FUNCTION cv.record_rescan_notification('cas');
