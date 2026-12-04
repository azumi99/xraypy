ALTER TABLE cv.auth_users DROP CONSTRAINT auth_users_role_check;
ALTER TABLE cv.auth_users ADD CONSTRAINT auth_users_role_check CHECK (
    role = 'operator'
    OR (role IN ('bc', 'label_print', 'admin') AND pjt_code IS NULL)
    OR (role = 'pjt_label_print' AND pjt_code IS NOT NULL)
    OR (role = 'multiple_warehouse' AND COALESCE(
        warehouse_roles->>'cas' IN ('operator', 'bc', 'label_print', 'pjt_label_print')
        AND warehouse_roles->>'bgd' IN ('operator', 'bc', 'label_print', 'pjt_label_print'), FALSE))
);

UPDATE cv.auth_users
SET role = 'multiple_warehouse'
WHERE email = 'bambang@paratekno.com'
  AND role <> 'admin'
  AND warehouse_roles IS NOT NULL;
