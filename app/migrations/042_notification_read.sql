CREATE TABLE cv.notification_read (
    notification_id BIGINT NOT NULL REFERENCES cv.notification(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    read_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (notification_id, email)
);
