ALTER TABLE cv.auth_users DROP CONSTRAINT auth_users_role_check;
ALTER TABLE cv.auth_users ADD CONSTRAINT auth_users_role_check
CHECK (
    role = 'operator'
    OR (role IN ('bc', 'label_print', 'admin') AND pjt_code IS NULL)
    OR (role = 'pjt_label_print' AND pjt_code IS NOT NULL)
);

UPDATE cv.auth_users
SET pjt_code = 'CAS', session_version = session_version + 1
WHERE email = 'cas@paratekno.com' AND access = 'cas' AND role = 'operator'
    AND pjt_code IS DISTINCT FROM 'CAS';
