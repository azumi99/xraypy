ALTER TABLE cv.auth_users DROP CONSTRAINT auth_users_role_check;
ALTER TABLE cv.auth_users ADD CONSTRAINT auth_users_role_check CHECK (
    role IN ('operator', 'multiple_warehouse')
    OR (role IN ('bc', 'label_print', 'general_label_print', 'admin') AND pjt_code IS NULL)
    OR (role = 'pjt_label_print' AND pjt_code IS NOT NULL)
);

ALTER TABLE cv.clearance_type ADD COLUMN uploaded_by TEXT;
ALTER TABLE cv.label_print_cas ADD COLUMN uploaded_by TEXT;
ALTER TABLE cv.label_print_bgd ADD COLUMN uploaded_by TEXT;
