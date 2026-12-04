DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM cv.auth_users WHERE role = 'multiple_warehouse'
        AND warehouse_roles IS DISTINCT FROM '{"cas":"operator","bgd":"operator"}'::jsonb
    ) THEN
        RAISE EXCEPTION 'Cannot remove warehouse_roles while per-warehouse permissions differ from Operator';
    END IF;
END $$;
ALTER TABLE cv.auth_users DROP CONSTRAINT auth_users_role_check;
ALTER TABLE cv.auth_users ADD CONSTRAINT auth_users_role_check CHECK (
    role IN ('operator', 'multiple_warehouse')
    OR (role IN ('bc', 'label_print', 'admin') AND pjt_code IS NULL)
    OR (role = 'pjt_label_print' AND pjt_code IS NOT NULL)
);
ALTER TABLE cv.auth_users DROP COLUMN warehouse_roles;

ALTER TABLE cv.auth_users DROP CONSTRAINT auth_users_access_check;
UPDATE cv.auth_users SET access = 'all' WHERE role = 'multiple_warehouse';
ALTER TABLE cv.auth_users ADD CONSTRAINT auth_users_access_check CHECK (
    (role = 'multiple_warehouse' AND access = 'all')
    OR (role <> 'multiple_warehouse' AND access IN ('cas', 'bgd'))
);
