-- WhatsApp recipients for Live X-ray start/stop notifications.
-- A recipient follows the listed warehouses, or every warehouse (including future ones).
CREATE TABLE cv.whatsapp_recipient (
    id BIGSERIAL PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE CHECK (phone ~ '^[1-9][0-9]{7,14}$'),
    name TEXT NOT NULL DEFAULT '',
    warehouses TEXT[] NOT NULL DEFAULT '{}',
    all_warehouses BOOLEAN NOT NULL DEFAULT false,
    notify_stop BOOLEAN NOT NULL DEFAULT false,
    active BOOLEAN NOT NULL DEFAULT true,
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (all_warehouses OR cardinality(warehouses) > 0)
);

-- Messages wait here so a WhatsApp outage never blocks Live Monitor and every attempt is logged.
CREATE TABLE cv.whatsapp_outbox (
    id BIGSERIAL PRIMARY KEY,
    recipient_id BIGINT REFERENCES cv.whatsapp_recipient (id) ON DELETE SET NULL,
    phone TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('live_started', 'live_stopped', 'test')),
    warehouse TEXT,
    machine_id TEXT,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    send_after TIMESTAMPTZ NOT NULL DEFAULT now(),
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ
);

CREATE INDEX whatsapp_outbox_pending ON cv.whatsapp_outbox (send_after, id) WHERE status = 'pending';
CREATE INDEX whatsapp_outbox_created ON cv.whatsapp_outbox (created_at DESC, id DESC);
