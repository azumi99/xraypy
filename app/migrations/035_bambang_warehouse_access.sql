ALTER TABLE cv.auth_users ADD COLUMN warehouse_roles JSONB;

UPDATE cv.auth_users
SET warehouse_roles = jsonb_build_object('cas', role, 'bgd', role)
WHERE email = 'bambang@paratekno.com' AND role <> 'admin';
